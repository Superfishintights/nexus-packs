"""Profile-local, opt-in learning from execution metadata. No command execution."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from nexus_packs.errors import NexusError
from nexus_packs.search import SearchIndex
from nexus_packs.validation import digest, encode, slug

from . import handoff
from .recipe import benchmark, binding, descriptor, expand, recipe_name

_SCHEMA = """
CREATE TABLE IF NOT EXISTS learn_metrics (
    profile TEXT, source TEXT, label TEXT, tool TEXT, threshold INTEGER,
    calls INTEGER, failures INTEGER, expensive INTEGER, ms REAL, sent INTEGER, received INTEGER,
    PRIMARY KEY (profile, source, label)
);
CREATE TABLE IF NOT EXISTS learn_tails (
    profile TEXT, session TEXT, updated REAL, items TEXT, pin TEXT,
    PRIMARY KEY (profile, session)
);
CREATE TABLE IF NOT EXISTS learn_plans (
    profile TEXT, name TEXT, steps TEXT, pin TEXT,
    state TEXT DEFAULT 'learning', reason TEXT, benchmark TEXT,
    seen INTEGER DEFAULT 0, batches INTEGER DEFAULT 0, ms REAL DEFAULT 0,
    baseline_ms REAL, uses INTEGER DEFAULT 0, failures INTEGER DEFAULT 0,
    use_ms REAL DEFAULT 0, slower INTEGER DEFAULT 0,
    PRIMARY KEY (profile, name)
);
CREATE INDEX IF NOT EXISTS learn_states ON learn_plans(profile,state);
"""


def _check(profile, threshold, auto=False):
    slug(profile)
    if type(threshold) is not int or not 2 <= threshold <= 10000 or type(auto) is not bool:
        raise NexusError("Use a repetition threshold of 2 to 10000 and a boolean auto setting.")


def _metrics(event: dict) -> tuple[bool, float, int, int]:
    ok = event.get("ok")
    ms = event.get("elapsed_ms")
    sent = event.get("request_bytes", 0)
    received = event.get("response_bytes", 0)
    if (
        type(ok) is not bool
        or type(ms) not in (float, int)
        or not 0 <= ms < 2**31
        or any(type(value) is not int or not 0 <= value < 2**31 for value in (sent, received))
    ):
        raise NexusError("Expected a boolean outcome and bounded, nonnegative metrics.")
    return ok, float(ms), sent, received


def _record(db, profile, source, label, tool, threshold, event):
    ok, ms, sent, received = _metrics(event)
    expensive = ms >= 1000 or sent + received >= 65536
    db.execute(
        """INSERT INTO learn_metrics VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
           ON CONFLICT(profile, source, label) DO UPDATE SET
             tool=excluded.tool, threshold=excluded.threshold, calls=calls+1,
             failures=failures+excluded.failures, expensive=expensive+excluded.expensive,
             ms=ms+excluded.ms, sent=sent+excluded.sent, received=received+excluded.received""",
        (profile, source, label, tool, threshold, not ok, expensive, ms, sent, received),
    )


def _retire(db, profile, name, reason):
    changed = db.execute(
        """UPDATE learn_plans SET state='retired', reason=?
           WHERE profile=? AND name=? AND state IN ('active', 'candidate')""",
        (reason, profile, name),
    ).rowcount
    if changed:
        db.execute("UPDATE learn_metrics SET tool=NULL WHERE profile=? AND tool=?", (profile, name))
    return changed


def _refresh(db, profile, catalog):
    rows = db.execute(
        """SELECT name, steps, pin, state FROM learn_plans
           WHERE profile=? AND state IN ('candidate', 'active') ORDER BY name""",
        (profile,),
    ).fetchall()
    active = []
    for row in rows:
        steps = json.loads(row["steps"])
        try:
            plan = descriptor(row["name"], steps, catalog, row["pin"])
        except NexusError:
            _retire(db, profile, row["name"], "grant_or_schema_changed")
        else:
            if row["state"] == "active":
                active.append(plan)
    return active


def _learn(db, profile, items, catalog, batch, auto, threshold, *, eligible=True):
    steps = [name for name, _ in items]
    pin = binding(steps, catalog)
    if not pin:
        return
    name = recipe_name(profile, steps, pin)
    row = db.execute(
        "SELECT * FROM learn_plans WHERE profile=? AND name=?", (profile, name)
    ).fetchone()
    if row and row["state"] in ("retired", "blocked"):
        return True  # Preserve the decision for this job instead of promoting a suffix.
    if row and row["pin"] != pin:
        return
    if not row:
        db.execute(
            """INSERT INTO learn_plans (profile, name, steps, pin)
               VALUES (?, ?, ?, ?)""",
            (profile, name, encode(steps), pin),
        )
    ms = sum(value for _, value in items)
    db.execute(
        """UPDATE learn_plans SET seen=seen+1, batches=batches+?, ms=ms+?
           WHERE profile=? AND name=?""",
        (batch, ms, profile, name),
    )
    seen = 1 + (row["seen"] if row else 0)
    if seen < threshold or not eligible:
        return
    if row and row["state"] != "learning":
        if auto and row["state"] == "candidate":
            db.execute(
                "UPDATE learn_plans SET state='active' WHERE profile=? AND name=?",
                (profile, name),
            )
        return True
    try:
        report = benchmark(descriptor(name, steps, catalog, pin), catalog)
    except NexusError:
        db.execute(
            """UPDATE learn_plans SET state='blocked', reason='fixture_failed'
               WHERE profile=? AND name=?""",
            (profile, name),
        )
        return
    db.execute(
        """UPDATE learn_plans SET state=?, benchmark=?, baseline_ms=ms/seen
           WHERE profile=? AND name=?""",
        ("active" if auto else "candidate", encode(report), profile, name),
    )
    return True


def _extend(db, profile, prior, catalog):
    # The last singleton may have finished a job. If another distinct read follows,
    # retract this trace's provisional evidence for unfinished prefixes.
    for start in range(len(prior) - 1):
        prefix = prior[start:]
        names = [name for name, _ in prefix]
        key = recipe_name(profile, names, binding(names, catalog))
        db.execute(
            """UPDATE learn_plans SET seen=seen-1, ms=ms-?
               WHERE profile=? AND name=? AND state='learning' AND seen>batches""",
            (sum(ms for _, ms in prefix), profile, key),
        )
        db.execute("DELETE FROM learn_plans WHERE profile=? AND name=? AND seen=0", (profile, key))


class Learner:
    """Use one database per installation. Pass only approved composable reads as catalog."""

    expand = staticmethod(expand)

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
        with self._connection(write=False) as db:
            db.executescript(_SCHEMA + handoff.SCHEMA)

    @contextmanager
    def _connection(self, *, write=True):
        if self.path.is_symlink() or not self.path.is_file():
            raise NexusError("Use a regular file for local improvement history.")
        uri = self.path.absolute().as_uri() + "?mode=rw"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        except sqlite3.Error:
            raise NexusError("Local improvement history is unavailable or busy.") from None

    def observe(
        self,
        profile: str,
        client: str,
        trace: str,
        events: list[dict],
        catalog: dict,
        *,
        auto: bool = False,
        threshold: int = 3,
        all_tools: dict | None = None,
        worker: dict | None = None,
    ) -> None:
        """Record one gateway dispatch. Only successful, granted reads can form plans."""
        _check(profile, threshold, auto)
        visible = catalog if all_tools is None else all_tools
        session = digest([client, trace])
        with self._connection() as db:
            _refresh(db, profile, catalog)
            now = time.time()
            tail = db.execute(
                "SELECT * FROM learn_tails WHERE profile=? AND session=?", (profile, session)
            ).fetchone()
            db.execute(
                "DELETE FROM learn_tails WHERE profile=? AND (session=? OR updated<?)",
                (profile, session, now - 120),
            )
            items = []
            for event in events:
                name = event.get("name")
                if name in visible:
                    _record(db, profile, "gateway", name, name, threshold, event)
                    if worker:
                        handoff.notice(
                            db, profile, worker, "gateway", name, name, event, visible, threshold
                        )
                    if event["ok"] and binding([name], catalog):
                        items.append([name, event["elapsed_ms"]])
            if not 1 <= len(items) == len(events) <= 8:
                return
            if len(items) > 1:
                _learn(db, profile, items, catalog, True, auto, threshold)
                return
            if not trace or not client:
                return
            if tail and 0 <= now - tail["updated"] <= 120:
                prior = json.loads(tail["items"])
                names = [name for name, _ in prior]
                # Repetition starts a new cycle instead of learning overlapping rotations.
                if items[0][0] not in names and binding(names, catalog) == tail["pin"]:
                    _extend(db, profile, prior, catalog)
                    items = prior + items
            found = False
            for start in range(len(items) - 1):
                if _learn(
                    db, profile, items[start:], catalog, False, auto, threshold, eligible=not found
                ):
                    found = True
            if len(items) == 8:
                return
            db.execute(
                "INSERT INTO learn_tails VALUES (?, ?, ?, ?, ?)",
                (profile, session, now, encode(items), binding([n for n, _ in items], catalog)),
            )

    def external(
        self,
        profile: str,
        event: dict,
        catalog: dict,
        *,
        threshold: int = 3,
        all_tools: dict | None = None,
        worker: dict | None = None,
    ) -> None:
        """Record an operator-labelled external action. Imports cannot train plans."""
        _check(profile, threshold)
        allowed = {
            "kind",
            "label",
            "ok",
            "elapsed_ms",
            "request_bytes",
            "response_bytes",
            "tool",
            "revision",
            "event_id",
        }
        if isinstance(event, dict):
            handoff.revision(event.get("revision", "1"))
        if not isinstance(event, dict) or set(event) - allowed:
            raise NexusError("Unexpected external event fields.")
        kind = event.get("kind")
        if kind not in ("script", "command", "task"):
            raise NexusError("Expected an external script, command or task event.")
        label = slug(event.get("label"))
        tool = event.get("tool")
        visible = catalog if all_tools is None else all_tools
        with self._connection() as db:
            if handoff.replay(db, profile, event):
                return
            active = _refresh(db, profile, catalog)
            names = set(visible) | {plan["name"] for plan in active}
            if tool is not None and (not isinstance(tool, str) or tool not in names):
                raise NexusError("External event tool must be visible to the profile.")
            if tool is None:
                matches = [key for key in visible if key.partition(".")[2] == label]
                if len(matches) == 1 and visible[matches[0]].get("effect") == "read":
                    tool = matches[0]
            _record(db, profile, kind, label, tool, threshold, event)
            if worker:
                handoff.notice(db, profile, worker, kind, label, tool, event, visible, threshold)

    def recipes(self, profile: str, catalog: dict) -> list[dict]:
        with self._connection() as db:
            return _refresh(db, slug(profile), catalog)

    def propose(self, profile: str, steps: list[str], catalog: dict) -> dict:
        """Recheck a local or shared plan. A proposal alone never grants a tool."""
        slug(profile)
        if (
            not isinstance(steps, list)
            or not 2 <= len(steps) <= 8
            or not all(isinstance(name, str) for name in steps)
        ):
            raise NexusError("A proposal needs two to eight named reads.")
        pin = binding(steps, catalog)
        if not pin:
            raise NexusError("Every step needs a current composable read grant.")
        name = recipe_name(profile, steps, pin)
        report = benchmark(descriptor(name, steps, catalog, pin), catalog)
        with self._connection() as db:
            _refresh(db, profile, catalog)
            current = db.execute(
                "SELECT state FROM learn_plans WHERE profile=? AND name=?", (profile, name)
            ).fetchone()
            if current and current["state"] in ("retired", "blocked"):
                raise NexusError("This version was retired or blocked.")
            db.execute(
                """INSERT INTO learn_plans (profile, name, steps, pin, state, benchmark)
                   VALUES (?, ?, ?, ?, 'candidate', ?)
                   ON CONFLICT(profile, name) DO UPDATE SET state='candidate',
                   benchmark=excluded.benchmark, baseline_ms=ms/NULLIF(seen,0)
                   WHERE state='learning'""",
                (profile, name, encode(steps), pin, encode(report)),
            )
        state = "active" if current and current["state"] == "active" else "candidate"
        return {"name": name, "steps": steps, "state": state, "benchmark": report}

    def promote(self, profile: str, name: str, catalog: dict) -> None:
        with self._connection() as db:
            _refresh(db, slug(profile), catalog)
            changed = db.execute(
                """UPDATE learn_plans SET state='active'
                   WHERE profile=? AND name=? AND state='candidate' AND benchmark IS NOT NULL""",
                (profile, name),
            ).rowcount
        if not changed:
            raise NexusError("No eligible candidate in this profile.")

    def retire(self, profile: str, name: str) -> None:
        with self._connection() as db:
            if not _retire(db, slug(profile), name, "manual"):
                raise NexusError("No active recipe or candidate in this profile.")

    def feedback(self, profile: str, name: str, ok: bool, elapsed_ms: float) -> None:
        _metrics({"ok": ok, "elapsed_ms": elapsed_ms})
        with self._connection() as db:
            row = db.execute(
                """SELECT baseline_ms, slower FROM learn_plans
                   WHERE profile=? AND name=? AND state='active'""",
                (slug(profile), name),
            ).fetchone()
            if not row:  # Another client may have retired it while this call was in flight.
                return
            baseline = row["baseline_ms"]
            if baseline is None:
                # A shared proposal has no timing history in this installation.
                baseline = elapsed_ms
                db.execute(
                    "UPDATE learn_plans SET baseline_ms=? WHERE profile=? AND name=?",
                    (elapsed_ms, profile, name),
                )
            slow = elapsed_ms > max(2 * baseline, baseline + 100)
            slower = row["slower"] + 1 if slow else 0
            db.execute(
                """UPDATE learn_plans SET uses=uses+1, failures=failures+?, use_ms=use_ms+?,
                   slower=? WHERE profile=? AND name=?""",
                (not ok, elapsed_ms, slower, profile, name),
            )
            if not ok or slower >= 3:
                _retire(db, profile, name, "failure" if not ok else "slower")

    def report(self, profile: str, *, all_tools: dict | None = None, enabled: bool = True) -> dict:
        """Return a local machine-readable work queue, without instructions or payloads."""
        slug(profile)
        operations, plans, gaps, suggestions = [], [], [], []
        read_index = None
        with self._connection(write=False) as db:
            db.execute("BEGIN")
            history = db.execute(
                """SELECT * FROM learn_plans WHERE profile=? AND state!='learning'
                   ORDER BY name""",
                (profile,),
            ).fetchall()
            active = {row["name"] for row in history if row["state"] == "active" and enabled}
            for row in db.execute(
                "SELECT * FROM learn_metrics WHERE profile=? ORDER BY source, label", (profile,)
            ):
                item = {
                    key: row[key]
                    for key in ("source", "label", "tool", "calls", "failures", "expensive")
                }
                item.update(
                    mean_ms=round(row["ms"] / row["calls"], 2),
                    request_bytes=row["sent"],
                    response_bytes=row["received"],
                )
                operations.append(item)
                if row["failures"] >= row["threshold"]:
                    gaps.append({"reason": "recurring_failure", **item})
                if row["expensive"]:
                    gaps.append({"reason": "expensive", **item})
                if row["source"] != "gateway" and row["calls"] >= row["threshold"]:
                    tool = row["tool"]
                    if tool and (
                        tool in active
                        if tool.startswith("recipes.")
                        else all_tools is None or tool in all_tools
                    ):
                        suggestions.append({"action": "use_existing", **item})
                    else:
                        gap = {"reason": "repeated_external", **item, "tool": None}
                        # Labels are hints. An approximate match cannot authorise execution.
                        if all_tools and not item["label"].startswith("job-"):
                            if read_index is None:
                                read_index = SearchIndex(
                                    {
                                        name: tool
                                        for name, tool in all_tools.items()
                                        if tool.get("effect") == "read"
                                        and "description" in tool
                                        and "input_schema" in tool
                                    }
                                )
                            matches = read_index.search(item["label"], limit=3)
                            gap["reads_to_check"] = [r["name"] for r in matches["tools"]]
                        gaps.append(gap)
            for row in history:
                plan = {
                    key: row[key]
                    for key in (
                        "name",
                        "state",
                        "reason",
                        "seen",
                        "batches",
                        "uses",
                        "failures",
                        "baseline_ms",
                    )
                }
                plan["steps"] = json.loads(row["steps"])
                plan["benchmark"] = json.loads(row["benchmark"]) if row["benchmark"] else None
                plan["mean_ms"] = round(row["use_ms"] / row["uses"], 2) if row["uses"] else None
                plans.append(plan)
                if enabled and row["state"] in ("active", "candidate"):
                    action = "use_existing" if row["state"] == "active" else "review_candidate"
                    suggestions.append(
                        {"action": action, "tool": row["name"], "steps": plan["steps"]}
                    )
                elif row["reason"] in ("fixture_failed", "failure", "slower"):
                    gaps.append(
                        {"reason": row["reason"], "recipe": row["name"], "steps": plan["steps"]}
                    )
        return {
            "profile": profile,
            "enabled": enabled,
            "operations": operations,
            "recipes": plans,
            "gaps": gaps,
            "suggestions": suggestions,
        }
