"""Durable handoff and checked local reads. These paths never launch a process."""

from __future__ import annotations

import re
import time
import uuid

from nexus_packs.errors import NexusError
from nexus_packs.validation import decode, digest, encode

from .reduction import evaluate, input_schema

# The gateway already reserves the recipes namespace. Keep this new prefix
# disjoint from read_ plans and all existing third-party pack names.
PREFIX = "recipes.calc_"
UNAVAILABLE = "Tool unavailable in this profile."
SCHEMA = """
CREATE TABLE IF NOT EXISTS event_receipts (identity TEXT PRIMARY KEY, evidence TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS worker_jobs (
    job TEXT PRIMARY KEY, profile TEXT, epoch TEXT, source TEXT, label TEXT,
    revision TEXT, tool TEXT, contract TEXT, current INTEGER DEFAULT 1,
    calls INTEGER DEFAULT 0, failures INTEGER DEFAULT 0, expensive INTEGER DEFAULT 0,
    elapsed REAL DEFAULT 0, reason TEXT, state TEXT DEFAULT 'observing',
    claim TEXT, started REAL, attempts INTEGER DEFAULT 0, problem TEXT,
    program TEXT, benchmark TEXT, description TEXT, name TEXT,
    uses INTEGER DEFAULT 0, rejected INTEGER DEFAULT 0, use_ms REAL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS worker_current
    ON worker_jobs(profile,epoch,source,label) WHERE current=1;
CREATE INDEX IF NOT EXISTS worker_state ON worker_jobs(profile,epoch,state);
"""


def revision(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}", value):
        raise NexusError("Use a short public input revision, for example v2.")
    return value


def replay(db, profile, event):
    """An optional external receipt makes retried delivery idempotent."""
    if "event_id" not in event:
        return False
    key = event["event_id"]
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", key):
        raise NexusError("Invalid external event identifier.")
    identity = digest([profile, key])
    # Do not persist external identifiers. The receipt covers only permitted metadata.
    evidence = digest(event)
    prior = db.execute(
        "SELECT evidence FROM event_receipts WHERE identity=?", (identity,)
    ).fetchone()
    if prior:
        if prior["evidence"] != evidence:
            raise NexusError(
                "The external event identifier was already used with different evidence."
            )
        return True
    db.execute("INSERT INTO event_receipts VALUES(?,?)", (identity, evidence))
    return False


def _supersede(db, job):
    # Counters below threshold have never become a job or received a claim.
    if db.execute("DELETE FROM worker_jobs WHERE job=? AND state='observing'", (job,)).rowcount:
        return
    db.execute(
        "UPDATE worker_jobs SET current=0,state='superseded',claim=NULL WHERE job=?",
        (job,),
    )


def route(routes, source, label, version):
    """Exact rules take priority, then the longest operator-approved prefix."""
    matches = []
    for kind, pattern, rev in routes:
        if source != kind or version != rev:
            continue
        if pattern == label:
            return (kind, pattern, rev)
        if pattern.endswith("-*") and label.startswith(pattern[:-1]) and len(label) >= len(pattern):
            matches.append((kind, pattern, rev))
    return max(matches, key=lambda row: len(row[1]), default=None)


def notice(db, profile, worker, source, label, tool, event, visible, threshold):
    """Called inside the event transaction. Never copy any call arguments or results."""
    version = revision(event.get("revision", "1"))
    stamp = visible.get(tool, {}).get("fingerprint")
    key = (profile, worker["epoch"], source, label)
    old = db.execute(
        "SELECT * FROM worker_jobs WHERE profile=? AND epoch=? AND source=? AND label=? AND current=1",
        key,
    ).fetchone()
    if old and (old["revision"], old["tool"], old["contract"]) != (version, tool, stamp):
        _supersede(db, old["job"])
        old = None
    # Anonymous labels describe no task. Explicitly linked recipes are not pack contracts.
    if (source != "gateway" and label.startswith("job-")) or (tool and not stamp):
        return
    if not worker["unlisted"] and not route(worker["routes"], source, label, version):
        return
    if not old:
        identity = digest([*key, version, stamp, uuid.uuid4().hex])
        db.execute(
            "INSERT INTO worker_jobs(job,profile,epoch,source,label,revision,tool,contract) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (identity, *key, version, tool, stamp),
        )
    else:
        identity = old["job"]
    ms = event["elapsed_ms"]
    expensive = (
        ms >= 1000 or event.get("request_bytes", 0) + event.get("response_bytes", 0) >= 65536
    )
    db.execute(
        "UPDATE worker_jobs SET calls=calls+1,failures=failures+?,expensive=expensive+?,elapsed=elapsed+? "
        "WHERE job=?",
        (not event["ok"], expensive, ms, identity),
    )
    if old and old["state"] != "observing":
        return  # One receipt per version, including failure, retirement and deferral.
    stats = db.execute("SELECT * FROM worker_jobs WHERE job=?", (identity,)).fetchone()
    if stats["failures"] >= threshold:
        reason = "recurring_failure"
    elif stats["expensive"] >= threshold:
        reason = "expensive"
    elif not tool and source != "gateway" and stats["calls"] - stats["failures"] >= threshold:
        reason = "repeated_external"
    else:
        return
    db.execute(
        "UPDATE worker_jobs SET state='pending', reason=? WHERE job=?",
        (reason, identity),
    )


def relevant(row, view):
    if not view.worker or row["epoch"] != view.worker["epoch"] or not row["current"]:
        return False
    if row["tool"]:
        op = view.operations.get(row["tool"])
        return bool(op and op.fingerprint == row["contract"])
    # An existing read with this exact name now covers the gap. Avoid installing
    # a second one based on evidence from an older catalogue.
    return not any(
        name.partition(".")[2] == row["label"] and op.effect == "read"
        for name, op in view.operations.items()
    )


def descriptor(row):
    program = decode(row["program"])
    return {
        "name": row["name"],
        "description": row["description"],
        "effect": "read",
        "composable": False,
        "input_schema": input_schema(program),
        "output_schema": {
            "type": "object",
            "properties": {"value": {"type": "integer"}},
            "required": ["value"],
            "additionalProperties": False,
        },
        "fingerprint": digest([row["job"], program]),
    }


def tools(learner, profile, view):
    if not view.worker:
        return []
    with learner._connection(write=False) as db:
        rows = db.execute(
            "SELECT * FROM worker_jobs WHERE profile=? AND epoch=? AND state='active' AND current=1 "
            "ORDER BY name",
            (profile, view.worker["epoch"]),
        )
        return [descriptor(row) for row in rows if relevant(row, view)]


def invoke(gateway, name, arguments, expected):
    """Use the stored program only. Neither requests nor history can supply a program."""
    view = gateway.store.view(gateway.profile)
    if not view.worker:
        raise NexusError(UNAVAILABLE)
    with gateway.learner._connection() as db:
        row = db.execute(
            "SELECT * FROM worker_jobs WHERE profile=? AND epoch=? AND name=? AND state='active' AND current=1",
            (gateway.profile, view.worker["epoch"], name),
        ).fetchone()
        if (
            not row
            or not relevant(row, view)
            or (expected and expected != descriptor(row)["fingerprint"])
        ):
            raise NexusError(UNAVAILABLE)
        started = time.perf_counter()
        try:
            result = evaluate(decode(row["program"]), arguments)
        except NexusError:
            db.execute("UPDATE worker_jobs SET rejected=rejected+1 WHERE job=?", (row["job"],))
        else:
            duration = 1000 * (time.perf_counter() - started)
            db.execute(
                "UPDATE worker_jobs SET uses=uses+1,use_ms=use_ms+? WHERE job=?",
                (duration, row["job"]),
            )
            return result
    raise NexusError("Invalid reduction input.")


def signal(row):
    # Keep the worker's input independent of operator paths, registry contents and raw telemetry.
    return {
        **{
            key: row[key]
            for key in ("source", "label", "revision", "reason", "calls", "failures", "expensive")
        },
        "mean_ms": round(row["elapsed"] / row["calls"], 3),
    }


def claim(learner, profile, view):
    """Serialize claims, then release SQLite before any worker process starts."""
    epoch = view.worker["epoch"]
    with learner._connection() as db:
        # Never retry an ambiguous interrupted process on startup. The operator
        # must reconcile its external receipt first, using the stable job ID.
        db.execute(
            "UPDATE worker_jobs SET state='failed',problem='interrupted',claim=NULL "
            "WHERE profile=? AND epoch=? AND state='running' AND started<?",
            (profile, epoch, time.time() - 900),
        )
        for row in db.execute(
            "SELECT * FROM worker_jobs WHERE profile=? AND epoch=? AND state='pending' AND current=1 ORDER BY rowid",
            (profile, epoch),
        ):
            if not relevant(row, view):
                _supersede(db, row["job"])
                continue
            token = uuid.uuid4().hex
            db.execute(
                "UPDATE worker_jobs SET state='running',claim=?,attempts=attempts+1,started=?,problem=NULL WHERE job=?",
                (token, time.time(), row["job"]),
            )
            return row, token
    return None


def claimed(learner, profile, view, job, token):
    with learner._connection(write=False) as db:
        row = db.execute(
            "SELECT * FROM worker_jobs WHERE profile=? AND job=? AND current=1 AND state='running' AND claim=?",
            (profile, job, token),
        ).fetchone()
    return bool(row and relevant(row, view))


def finish(
    learner,
    profile,
    view,
    job,
    token,
    *,
    state,
    problem=None,
    program=None,
    benchmark=None,
    description=None,
):
    with learner._connection() as db:
        row = db.execute(
            "SELECT * FROM worker_jobs WHERE profile=? AND job=? AND current=1 AND state='running' AND claim=?",
            (profile, job, token),
        ).fetchone()
        if not row:
            return "superseded"
        if not relevant(row, view):
            _supersede(db, job)
            return "superseded"
        name = None
        if state in ("active", "candidate"):
            stem = re.sub("[^a-z0-9_]", "_", row["label"].lower())[:30]
            name = PREFIX + stem + "_" + job[:12]
        db.execute(
            "UPDATE worker_jobs SET state=?,problem=?,program=?,benchmark=?,description=?,name=?,claim=NULL WHERE job=?",
            (
                state,
                problem,
                encode(program) if program else None,
                encode(benchmark) if benchmark else None,
                description,
                name,
                job,
            ),
        )
    return state


def inspect(learner, profile, view, job=None):
    with learner._connection(write=False) as db:
        if job:
            rows = db.execute(
                "SELECT * FROM worker_jobs WHERE profile=? AND job=?", (profile, job)
            ).fetchall()
            if not rows:
                raise NexusError("Unknown worker job for this profile.")
        else:
            rows = db.execute(
                "SELECT * FROM worker_jobs WHERE profile=? AND state!='observing' ORDER BY rowid DESC LIMIT 100",
                (profile,),
            ).fetchall()
    entries = []
    for row in rows:
        item = {
            key: row[key]
            for key in ("job", "state", "problem", "attempts", "name", "uses", "rejected")
        }
        item.update(signal(row))
        item["current"] = relevant(row, view)
        if not item["current"] and item["state"] in (
            "pending",
            "running",
            "candidate",
            "active",
            "proposed",
        ):
            item["state"] = "superseded"
        item["mean_use_ms"] = round(row["use_ms"] / row["uses"], 4) if row["uses"] else None
        if row["benchmark"]:
            item["benchmark"] = decode(row["benchmark"])
        if job and row["program"]:
            item["program"] = decode(row["program"])
            if row["name"]:
                item["tool"] = descriptor(row)
        entries.append(item)
    return (
        entries[0]
        if job
        else {
            "enabled": bool(view.worker),
            "auto": bool(view.worker and view.worker["auto"]),
            "jobs": entries,
        }
    )


def annotate(report, learner, profile, view):
    """Do not send an already solved job back to a maintainer as a missing tool."""
    report["worker"] = inspect(learner, profile, view)
    with learner._connection(write=False) as db:
        rows = db.execute(
            "SELECT * FROM worker_jobs WHERE profile=? AND epoch=? AND state='active' AND current=1",
            (profile, view.worker["epoch"]),
        )
        solved = {(r["source"], r["label"]): r["name"] for r in rows if relevant(r, view)}
    remaining = []
    for gap in report["gaps"]:
        name = solved.get((gap.get("source"), gap.get("label")))
        if name and gap["reason"] == "repeated_external":
            report["suggestions"].append(
                {
                    "action": "use_existing",
                    "source": gap["source"],
                    "label": gap["label"],
                    "tool": name,
                }
            )
        else:
            remaining.append(gap)
    report["gaps"] = remaining


def transition(learner, profile, view, job, action, *, reconciled=False):
    with learner._connection() as db:
        row = db.execute(
            "SELECT * FROM worker_jobs WHERE profile=? AND job=?", (profile, job)
        ).fetchone()
        if not row or not relevant(row, view):
            raise NexusError("No matching current job for this profile.")
        if action == "promote" and row["state"] == "candidate" and row["benchmark"]:
            descriptor(row)  # Recheck the closed format before publishing.
            target = "active"
        elif action == "retire" and row["state"] in (
            "active",
            "candidate",
            "pending",
            "running",
            "proposed",
        ):
            target = "retired"
        elif action == "retry" and row["state"] in ("failed", "deferred") and reconciled:
            target = "pending"
        else:
            raise NexusError(
                "Invalid job transition. Check the state and reconcile any uncertain result."
            )
        db.execute(
            "UPDATE worker_jobs SET state=?,claim=NULL,problem=NULL WHERE job=?", (target, job)
        )
    return {"job": job, "state": target}
