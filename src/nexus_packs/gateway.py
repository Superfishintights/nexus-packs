"""Search and dispatch for one server-selected profile."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import suppress
from functools import cached_property

from .errors import NexusError
from .improve import Learner, handoff
from .registry import Registry, View
from .search import SearchIndex
from .validation import RESPONSE_LIMIT, size, slug, validate_value

_UNAVAILABLE = "Tool unavailable in this profile."
_FAILED = "Operation failed. Verify the outcome before repeating any action."
_LIMIT = 8


class Gateway:
    def __init__(self, store: Registry, profile: str):
        self.store = store
        self.profile = slug(profile)
        self._index = None
        self._signature = None
        self._permits = asyncio.Semaphore(4)

    @cached_property
    def learner(self) -> Learner:
        return Learner(self.store.home / "outcomes.sqlite3")

    @staticmethod
    def _maps(view: View) -> tuple[dict, dict]:
        all_tools = {n: op.public() for n, op in view.operations.items()}
        composable = {n: op for n, op in all_tools.items() if op["composable"]}
        return all_tools, composable

    def catalog(self) -> dict:
        view = self.store.view(self.profile)
        plans = []
        if view.mode != "off":
            _, eligible = self._maps(view)
            # Fail closed for learned capabilities while keeping ordinary grants usable.
            with suppress(sqlite3.Error, OSError, ValueError, KeyError):
                plans = self.learner.recipes(self.profile, eligible)
                if view.worker:
                    plans.extend(handoff.tools(self.learner, self.profile, view))
        signature = (view.generation, tuple((p["name"], p["fingerprint"]) for p in plans))
        if self._signature != signature:
            operations = {n: op.public() for n, op in view.operations.items()}
            operations.update((p["name"], p) for p in plans)
            self._index = SearchIndex(operations)
            self._signature = signature
        return self._index.catalog

    def close(self):
        self._index = self._signature = None

    def search(self, query="", **kwargs) -> dict:
        self.catalog()
        return self._index.search(query, **kwargs)

    def detail(self, name: str) -> dict:
        tool = self.catalog().get(name)
        if not tool:
            raise NexusError(_UNAVAILABLE)
        return tool

    def _prepare(self, call: dict, view: View, *, group: bool):
        if not isinstance(call, dict) or call.keys() - {"name", "arguments"}:
            raise NexusError("Expected name and arguments.")
        name = call.get("name")
        op = view.operations.get(name) if isinstance(name, str) else None
        if op is None or (group and not op.composable):
            raise NexusError(_UNAVAILABLE)
        args = call.get("arguments", {})
        if not isinstance(args, dict):
            raise NexusError("Arguments must be an object.")
        size(args)
        validate_value(op.tool["input_schema"], args)
        return op, args

    async def _execute(self, op, args, *, group):
        start = time.perf_counter()
        row = {"name": op.name, "ok": False}
        async with self._permits:
            # Re-read the grant after queueing. A prior listing is never authority.
            current = self.store.view(self.profile).operations.get(op.name)
            if (
                not current
                or current.fingerprint != op.fingerprint
                or (group and not current.composable)
            ):
                row["error"] = _UNAVAILABLE
            else:
                try:
                    value = await current.call(args)
                    size(value, RESPONSE_LIMIT)
                    if "output_schema" in current.tool:
                        validate_value(current.tool["output_schema"], value)
                    row.update(ok=True, result=value)
                except Exception:  # noqa: BLE001 - Provider code can raise arbitrary exceptions with private details.
                    # Never send provider exceptions, arguments or stderr to the model.
                    row["error"] = _FAILED
        event = {
            "name": op.name,
            "ok": row["ok"],
            "elapsed_ms": (time.perf_counter() - start) * 1000,
            "request_bytes": size(args),
            "response_bytes": size(row, RESPONSE_LIMIT + 4096),
        }
        return row, event

    def _observe(self, client, trace, events, view):
        if view.mode == "off":
            return
        # A telemetry failure must never turn a completed provider action into a retry.
        with suppress(Exception):
            fresh = self.store.view(self.profile)
            if fresh.generation != view.generation:
                return
            all_tools, eligible = self._maps(fresh)
            self.learner.observe(
                self.profile,
                client,
                trace,
                list(events),
                eligible,
                auto=view.mode == "auto",
                threshold=view.threshold,
                all_tools=all_tools,
                worker=view.worker,
            )

    async def invoke(self, name: str, arguments: dict, *, client="cli", trace="", expected=None):
        view = self.store.view(self.profile)
        try:
            if not isinstance(arguments, dict) or not isinstance(name, str):
                raise NexusError("Expected a tool name and argument object.")
            size(arguments)
            if not name.startswith("recipes."):
                op, args = self._prepare({"name": name, "arguments": arguments}, view, group=False)
                if expected and op.fingerprint != expected:
                    raise NexusError(_UNAVAILABLE)
        except NexusError:
            self._observe(client, trace, [], view)
            raise
        if name.startswith("recipes."):
            self._observe(client, trace, [], view)
            if name.startswith(handoff.PREFIX):
                return handoff.invoke(self, name, arguments, expected)
            plan = self.detail(name)
            if expected and expected != plan["fingerprint"]:
                raise NexusError(_UNAVAILABLE)
            calls = self.learner.expand(plan, arguments)
            start = time.perf_counter()
            result = await self.batch(calls, client=client, trace=trace, recipe=plan)
            with suppress(Exception):
                self.learner.feedback(
                    self.profile, name, result["complete"], (time.perf_counter() - start) * 1000
                )
            return result
        row, event = await self._execute(op, args, group=False)
        self._observe(client, trace, [event], view)
        if not row["ok"]:
            raise NexusError(row["error"])
        return row["result"]

    async def batch(self, calls, *, client="cli", trace="", recipe=None):
        view = self.store.view(self.profile)
        if not recipe:
            # A batch is a complete job, even if it contains only one call.
            self._observe(client, trace, [], view)
        if not isinstance(calls, list) or not 1 <= len(calls) <= _LIMIT:
            raise NexusError("Provide one to eight independent reads.")
        size(calls)
        if recipe:
            from .improve.recipe import binding

            if (
                view.mode == "off"
                or binding(recipe["steps"], self._maps(view)[1]) != recipe["fingerprint"]
                or self.detail(recipe["name"])["fingerprint"] != recipe["fingerprint"]
            ):
                raise NexusError(_UNAVAILABLE)
        ready = [self._prepare(call, view, group=True) for call in calls]
        outcomes = await asyncio.gather(
            *(self._execute(op, args, group=True) for op, args in ready)
        )
        rows, events = [], []
        remaining = RESPONSE_LIMIT - 4096
        for row, event in outcomes:
            if event["response_bytes"] > remaining:
                row = {"name": row["name"], "ok": False, "error": "Batch result limit exceeded."}
                event["ok"] = False
            else:
                remaining -= event["response_bytes"]
            rows.append(row)
            events.append(event)
        if not recipe:
            self._observe(client, "", events, view)
        return {"results": rows, "complete": all(r["ok"] for r in rows)}
