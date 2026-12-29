"""Example prior command. It reads one synthetic JSON fixture from stdin."""

import json
import sys


def main():
    data = json.loads(sys.stdin.buffer.read(131072))
    state = "open"
    if "label" in data:
        state = data["label"].removeprefix("minutes-")
        data = data["arguments"]
    total = 0
    for row in data["rows"]:
        if row["state"] == state:
            total += row["minutes"]
    print(json.dumps({"value": total}))


if __name__ == "__main__":
    main()
