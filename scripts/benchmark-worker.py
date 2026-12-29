"""Compare the same synthetic task through an old script, a new command and a warm MCP session."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mcp import Client, StdioServerParameters


def run(command, payload=None, denied=False):
    result = subprocess.run(
        command,
        input=payload,
        capture_output=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == int(denied), command[0]
    return json.loads(result.stderr if denied else result.stdout)


def measure(samples):
    return {
        "correct": len(samples),
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": round(sorted(samples)[math.ceil(len(samples) * 0.95) - 1], 3),
    }


async def compare(root, rounds):
    lab = root / "example"
    app = [sys.executable, "-B", "-m", "nexus_packs", "--home", str(root / "state")]
    original = [sys.executable, "-I", "-S", str(lab / "previous.py")]
    config = ["--config", str(lab / "policy.json")]
    run([*app, "init"])
    run([*app, "worker", "example", str(lab)])
    run([*app, "improve", "configure", "local", "--mode", "auto"])
    run([*app, "worker", "enable", "local", *config, "--trust", "--allow-auto"])
    assert not run([*app, "search", "--pack", "recipes"])["tools"]
    for _ in range(3):
        recorded = run(
            [
                *app,
                "improve",
                "track",
                "local",
                "--kind",
                "script",
                "--label",
                "open-minutes",
                "--",
                *original,
            ],
            (lab / "input.json").read_bytes(),
        )
        assert recorded == {"value": 29}
    start = time.perf_counter()
    receipt = run([*app, "worker", "run", "local", *config, "--once"])
    build_ms = (time.perf_counter() - start) * 1000
    assert receipt["processed"] == 1 and receipt["jobs"][0]["state"] == "active"
    job = run([*app, "worker", "status", "local"])["jobs"][0]
    name = job["name"]
    run([*app, "profile", "create", "unrelated"])
    run(
        [*app, "call", name, "--profile", "unrelated", "--args", "-"],
        (lab / "input.json").read_bytes(),
        denied=True,
    )
    server = StdioServerParameters(command=app[0], args=[*app[1:], "serve"])
    samples = {"standalone_script": [], "cold_cli": [], "connected_mcp": []}
    rng = random.Random(7)
    async with Client(server, read_timeout_seconds=30) as client:
        for step in range(rounds + 1):
            rows = [
                {"state": rng.choice(["open", "closed"]), "minutes": rng.randint(0, 200)}
                for _ in range(rng.randint(10, 100))
            ]
            args = {"rows": rows}
            data = json.dumps(args, separators=(",", ":")).encode()
            expected = {"value": sum(r["minutes"] for r in rows if r["state"] == "open")}
            order = list(samples)
            rng.shuffle(order)
            for route in order:
                start = time.perf_counter()
                if route == "standalone_script":
                    value = run(original, data)
                elif route == "cold_cli":
                    value = run([*app, "call", name, "--args", "-"], data)["result"]
                else:
                    answer = await client.call_tool(
                        "invoke_tool", {"name": name, "arguments": args}
                    )
                    assert not answer.is_error
                    value = answer.structured_content["result"]
                elapsed = (time.perf_counter() - start) * 1000
                assert value == expected
                if step:
                    samples[route].append(elapsed)
        run([*app, "worker", "retire", "local", job["job"]])
        rejected = await client.call_tool("invoke_tool", {"name": name, "arguments": args})
        assert rejected.is_error
        assert run([*app, "worker", "status", "local"])["jobs"][0]["state"] == "retired"
    return {
        "rounds": rounds,
        "worker_once_ms": round(build_ms, 3),
        "worker_check": job["benchmark"],
        "other_profile_denied": True,
        "retirement_verified": True,
        "matched_paths": {route: measure(values) for route, values in samples.items()},
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--rounds", type=int, default=30)
    args = cli.parse_args()
    if args.rounds < 1 or not __debug__:
        cli.error("Use positive rounds and enable Python assertions.")
    with tempfile.TemporaryDirectory() as temp:
        print(json.dumps(asyncio.run(compare(Path(temp), args.rounds)), indent=2))
