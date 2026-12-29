"""The trusted worker proposes data. A separate interpreter validates and applies it."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from nexus_packs.errors import NexusError
from nexus_packs.improve import reduction
from nexus_packs.improve.reduction import evaluate, input_schema, validate_program
from nexus_packs.validation import validate_value

OPEN = {"field": "state", "equals": "open"}
SUM = {"where": [OPEN], "reduce": "sum", "field": "minutes"}
COUNT = {"where": [], "reduce": "count"}
JOB = "d0ca" * 16


def sample(rows, target):
    return {"arguments": {"rows": rows}, "expected": {"value": target}}


def run_worker(examples, **edits):
    envelope = {
        "format": 1,
        "job": JOB,
        "signal": {"label": "unrelated"},
        "examples": examples,
        **edits,
    }
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(Path(reduction.__file__).with_name("infer.py"))],
        input=json.dumps(envelope),
        text=True,
        capture_output=True,
        check=True,
        timeout=5,
    )
    assert not result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "program,examples",
    [
        (
            SUM,
            [
                sample(
                    [
                        {"state": "open", "minutes": 3},
                        {"state": "closed", "minutes": 15},
                        {"state": "open", "minutes": 6},
                    ],
                    9,
                ),
                sample([{"state": "open", "minutes": 4}, {"state": "closed", "minutes": 9}], 4),
            ],
        ),
        (
            {"where": [{"field": "active", "equals": True}], "reduce": "max", "field": "points"},
            [
                sample(
                    [
                        {"active": True, "points": 8},
                        {"active": 1, "points": 22},
                        {"active": True, "points": 5},
                    ],
                    8,
                ),
                sample([{"active": True, "points": 3}, {"active": False, "points": 7}], 3),
            ],
        ),
        (
            {"where": [], "reduce": "min", "field": "price"},
            [
                sample([{"price": -7}, {"price": 9}, {"price": 3}], -7),
                sample([{"price": -5}, {"price": 7}], -5),
            ],
        ),
        (
            {"where": [OPEN], "reduce": "count"},
            [
                sample([{"state": "open"}] * 2 + [{"state": "closed"}], 2),
                sample([{"state": "open"}] * 3 + [{"state": "closed"}], 3),
            ],
        ),
        (
            {"where": [], "reduce": "count_distinct", "field": "team"},
            [
                sample([{"team": x} for x in "abbc"], 3),
                sample([{"team": x} for x in "abcdd"], 4),
            ],
        ),
    ],
)
def test_isolated_worker_infers_a_unique_program(program, examples):
    candidate = run_worker(examples, signal={"label": "do not infer from this", "mean_ms": 12.5})
    assert candidate == {"format": 1, "job": JOB, "outcome": "candidate", "program": program}
    for item in examples:
        validate_value(input_schema(program), item["arguments"])
        assert evaluate(candidate["program"], item["arguments"]) == item["expected"]


def test_worker_defers_unknown_ambiguous_unbounded_or_malformed_examples():
    ambiguous = sample([{"n": 7}], 7)
    unique = sample([{"n": 4}, {"n": 5}], 9)
    for examples in (
        [],
        [ambiguous],
        [sample([{"n": 2}], 99)],
        [unique] * 9,
        [sample([{"n": i} for i in range(130)], 8385)],
        [sample([{"key": "a" * 128}] * 200, 200)],
        [sample([{"n": 1.0}], 1)],
        [sample([{"n": 1}], True)],
        [sample([{"nested": {}}], 1)],
        [{**unique, "source": "ignored"}],
    ):
        assert run_worker(examples) == {"format": 1, "job": JOB, "outcome": "defer"}
    for edits in ({"format": True}, {"signal": []}, {"command": "ignored"}):
        assert run_worker([unique], **edits) == {"format": 1, "job": JOB, "outcome": "defer"}


def test_injection_strings_remain_plain_data(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    marker = Path("never")
    text = f"open({str(marker)!r},'w')"
    args = {"rows": [{"status": text}, {"status": "no"}, {"status": text}]}
    program = {"where": [{"field": "status", "equals": text}], "reduce": "count"}
    validate_value(input_schema(program), args)
    assert evaluate(program, args) == {"value": 2}
    assert run_worker([sample([{}, {}], 2)], signal={"label": text})["program"] == COUNT
    assert not marker.exists()


def test_exact_types_four_conditions_and_empty_matches():
    filters = [
        {"field": key, "equals": value}
        for key, value in {"a": True, "b": 0, "c": None, "d": "x"}.items()
    ]
    program = {"where": filters, "reduce": "sum", "field": "n"}
    row = {"a": True, "b": 0, "c": None, "d": "x", "n": -12}
    args = {"rows": [row, {**row, "a": 1}, {**row, "b": False}]}
    assert evaluate(program, args) == {"value": -12}
    values = [False, 0, 1, True, None, "1", 1, None]
    distinct = {"where": [], "reduce": "count_distinct", "field": "v"}
    assert evaluate(distinct, {"rows": [{"v": v} for v in values]}) == {"value": 6}
    for op in (SUM, COUNT, distinct):
        assert evaluate(op, {"rows": []}) == {"value": 0}
    for op in ("min", "max"):
        rule = {**SUM, "reduce": op}
        for bad in ({"rows": []}, {"rows": [{"state": "closed", "minutes": 0}]}):
            with pytest.raises(NexusError):
                validate_value(input_schema(rule), bad)
            with pytest.raises(NexusError):
                evaluate(rule, bad)


def test_program_is_closed_and_errors_hide_values():
    for invalid in (
        None,
        {},
        {**COUNT, "field": "extra"},
        {**COUNT, "reduce": "eval"},
        {**SUM, "expression": "secret"},
        {**SUM, "field": "row.minutes"},
        {**SUM, "where": None},
        {**SUM, "where": [OPEN, OPEN]},
        {**SUM, "where": [{"field": "f" + str(i), "equals": 0} for i in range(5)]},
        {**SUM, "where": [{**OPEN, "pattern": "secret"}]},
        *(
            {**SUM, "where": [{**OPEN, "equals": bad}]}
            for bad in ([], {}, 1.0, 10**9 + 1, "s" * 129)
        ),
    ):
        for check in (validate_program, input_schema, lambda p: evaluate(p, {"rows": []})):
            with pytest.raises(NexusError, match="^Invalid reduction program[.]$"):
                check(invalid)


def test_missing_values_and_unsupported_cells_fail_even_on_excluded_rows():
    row = {"state": "closed", "minutes": 1}
    bad_rows = [
        {},
        {"state": "open"},
        {"minutes": 1},
        None,
        {"note": "missing required fields"},
        {**row, "minutes": True},
        {**row, "field": {}},
        {**row, "field": []},
        {**row, "field": "x" * 129},
        {**row, "field": 1.5},
        {**row, "field": -1000000001},
        {**row, "bad.key": 0},
        {**row, "key\n": 0},
        {**row, "_key": 0},
        {**row, "a" * 33: 0},
        {**row, **{f"k{i}": 0 for i in range(31)}},
    ]
    for args in (
        None,
        {},
        {"rows": None},
        {"rows": [], "extra": "secret"},
        {"rows": [row] * 1001},
        *({"rows": [bad]} for bad in bad_rows),
    ):
        with pytest.raises(NexusError):
            validate_value(input_schema(SUM), args)
        with pytest.raises(NexusError, match="^Invalid reduction input[.]$"):
            evaluate(SUM, args)
    # JSON Schema's integer also matches 1.0. The program requires an actual integer.
    for bad in (1.0, float("nan"), float("inf")):
        with pytest.raises(NexusError):
            evaluate(SUM, {"rows": [{**row, "minutes": bad}]})


def test_integer_limits_and_combined_payload_bound():
    row = {"state": "open", "minutes": 10**9}
    assert evaluate(SUM, {"rows": [row] * 1000}) == {"value": 10**12}
    with pytest.raises(NexusError, match="^Invalid reduction input[.]$"):
        evaluate(SUM, {"rows": [{**row, "a": "x" * 128, "b": "y" * 128}] * 1000})
