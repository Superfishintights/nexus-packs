#!/usr/bin/env python3
"""A small trusted program that reports its own command specification."""

import argparse
import json

parser = argparse.ArgumentParser()
parser.add_argument("--version", action="version", version="catalog 1.0")
parser.add_argument("--spec", action="store_true")
lookup = parser.add_subparsers().add_parser("lookup")
lookup.add_argument("item")
lookup.add_argument("--units", choices=("metric", "imperial"), default="metric")
args = parser.parse_args()
if args.spec:
    print(
        json.dumps(
            {
                "schema": 1,
                "commands": [
                    {
                        "path": ["lookup"],
                        "description": "Find an item and show its length.",
                        "positionals": ["item"],
                        "options": {"--units": {"type": "string", "enum": ["metric", "imperial"]}},
                        "output": "json",
                    }
                ],
            }
        )
    )
elif hasattr(args, "item"):
    lengths = {"pen": 14, "ruler": 30}
    cm = lengths.get(args.item)
    length = None
    if cm is not None:
        length = f"{cm} cm" if args.units == "metric" else f"{cm / 2.54:.1f} in"
    print(json.dumps({"item": args.item, "length": length}))
else:
    parser.print_help()
