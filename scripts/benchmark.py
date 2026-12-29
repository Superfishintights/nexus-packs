"""Compare three ways to run the same two reads. No accounts or network required."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import statistics
import tempfile
import time
from pathlib import Path

from fastmcp import Client

from nexus_packs.registry import Registry
from nexus_packs.search import SearchIndex
from nexus_packs.server import create_server
from nexus_packs.validation import encode


def latencies(values):
    ordered = sorted(values)
    return {
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[math.ceil(len(ordered) * 0.95) - 1], 3),
    }


def search_benchmark(count):
    # Measure only indexing and local ranked search over an already filtered snapshot.
    rows = {
        f"lab.operation_{i}": {
            "description": f"Read instrument {i}",
            "effect": "read",
            "input_schema": {},
        }
        for i in range(count)
    }
    start = time.perf_counter()
    index = SearchIndex(rows)
    built = (time.perf_counter() - start) * 1000
    samples = []
    for i in random.Random(7).sample(range(count), 30):
        start = time.perf_counter()
        reply = index.search(f"instrument {i}")
        samples.append(1000 * (time.perf_counter() - start))
        assert reply["tools"][0]["name"] == f"lab.operation_{i}"
    return {
        "definitions": count,
        "index_ms": round(built, 3),
        "correct": len(samples),
        "engine": "weighted-keywords",
        **latencies(samples),
    }


async def compare(rounds):
    with tempfile.TemporaryDirectory() as temp:
        registry = Registry(Path(temp))
        registry.initialize()
        registry.configure("local", "auto", 3)
        server, session = create_server(registry)
        samples = {name: [] for name in ("individual", "batch", "recipe")}
        sizes = {}
        rng = random.Random(17)
        expected = [{"lines": 1, "words": 2, "characters": 8}, {"text": "GREEN"}]
        calls = [
            {"name": "demo.stats", "arguments": {"text": "blue sky"}},
            {"name": "demo.upper", "arguments": {"text": "green"}},
        ]
        try:
            async with Client(server) as client:
                for _ in range(3):
                    for call in calls:
                        await client.call_tool("invoke_tool", call)
                found = await client.call_tool("search_tools", {"pack": "recipes"})
                (recipe,) = found.structured_content["tools"]
                request = {
                    "name": recipe["name"],
                    "arguments": {
                        f"step_{i}": call["arguments"] for i, call in enumerate(calls, 1)
                    },
                }
                jobs = {
                    "individual": [("invoke_tool", c) for c in calls],
                    "batch": [("batch_read", {"calls": calls})],
                    "recipe": [("invoke_tool", request)],
                }
                for iteration in range(rounds + 1):
                    order = list(jobs)
                    rng.shuffle(order)
                    for name in order:
                        start = time.perf_counter()
                        replies = [
                            (await client.call_tool(method, params)).structured_content
                            for method, params in jobs[name]
                        ]
                        duration = 1000 * (time.perf_counter() - start)
                        if name == "individual":
                            results = [reply["result"] for reply in replies]
                        else:
                            group = replies[0] if name == "batch" else replies[0]["result"]
                            assert group["complete"] is True
                            results = [row["result"] for row in group["results"]]
                        assert results == expected
                        if iteration:
                            samples[name].append(duration)
                            sizes[name] = sum(len(encode(item).encode()) for item in replies)
                registry.revoke("local", ["demo.stats"])
                blocked = await client.call_tool("invoke_tool", request, raise_on_error=False)
                assert blocked.is_error
            return {
                route: {
                    **latencies(samples[route]),
                    "calls": len(jobs[route]),
                    "result_bytes": sizes[route],
                    "correct": len(samples[route]),
                }
                for route in jobs
            }
        finally:
            session.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=50)
    args = parser.parse_args()
    if args.rounds < 1 or not __debug__:
        parser.error("Use positive rounds and normal Python assertion checks.")
    print(
        json.dumps(
            {
                "mcp_in_memory": asyncio.run(compare(args.rounds)),
                "synthetic_search": [search_benchmark(n) for n in (500, 20000)],
            },
            indent=2,
        )
    )
