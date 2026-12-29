"""Compare the shipping search with a simple FTS5 baseline on a local public API spec.

The read and write requests are search labels. No service actions are executed.
"""

import argparse
import asyncio
import json
import re
import sqlite3
import statistics
import time
from contextlib import closing
from pathlib import Path

from nexus_packs.packs import discover, library
from nexus_packs.search import SearchIndex


class FullText:
    def __init__(self, catalog):
        self.db = sqlite3.connect(":memory:")
        self.db.execute(
            "CREATE VIRTUAL TABLE lookup USING fts5("
            "name, description, parameters, pack UNINDEXED, effect UNINDEXED, "
            "tokenize='porter unicode61')"
        )
        self.db.executemany(
            "INSERT INTO lookup VALUES (?,?,?,?,?)",
            [
                (
                    name,
                    tool["description"],
                    " ".join(tool["input_schema"].get("properties", {})),
                    name.partition(".")[0],
                    tool["effect"],
                )
                for name, tool in catalog.items()
            ],
        )
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")

    def search(self, query):
        words = list(dict.fromkeys(re.findall(r"[^\W_]+", query.casefold())))[:32]
        text = " OR ".join(f'"{word}"' for word in words)
        count = self.db.execute(
            "SELECT count(*) FROM lookup WHERE lookup MATCH ?", (text,)
        ).fetchone()[0]
        rows = self.db.execute(
            "SELECT name FROM lookup WHERE lookup MATCH ? "
            "ORDER BY (name=?) DESC, bm25(lookup,6,1,0.5), name LIMIT 8",
            (text, query.strip()),
        )
        return {"tools": [{"name": name} for (name,) in rows], "total": count}


def measure(engine, catalog, requests):
    start = time.perf_counter()
    index = engine(catalog)
    built = 1000 * (time.perf_counter() - start)
    times = []
    ranks = []
    missed = []
    try:
        for query, target in requests:
            start = time.perf_counter()
            names = [row["name"] for row in index.search(query)["tools"]]
            times.append(1000 * (time.perf_counter() - start))
            ranks.append(names.index(target) + 1 if target in names else None)
            if target not in names:
                missed.append(target)
    finally:
        if isinstance(index, FullText):
            index.db.close()
    return {
        "build_ms": round(built, 3),
        "median_ms": round(statistics.median(times), 4),
        "correct_at": {k: sum(r is not None and r <= k for r in ranks) for k in (1, 3, 8)},
        "reciprocal_rank_at_8": round(sum(1 / r for r in ranks if r) / len(ranks), 3),
        "missing_from_top_eight": missed,
    }


async def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--spec", required=True, type=Path, help="Path to a downloaded public n8n specification"
    )
    args = cli.parse_args()
    if not args.spec.is_file():
        cli.error("Provide a local OpenAPI file.")
    fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/search-requests.json"
    requests = json.loads(fixture.read_text(encoding="utf-8"))
    spec = library("n8n")
    spec["source"]["spec"] = str(args.spec.resolve())
    docs = [await discover(x, trust=True) for x in (spec, "demo", "github")]
    catalog = {doc["name"] + "." + tool["name"]: tool for doc in docs for tool in doc["tools"]}
    if any(target not in catalog for _, target in requests):
        cli.error("This specification no longer contains all benchmark targets.")
    result = {"definitions": len(catalog), "requests": len(requests)}
    with closing(sqlite3.connect(":memory:")) as db:
        supported = db.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]
    if supported:
        result["full_text"] = measure(FullText, catalog, requests)
    else:
        result["full_text"] = "SQLite FTS5 unavailable"
    result["weighted_keywords"] = measure(SearchIndex, catalog, requests)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
