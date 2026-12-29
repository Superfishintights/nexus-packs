"""Operator-owned acceptance tests and executable bindings for a coding worker."""

from __future__ import annotations

import json
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from nexus_packs.errors import NexusError
from nexus_packs.validation import decode, digest, encode, parts, size, slug, validate_value

from .handoff import revision
from .reduction import evaluate, input_schema, validate_program
from .worker_process import pin_worker, run_worker


def _require(condition):
    if not condition:
        raise NexusError(
            "Invalid worker policy. Check the format, commands, rules and synthetic cases."
        )


def _cases(cases, *, family=False):
    _require(isinstance(cases, list) and 1 <= len(cases) <= 8)
    size(cases, 24 * 1024)
    for pair in cases:
        _require(isinstance(pair, dict))
        evaluate({"where": [], "reduce": "count"}, pair.get("arguments"))
        if family:
            _require(pair.keys() == {"arguments"})
            continue
        _require(pair.keys() == {"arguments", "expected"})
        expected = pair["expected"]
        _require(
            isinstance(expected, dict)
            and expected.keys() == {"value"}
            and type(expected["value"]) is int
            and abs(expected["value"]) <= 10**12
        )


@dataclass(frozen=True)
class Policy:
    path: Path
    document: dict
    pin: str
    rules: dict
    references: dict
    fingerprint: str

    def settings(self, auto: bool) -> dict:
        if auto and not any(rule["auto"] for rule in self.rules.values()):
            raise NexusError("No rule in this file authorises automatic promotion.")
        return {
            "policy": self.fingerprint,
            "routes": [list(key) for key in self.rules],
            "unlisted": self.document["unlisted"],
            "auto": auto,
        }


def load(path: Path) -> Policy:
    path = path.expanduser().absolute()
    try:
        with path.open("rb") as source:
            doc = decode(source.read(131073), 131072)
    except OSError:
        raise NexusError("Cannot read the worker policy.") from None
    _require(
        isinstance(doc, dict)
        and doc.keys() == {"format", "command", "unlisted", "timeout", "rules"}
    )
    _require(type(doc["format"]) is int and doc["format"] == 1 and type(doc["unlisted"]) is bool)
    _require(type(doc["timeout"]) is int and 1 <= doc["timeout"] <= 60)
    _require(
        isinstance(doc["rules"], list)
        and len(doc["rules"]) <= 32
        and (doc["unlisted"] or doc["rules"])
    )
    pin = pin_worker(doc["command"])
    rules, refs = {}, {}
    for rule in doc["rules"]:
        _require(
            isinstance(rule, dict)
            and rule.keys() - {"reference"}
            == {"source", "label", "revision", "description", "examples", "checks", "auto"}
        )
        _require(rule["source"] in ("script", "task", "command", "gateway"))
        _require(isinstance(rule["label"], str))
        family = rule["label"].endswith("-*")
        if rule["source"] == "gateway":
            parts(rule["label"])
            _require(rule["revision"] == "1")
        else:
            slug(rule["label"].removesuffix("-*"))
            _require(not rule["label"].startswith("job-"))
        key = (rule["source"], rule["label"], revision(rule["revision"]))
        _require(key not in rules and type(rule["auto"]) is bool)
        _require(
            isinstance(rule["description"], str)
            and 0 < len(rule["description"].strip()) <= 240
            and rule["description"].isprintable()
        )
        _cases(rule["examples"], family=family)
        _cases(rule["checks"], family=family)
        combined = rule["examples"] + rule["checks"]
        _require(len({digest(c["arguments"]) for c in combined}) == len(combined))
        if family:
            _require("reference" in rule and len(rule["examples"]) >= 2 and len(combined) <= 8)
        else:
            _require(len({c["expected"]["value"] for c in combined}) >= 2)
        if "reference" in rule:
            refs[key] = pin_worker(rule["reference"])
        if rule["auto"]:
            _require(key in refs and len(rule["checks"]) >= 2)
        rules[key] = rule
    return Policy(path, doc, pin, rules, refs, digest([doc, pin, list(refs.values())]))


def training(rule, label, reference_pin, timeout, *, check):
    """A family uses the trusted old implementation as its synthetic oracle."""
    if not rule["label"].endswith("-*"):
        return rule
    examples = []
    for case in rule["examples"]:
        check()
        result = run_worker(
            rule["reference"], reference_pin, {"label": label, **case}, timeout=timeout
        )
        examples.append({**case, "expected": result})
    _cases(examples)
    _require(len({c["expected"]["value"] for c in examples}) >= 2)
    return {**rule, "examples": examples}


def _coverage(program, examples):
    rows = [row for c in examples for row in c["arguments"]["rows"]]
    if not rows:
        return False
    # A candidate cannot introduce unobserved field names or filter literals.
    return all(
        any(
            cond["field"] in row and encode(row[cond["field"]]) == encode(cond["equals"])
            for row in rows
        )
        for cond in program["where"]
    )


def benchmark(program, rule, reference_pin, timeout, *, check, label):
    """Test only operator-provided fixtures. Never replay observed actions or inputs."""
    validate_program(program)
    if not _coverage(program, rule["examples"]):
        raise NexusError("Unobserved candidate predicate.")
    schema = input_schema(program)
    trial, previous, values = [], [], []
    for example in rule["examples"] + rule["checks"]:
        args = example["arguments"]
        validate_value(schema, args)
        before = time.perf_counter_ns()
        value = evaluate(program, args)
        trial.append(time.perf_counter_ns() - before)
        values.append(value)
        if "expected" in example and encode(value) != encode(example["expected"]):
            raise NexusError("Incorrect result on an operator fixture.")
    # The learner must reject invalid and augmented requests regardless of the rule.
    for invalid in ({"rows": "bad"}, {"rows": [], "command": "invalid"}):
        try:
            evaluate(program, invalid)
        except NexusError:
            continue
        raise NexusError("Candidate accepted malformed input.")
    if reference_pin:
        for example, actual in zip(rule["checks"], values[len(rule["examples"]) :], strict=True):
            check()
            args = example["arguments"]
            if rule["label"].endswith("-*"):
                args = {"label": label, "arguments": args}
            before = time.perf_counter_ns()
            baseline = run_worker(rule["reference"], reference_pin, args, timeout=timeout)
            previous.append(time.perf_counter_ns() - before)
            if encode(baseline) != encode(actual):
                raise NexusError("Reference result did not agree with an operator fixture.")
    # Compare matched held-out cases. Include process startup in the old CLI path.
    measured = trial[len(rule["examples"]) :]
    return {
        "training": len(rule["examples"]),
        "held_out": len(measured),
        "invalid_denied": 2,
        "reference_calls": len(previous),
        "training_reference_calls": len(rule["examples"]) if rule["label"].endswith("-*") else 0,
        "candidate_processes": 0,
        "candidate_median_ms": round(statistics.median(measured) / 1e6, 5),
        "reference_median_ms": round(statistics.median(previous) / 1e6, 5) if previous else None,
        "faster": bool(previous and statistics.median(measured) < statistics.median(previous)),
    }


def _case(open_values, closed):
    rows = [{"state": "open", "minutes": n} for n in open_values]
    rows.insert(1, {"state": "closed", "minutes": closed})
    return {"arguments": {"rows": rows}, "expected": {"value": sum(open_values)}}


def example(directory, *, family=False):
    """Write a standalone, reviewable example. Nothing here runs or enables a worker."""
    root = directory.expanduser().absolute()
    try:
        root.mkdir(mode=0o700)
    except OSError:
        raise NexusError("Choose a new example directory under an existing parent.") from None
    for file in ("infer.py", "previous.py"):
        (root / file).write_bytes(Path(__file__).with_name(file).read_bytes())
    python = [sys.executable, "-I", "-S"]
    config = {
        "format": 1,
        "command": [*python, str(root / "infer.py")],
        "unlisted": False,
        "timeout": 10,
        "rules": [
            {
                "source": "script",
                "label": "open-minutes",
                "revision": "1",
                "auto": True,
                "description": "Sum integer minutes from input rows whose state is open.",
                "examples": [_case([6, 10], 4), _case([23], 8)],
                "checks": [_case([], 99), _case([2, 3, 7], 11), _case([40, 5], 0)],
                "reference": [*python, str(root / "previous.py")],
            }
        ],
    }
    if family:
        rule = config["rules"][0]
        rule.update(
            label="minutes-*",
            description="Sum minutes for the state named after minutes- in the task label.",
        )
        # Each label gets new targets from the fixed reference, using the same
        # public rows. No task label ever becomes a command or file path.
        for section in ("examples", "checks"):
            for index, pair in enumerate(rule[section]):
                del pair["expected"]
                pair["arguments"]["rows"].append({"state": "closed", "minutes": index + 2})
    for filename, data in (
        ("policy.json", config),
        ("input.json", _case([12, 17], 60)["arguments"]),
    ):
        (root / filename).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"created": ["policy.json", "input.json", "infer.py", "previous.py"], "enabled": False}
