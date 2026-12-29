"""Explicit local command timing. Never reachable through a gateway tool."""

from __future__ import annotations

import hmac
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

from .errors import NexusError
from .gateway import Gateway
from .improve.handoff import revision
from .validation import encode, slug


def _anonymous_label(gateway: Gateway, program: list[str]) -> str:
    with closing(sqlite3.connect(gateway.learner.path)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS aliases(profile TEXT PRIMARY KEY, salt BLOB NOT NULL)"
        )
        db.execute("INSERT OR IGNORE INTO aliases VALUES(?, ?)", (gateway.profile, os.urandom(32)))
        key = db.execute("SELECT salt FROM aliases WHERE profile=?", (gateway.profile,)).fetchone()[
            0
        ]
    signature = hmac.digest(key, encode(program).encode(), "sha256")
    return "job-" + signature.hex()[:24]


def track(
    gateway: Gateway, kind: str, label: str | None, program: list[str], version: str = "1"
) -> int:
    view = gateway.store.view(gateway.profile)
    if view.mode == "off":
        raise NexusError("Enable local improvement before tracking an external command.")
    if not program or not program[0]:
        raise NexusError("Put the explicit local command after --.")
    if os.name == "nt" and program[0].lower().endswith((".cmd", ".bat")):
        raise NexusError("Use a native executable for Windows tracking.")
    revision(version)
    label = slug(label) if label is not None else _anonymous_label(gateway, program)
    learner = gateway.learner
    started = time.perf_counter()
    try:
        # Deliberately run as the local operator with normal stdin, stdout and stderr.
        result = subprocess.run(program, check=False, shell=False)
    except OSError:
        raise NexusError("Could not start the local program.") from None
    code = result.returncode
    event = {
        "kind": kind,
        "revision": version,
        "label": label,
        "ok": code == 0,
        "elapsed_ms": (time.perf_counter() - started) * 1000,
    }
    try:
        view = gateway.store.view(gateway.profile)
        if view.mode != "off":
            all_tools, eligible = gateway._maps(view)
            learner.external(
                gateway.profile,
                event,
                eligible,
                threshold=view.threshold,
                all_tools=all_tools,
                worker=view.worker,
            )
    except Exception:  # noqa: BLE001 - An observation cannot change a completed command's exit code.
        print("The program finished, but its timing could not be recorded.", file=sys.stderr)
    return code if code >= 0 else 128 - code
