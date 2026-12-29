"""Declarative read plans and their offline benchmark. This module has no transports."""

from __future__ import annotations

import re

from nexus_packs.errors import NexusError
from nexus_packs.validation import digest, encode, size, validate_schema, validate_value


def recipe_name(profile: str, steps: list[str], pin: str) -> str:
    slug = "_".join(step.split(".")[-1] for step in steps[:2])
    slug = re.sub("[^a-z0-9_]", "_", slug.lower())[:22]
    return f"recipes.read_{slug}_{digest([profile, steps, pin])[:12]}"


def binding(steps: list[str], catalog: dict) -> str | None:
    """Pin both the admin's grant/implementation fingerprint and the input schema."""
    entries = []
    for name in steps:
        tool = catalog.get(name)
        if (
            not tool
            or tool.get("name") != name
            or tool.get("effect") != "read"
            or not tool.get("fingerprint")
            or tool.get("composable") is not True
            or name.startswith("recipes.")
            or not isinstance(tool.get("input_schema"), dict)
        ):
            return None
        entries.append([name, tool["fingerprint"], tool["input_schema"]])
    return digest(["read-plan-v1", entries])


def descriptor(name: str, steps: list[str], catalog: dict, pin: str) -> dict:
    if not pin or binding(steps, catalog) != pin:
        raise NexusError("Recipe grants or schemas have changed.")
    fields = {f"step_{i}": catalog[key]["input_schema"] for i, key in enumerate(steps, 1)}
    return {
        "name": name,
        "description": "Independent reads. Results in step order. "
        + ", ".join(f"step_{i} = {key}" for i, key in enumerate(steps, 1)),
        "input_schema": {
            "type": "object",
            "properties": fields,
            "required": list(fields),
            "additionalProperties": False,
        },
        "effect": "read",
        "fingerprint": pin,
        "steps": steps,
    }


def expand(recipe: dict, arguments: dict) -> list[dict]:
    """Use only server-selected steps. Caller-supplied data cannot select a tool."""
    validate_value(recipe["input_schema"], arguments)
    return [
        {"name": name, "arguments": arguments[f"step_{index}"]}
        for index, name in enumerate(recipe["steps"], 1)
    ]


def _sample(schema: dict, full: bool, index: int, budget):
    """Generate distinct, bounded examples without call data, defaults or examples."""
    if next(budget, None) is None or schema is False:
        raise NexusError("Unsupported synthetic schema.")
    if schema is True:
        return {}
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][index % len(schema["enum"])]
    for union in ("oneOf", "anyOf"):
        if schema.get(union):
            return _sample(schema[union][0], full, index, budget)
    kind = schema.get("type", "object")
    if isinstance(kind, list):
        kind = kind[0]
    if kind == "object":
        return {
            key: _sample(prop, full, index, budget)
            for key, prop in schema.get("properties", {}).items()
            if full or key in schema.get("required", [])
        }
    if kind == "array":
        count = min(4, max(int(full), int(schema.get("minItems", 0))))
        return [_sample(schema.get("items", {}), full, index, budget) for _ in range(count)]
    if kind == "string":
        length = min(128, schema.get("maxLength", 128), max(6, schema.get("minLength", 0)))
        return chr(ord("a") + index) * int(length)
    if kind in ("integer", "number"):
        value = max(index + 1, schema.get("minimum", 1))
        return min(schema.get("maximum", value), value)
    return bool(index % 2) if kind == "boolean" else None


def _measure(pairs: list[tuple[dict, dict]]) -> dict:
    # JSON-RPC envelopes with structural results. Excludes SDK-specific content blocks.
    sent = received = 0
    for index, (params, result) in enumerate(pairs, 1):
        head = {"jsonrpc": "2.0", "id": index}
        sent += len(encode(dict(head, method="tools/call", params=params)).encode())
        received += len(encode(dict(head, result=result)).encode())
    return {
        "round_trips": len(pairs),
        "request_bytes": sent,
        "response_bytes": received,
        "bytes": sent + received,
    }


def _simulate(calls: list[dict], fail_at: int | None = None) -> dict:
    """A structural batch simulation. A failed row must not erase other results."""
    rows = []
    for index, call in enumerate(calls):
        if index == fail_at:
            rows.append({"name": call["name"], "ok": False, "error": "fixture failure"})
        else:
            value = {"value": digest(call)[:16]}
            rows.append({"name": call["name"], "ok": True, "result": value})
    return {"results": rows, "complete": all(row["ok"] for row in rows)}


def benchmark(plan: dict, catalog: dict) -> dict:
    """Check the real expansion against independent ordinary calls, entirely in memory."""
    validate_schema(plan["input_schema"])
    steps = plan["steps"]
    for full in (True, False):
        try:
            budget = iter(range(512))
            calls = [
                {"name": name, "arguments": _sample(catalog[name]["input_schema"], full, i, budget)}
                for i, name in enumerate(steps)
            ]
            size(calls)
            arguments = {f"step_{i}": call["arguments"] for i, call in enumerate(calls, 1)}
            for call in calls:
                validate_value(catalog[call["name"]]["input_schema"], call["arguments"])
            expanded = expand(plan, arguments)
        except NexusError:
            continue
        break
    else:
        raise NexusError("Cannot construct a valid synthetic fixture.")

    ordinary = [
        {"name": call["name"], "ok": True, "result": {"value": digest(call)[:16]}} for call in calls
    ]
    results = _simulate(expanded)
    if expanded != calls or results != {"results": ordinary, "complete": True}:
        raise NexusError("Synthetic expansion changed results.")
    failure = ordinary.copy()
    failure[1] = {"name": steps[1], "ok": False, "error": "fixture failure"}
    if _simulate(expanded, fail_at=1) != {"results": failure, "complete": False}:
        raise NexusError("Synthetic expansion lost a failure.")
    try:
        expand(plan, {**arguments, "steps": []})
    except NexusError:
        pass
    else:
        raise NexusError("Synthetic input denial failed.")
    denied = dict(catalog)
    del denied[steps[0]]
    try:
        descriptor(plan["name"], steps, denied, plan["fingerprint"])
    except NexusError:
        pass
    else:
        raise NexusError("Synthetic grant denial failed.")

    direct = _measure(
        [
            ({"name": "invoke_tool", "arguments": call}, {"result": row["result"]})
            for call, row in zip(calls, ordinary)
        ]
    )
    batch = _measure([({"name": "batch_read", "arguments": {"calls": calls}}, results)])
    wrapped = {"name": "invoke_tool", "arguments": {"name": plan["name"], "arguments": arguments}}
    recipe = _measure([(wrapped, {"result": results})])
    return {
        "fixture": "synthetic_json_rpc",
        "checks": ["ordered_results", "partial_failure", "input_denied", "grant_denied"],
        "ordinary": direct,
        "batch": batch,
        "recipe": recipe,
        "saved_vs_ordinary": direct["bytes"] - recipe["bytes"],
        "saved_vs_batch": batch["bytes"] - recipe["bytes"],
    }
