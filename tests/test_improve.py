"""Exercise real SQLite state and real schema validation, without a gateway or network."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

import pytest

from nexus_packs.errors import NexusError
from nexus_packs.improve import Learner, expand
from nexus_packs.improve import recipe as recipe_module


@pytest.fixture
def catalog():
    return {
        key: {
            "name": key,
            "description": "private catalog description",
            "effect": "read",
            "fingerprint": "v1",
            "composable": True,
            "input_schema": {
                "type": "object",
                "properties": {"text": {"type": "string", "default": "private default"}},
                "required": ["text"],
                "additionalProperties": False,
            },
        }
        for key in ["demo.stats", "demo.headings", "extra.info.detail"]
    }


@pytest.fixture
def learner(tmp_path: Path):
    return Learner(tmp_path / "state" / "learn.sqlite")


def event(name, ok=True, ms=10):
    return {"name": name, "ok": ok, "elapsed_ms": ms, "request_bytes": 30, "response_bytes": 117}


def observe(learner, catalog, steps=("demo.stats", "demo.headings"), times=3, **kwargs):
    for _ in range(times):
        learner.observe(
            "team", "editor", "trace-one", [event(name) for name in steps], catalog, **kwargs
        )


def test_manual_lifecycle_parameterised_recipe_and_benchmark(learner, catalog):
    observe(learner, catalog)
    assert not learner.recipes("team", catalog)
    learner = Learner(learner.path)
    [review] = learner.report("team")["recipes"]
    assert review["state"] == "candidate"
    assert review["seen"] == review["batches"] == 3
    assert review["baseline_ms"] == 20
    bench = review["benchmark"]
    assert bench["ordinary"]["round_trips"] == 2
    assert bench["batch"]["round_trips"] == bench["recipe"]["round_trips"] == 1
    assert bench["saved_vs_ordinary"] == bench["ordinary"]["bytes"] - bench["recipe"]["bytes"]
    assert bench["saved_vs_batch"] == bench["batch"]["bytes"] - bench["recipe"]["bytes"]
    assert set(bench["checks"]) == {
        "ordered_results",
        "partial_failure",
        "input_denied",
        "grant_denied",
    }
    name = review["name"]
    with pytest.raises(NexusError):
        learner.promote("other", name, catalog)
    learner.promote("team", name, catalog)
    [plan] = learner.recipes("team", catalog)
    assert plan["effect"] == "read"
    assert plan["name"] == name
    assert not learner.recipes("other", catalog)
    args = {"step_1": {"text": "one"}, "step_2": {"text": "two"}}
    assert expand(plan, args) == [
        {"name": "demo.stats", "arguments": {"text": "one"}},
        {"name": "demo.headings", "arguments": {"text": "two"}},
    ]
    for invalid in ({"step_1": {}}, {**args, "steps": []}, {**args, "step_2": {"text": 1}}):
        with pytest.raises(NexusError):
            learner.expand(plan, invalid)
    learner.retire("team", name)
    observe(learner, catalog, auto=True)
    assert not learner.recipes("team", catalog)
    assert learner.report("team")["recipes"][0]["reason"] == "manual"
    with pytest.raises(NexusError):
        learner.promote("team", name, catalog)


def test_multiple_clients_same_profile_only_and_no_payloads(learner, catalog):
    for i in range(3):
        for name in ["demo.stats", "demo.headings"]:
            sample = dict(event(name), arguments={"text": "private arg"}, output="private reply")
            learner.observe(
                "team", f"private client {i}", f"private trace {i}", [sample], catalog, auto=True
            )
    [plan] = learner.recipes("team", catalog)
    assert plan["steps"] == ["demo.stats", "demo.headings"]
    assert learner.report("team")["recipes"][0]["batches"] == 0
    assert "private" not in json.dumps(learner.report("team"))
    assert b"private" not in learner.path.read_bytes()
    if os.name != "nt":
        assert learner.path.stat().st_mode & 0o077 == 0


def test_stitched_sequences_are_bounded(learner, catalog, monkeypatch):
    from nexus_packs import improve

    clock = [1000.0]
    monkeypatch.setattr(improve.time, "time", lambda: clock[0])
    for i in range(3):
        for change in (
            "profile",
            "trace",
            "client",
            "timeout",
            "denied",
            "failed",
            "write",
            "missing",
        ):
            session = {"profile": "team", "client": "editor", "trace": f"{change}-{i}"}
            learner.observe(**session, events=[event("demo.stats")], catalog=catalog, auto=True)
            if change in session:
                session[change] = "different"
            elif change == "timeout":
                clock[0] += 121
            elif change == "missing":
                learner.observe(**session, events=[], catalog=catalog)
            else:
                barrier = event("demo.stats", ok=False) if change == "failed" else event("sink.put")
                extended = dict(catalog)
                if change == "write":
                    extended["sink.put"] = dict(
                        catalog["demo.stats"], name="sink.put", effect="write"
                    )
                learner.observe(**session, events=[barrier], catalog=extended, auto=True)
            learner.observe(**session, events=[event("demo.headings")], catalog=catalog, auto=True)
    assert not learner.report("team")["recipes"]
    assert not learner.report("different")["recipes"]


@pytest.mark.parametrize("change", ["remove", "effect", "composable", "schema", "fingerprint"])
def test_changed_grants_retire_and_replacements_need_fresh_evidence(learner, catalog, change):
    observe(learner, catalog, auto=True)
    [original] = learner.recipes("team", catalog)
    updated = deepcopy(catalog)
    item = updated["demo.stats"]
    if change == "remove":
        del updated["demo.stats"]
    elif change == "schema":
        item["input_schema"]["properties"]["text"]["maxLength"] = 10
    else:
        item[change] = {"composable": False, "effect": "write", "fingerprint": "v2"}[change]
    assert not learner.recipes("team", updated)
    assert not learner.recipes("team", catalog)
    assert learner.report("team")["recipes"][0]["reason"] == "grant_or_schema_changed"
    observe(learner, updated, times=2, auto=True)
    assert not learner.recipes("team", updated)
    observe(learner, updated, times=1, auto=True)
    if change in ("schema", "fingerprint"):
        [replacement] = learner.recipes("team", updated)
        assert replacement["name"] != original["name"]
    else:
        assert not learner.recipes("team", updated)


def test_revoked_candidate_cannot_be_approved(learner, catalog):
    observe(learner, catalog)
    [candidate] = learner.report("team")["recipes"]
    with pytest.raises(NexusError):
        learner.promote("team", candidate["name"], {})
    with pytest.raises(NexusError):
        learner.promote("team", candidate["name"], catalog)


@pytest.mark.parametrize("reason", ["failure", "slower"])
def test_automatic_retirement(learner, catalog, reason):
    observe(learner, catalog, auto=True)
    [plan] = learner.recipes("team", catalog)
    name = plan["name"]
    for elapsed in [200, 200, 25, 200, 200]:
        learner.feedback("team", name, True, elapsed)
    assert learner.recipes("team", catalog)
    learner.feedback("team", name, reason != "failure", 200)
    assert not learner.recipes("team", catalog)
    observe(learner, catalog, auto=True)
    [retired] = learner.report("team")["recipes"]
    assert retired["state"] == "retired" and retired["reason"] == reason
    assert retired["uses"] == 6
    assert retired["failures"] == int(reason == "failure")


def test_external_events_and_visible_excluded_metrics(learner, catalog):
    visible = {**catalog, "demo.slow": {"effect": "utility"}}
    for _ in range(3):
        learner.external(
            "team", {"kind": "task", "label": "missing", "ok": True, "elapsed_ms": 2}, catalog
        )
        learner.external(
            "team", {"kind": "script", "label": "stats", "ok": True, "elapsed_ms": 2}, catalog
        )
        learner.external(
            "team",
            {
                "kind": "command",
                "label": "extract",
                "ok": True,
                "elapsed_ms": 3,
                "tool": "demo.stats",
            },
            catalog,
        )
        learner.observe(
            "team",
            "c",
            "t",
            [event("demo.slow", False, 1000), event("demo.stats")],
            catalog,
            all_tools=visible,
            auto=True,
        )
    report = learner.report("team")
    assert not report["recipes"]
    assert {gap["reason"] for gap in report["gaps"]} == {
        "expensive",
        "recurring_failure",
        "repeated_external",
    }
    assert {item["label"] for item in report["suggestions"]} == {"stats", "extract"}
    assert all(item["tool"] == "demo.stats" for item in report["suggestions"])
    assert not learner.report("other")["operations"]
    valid = {"kind": "command", "label": "extract", "ok": True, "elapsed_ms": 2}
    for bad in [
        {"label": "unsafe label"},
        {"command": "private"},
        {"source": "private"},
        {"output": "private"},
        {"tool": "hidden.tool"},
        {"kind": "arbitrary"},
        {"ok": 1},
        {"elapsed_ms": float("nan")},
        {"response_bytes": -1},
        {"request_bytes": False},
    ]:
        with pytest.raises(NexusError):
            learner.external("team", {**valid, **bad}, catalog)
    assert b"private" not in learner.path.read_bytes()


def test_explicit_batch_repeated_names_large_responses_and_failure_boundaries(learner, catalog):
    for _ in range(3):
        learner.observe(
            "team",
            "c",
            "t",
            [event("demo.stats"), event("demo.headings", False)],
            catalog,
            auto=True,
        )
        learner.observe(
            "team", "c", "t", [dict(event("demo.stats"), response_bytes=65536)], catalog, auto=True
        )
    assert not learner.recipes("team", catalog)
    assert {gap["reason"] for gap in learner.report("team")["gaps"]} == {
        "expensive",
        "recurring_failure",
    }
    observe(learner, catalog, ("demo.stats",) * 9, auto=True)
    assert not learner.recipes("team", catalog)
    observe(learner, catalog, ("demo.stats",) * 8, auto=True)
    [plan] = learner.recipes("team", catalog)
    assert len(plan["steps"]) == 8


def test_bad_fixture_or_wrong_order_fails_closed(learner, catalog, monkeypatch):
    original = recipe_module.expand
    monkeypatch.setattr(recipe_module, "expand", lambda *args: original(*args)[::-1])
    observe(learner, catalog, auto=True)
    assert not learner.recipes("team", catalog)
    [blocked] = learner.report("team")["recipes"]
    assert blocked["state"] == "blocked"
    assert blocked["reason"] == "fixture_failed"
    with pytest.raises(NexusError):
        learner.promote("team", blocked["name"], catalog)


def test_concurrent_recording_uses_one_state_transition(learner, catalog):
    with ThreadPoolExecutor(4) as pool:
        tasks = [pool.submit(observe, learner, catalog, times=2, auto=True) for _ in range(8)]
        for task in tasks:
            task.result()
    [active] = learner.report("team")["recipes"]
    assert active["seen"] == 16 and active["state"] == "active"
    assert all(item["calls"] == 16 for item in learner.report("team")["operations"])


@pytest.mark.parametrize("length", [3, 8])
def test_long_sequences_prefer_the_whole_job(learner, catalog, length):
    tools = {
        f"demo.step{i}": dict(catalog["demo.stats"], name=f"demo.step{i}") for i in range(length)
    }
    for _ in range(5):
        for name in tools:
            learner.observe("team", "c", "t", [event(name)], tools, auto=True)
    [plan] = learner.recipes("team", tools)
    assert plan["steps"] == list(tools)
    observe(learner, tools, tuple(tools)[:2], auto=True)
    assert len(learner.recipes("team", tools)) == 2


def test_repeated_suffix_with_unrelated_prefixes(learner, catalog):
    for index in range(3):
        key = f"demo.other{index}"
        catalog[key] = dict(catalog["demo.stats"], name=key)
        for name in (key, "demo.stats", "demo.headings"):
            learner.observe("team", "editor", f"trace{index}", [event(name)], catalog, auto=True)
    [plan] = learner.recipes("team", catalog)
    assert plan["steps"] == ["demo.stats", "demo.headings"]


def test_unsupported_synthetic_schema_is_blocked(learner, catalog):
    schema = {"type": "string"}
    for _ in range(15):
        schema = {"type": "array", "minItems": 4, "items": schema}
    catalog["demo.stats"]["input_schema"]["properties"]["text"] = schema
    observe(learner, catalog, auto=True)
    assert not learner.recipes("team", catalog)
    assert learner.report("team")["recipes"][0]["state"] == "blocked"


def test_misrouted_arguments_fail_even_for_two_calls_to_the_same_tool(
    learner, catalog, monkeypatch
):
    real = recipe_module.expand

    def swap(plan, args):
        return real(plan, args)[::-1]

    monkeypatch.setattr(recipe_module, "expand", swap)
    observe(learner, catalog, steps=("demo.stats", "demo.stats"), auto=True)
    assert not learner.recipes("team", catalog)
    assert learner.report("team")["recipes"][0]["reason"] == "fixture_failed"


def test_failure_differential_blocks_incorrect_completion(learner, catalog, monkeypatch):
    real = recipe_module._simulate

    def claim_success(*args, **kwargs):
        return {**real(*args, **kwargs), "complete": True}

    monkeypatch.setattr(recipe_module, "_simulate", claim_success)
    observe(learner, catalog, auto=True)
    assert not learner.recipes("team", catalog)
    assert learner.report("team")["recipes"][0]["reason"] == "fixture_failed"


def test_explicit_composability_required_even_for_reads(learner, catalog):
    del catalog["demo.stats"]["composable"]
    observe(learner, catalog, auto=True)
    assert not learner.report("team")["recipes"]


def test_external_hints_do_not_recommend_revoked_tools_or_retired_plans(learner, catalog):
    observe(learner, catalog, auto=True)
    [plan] = learner.recipes("team", catalog)
    visible = {**catalog, "demo.put": {"effect": "write"}}
    for label in ("stats", "put", "job"):
        sample = {"kind": "script", "label": label, "ok": True, "elapsed_ms": 10}
        if label == "job":
            sample["tool"] = plan["name"]
        for _ in range(3):
            learner.external("team", sample, catalog, all_tools=visible)
    before = learner.report("team", all_tools=visible)
    assert {s["tool"] for s in before["suggestions"]} == {"demo.stats", plan["name"]}
    disabled = learner.report("team", all_tools=visible, enabled=False)
    assert not disabled["enabled"]
    assert {s["tool"] for s in disabled["suggestions"]} == {"demo.stats"}
    learner.retire("team", plan["name"])
    after = learner.report("team", all_tools={})
    assert not after["suggestions"]
    assert {gap["label"] for gap in after["gaps"]} == {"stats", "put", "job"}


@pytest.mark.skipif(
    os.name == "nt", reason="Creating a symlink may require extra Windows privileges"
)
def test_refuse_redirected_database(tmp_path):
    real = tmp_path / "data"
    real.write_bytes(b"unrelated")
    link = tmp_path / "outcomes.sqlite3"
    link.symlink_to(real)
    with pytest.raises(NexusError):
        Learner(link)
    assert real.read_bytes() == b"unrelated"
