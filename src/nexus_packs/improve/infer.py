"""Isolated example worker. Search a small finite space using only synthetic examples."""

import json
import sys

_MAX_BYTES = 128 * 1024


def _reject_nonfinite(_):
    raise ValueError


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _cell(key, value):
    return (
        1 <= len(key) <= 32
        and key.isascii()
        and key[0].isalpha()
        and key.replace("_", "a").isalnum()
        and (
            value is None
            or type(value) is bool
            or (type(value) is int and abs(value) <= 1_000_000_000)
            or (type(value) is str and len(value) <= 128)
        )
    )


def _sample(example):
    if type(example) is not dict or example.keys() != {"arguments", "expected"}:
        raise ValueError
    args, expected = example["arguments"], example["expected"]
    if (
        type(args) is not dict
        or args.keys() != {"rows"}
        or type(args["rows"]) is not list
        or len(args["rows"]) > 1000
        or type(expected) is not dict
        or expected.keys() != {"value"}
        or type(expected["value"]) is not int
        or abs(expected["value"]) > 10**12
    ):
        raise ValueError
    for row in args["rows"]:
        if type(row) is not dict or len(row) > 32 or not all(_cell(k, v) for k, v in row.items()):
            raise ValueError
    return args["rows"], expected["value"]


def _result(rows, op, field):
    if op == "count":
        return len(rows)
    values = [row[field] for row in rows]
    if op == "count_distinct":
        return len({(type(v), v) for v in values})
    if op == "sum":
        return sum(values)
    if not values:
        return None
    return min(values) if op == "min" else max(values)


def infer(examples):
    if type(examples) is not list or not 1 <= len(examples) <= 8:
        return None
    if len(json.dumps(examples, ensure_ascii=False, separators=(",", ":")).encode()) > 24 * 1024:
        return None
    samples = [_sample(example) for example in examples]
    rows = [row for batch, _ in samples for row in batch]
    if not rows:
        return None
    fields = sorted(set.intersection(*(set(row) for row in rows)))
    filters = [(None, None)]
    reductions = [("count", None)]
    for key in fields:
        values = dict.fromkeys((type(row[key]), row[key]) for row in rows)
        if len(values) > 1:  # Skip predicates that would always be true.
            filters.extend((key, v) for _, v in values)
            if len(filters) > 129:
                return None
        reductions.append(("count_distinct", key))
        if all(kind is int for kind, _ in values):
            reductions.extend((op, key) for op in ("sum", "min", "max"))

    candidate = None
    for key, value in filters:
        batches = [
            (
                [
                    r
                    for r in batch
                    if key is None or (type(r[key]) is type(value) and r[key] == value)
                ],
                target,
            )
            for batch, target in samples
        ]
        for op, field in reductions:
            if all(_result(batch, op, field) == target for batch, target in batches):
                if candidate is not None:
                    return None  # Ambiguous evidence.
                where = [] if key is None else [{"field": key, "equals": value}]
                candidate = {"where": where, "reduce": op}
                if field is not None:
                    candidate["field"] = field
    return candidate


def main():
    answer = {"format": 1, "job": "", "outcome": "defer"}
    try:
        raw = sys.stdin.buffer.read(_MAX_BYTES + 1)
        envelope = json.loads(
            raw.decode(), object_pairs_hook=_unique, parse_constant=_reject_nonfinite
        )
        if type(envelope) is not dict:
            raise ValueError
        job = envelope.get("job")
        if (
            type(job) is not str
            or not 1 <= len(job) <= 128
            or any(ch not in "0123456789abcdefABCDEF" for ch in job)
        ):
            raise ValueError
        answer["job"] = job
        if (
            len(raw) <= _MAX_BYTES
            and envelope.keys() == {"format", "job", "signal", "examples"}
            and type(envelope["format"]) is int
            and envelope["format"] == 1
            and type(envelope["signal"]) is dict
        ):
            program = infer(envelope["examples"])
            if program is not None:
                answer.update(outcome="candidate", program=program)
    except (ValueError, RecursionError, OverflowError):
        pass
    print(json.dumps(answer, separators=(",", ":")))


if __name__ == "__main__":
    main()
