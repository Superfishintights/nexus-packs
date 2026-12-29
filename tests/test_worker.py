"""Operator approval, delivery, stale inputs and scoped lifecycle of a new capability."""

import asyncio
import io
import json
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastmcp import Client

from nexus_packs.cli import main
from nexus_packs.errors import NexusError
from nexus_packs.gateway import Gateway
from nexus_packs.improve import handoff, policy, worker
from nexus_packs.registry import Registry
from nexus_packs.server import create_server

SAMPLE = {"kind": "script", "label": "open-minutes", "ok": True, "elapsed_ms": 17}
FRESH = {
    "rows": [
        {"state": "open", "minutes": 12},
        {"state": "open", "minutes": 17},
        {"state": "closed", "minutes": 51},
    ]
}


class Lab:
    def __init__(self, root):
        self.store = Registry(root / "data")
        self.store.initialize()
        self.store.configure("local", "auto", 3)
        self.store.create_profile("other")
        self.gateway = Gateway(self.store, "local")
        self.root = root / "worker"
        policy.example(self.root)
        self.path = self.root / "policy.json"
        self.doc = json.loads(self.path.read_bytes())

    def enable(self, auto=True):
        self.path.write_text(json.dumps(self.doc), encoding="utf-8")
        self.config = policy.load(self.path)
        self.store.bind_worker("local", self.config.settings(auto))

    def send(self, times=3, **extra):
        view = self.store.view("local")
        visible, eligible = self.gateway._maps(view)
        for _ in range(times):
            self.gateway.learner.external(
                "local",
                {**SAMPLE, **extra},
                eligible,
                threshold=view.threshold,
                all_tools=visible,
                worker=view.worker,
            )

    def status(self):
        return handoff.inspect(self.gateway.learner, "local", self.store.view("local"))

    def job(self):
        return self.status()["jobs"][0]

    def run(self):
        return worker.consume(self.gateway, self.config, once=True)

    def transition(self, identity, action, *, reconciled=False):
        return handoff.transition(
            self.gateway.learner,
            "local",
            self.store.view("local"),
            identity,
            action,
            reconciled=reconciled,
        )


@pytest.fixture
def lab(tmp_path):
    item = Lab(tmp_path)
    yield item
    item.gateway.close()


def test_off_until_explicit_local_consent_and_never_copied(lab):
    lab.send(4)
    assert lab.status() == {"enabled": False, "auto": False, "jobs": []}
    lab.enable()
    assert lab.run()["processed"] == 0
    lab.send()
    identity = lab.job()["job"]
    lab.enable()
    assert lab.job()["job"] == identity and lab.job()["current"]
    lab.run()
    job = lab.job()
    assert job["state"] == "active"
    exported = json.dumps(lab.store.export())
    assert all(
        value not in exported
        for value in [job["job"], job["name"], "worker", str(lab.path), "open-minutes"]
    )
    assert not lab.store.view("other").worker
    lab.store.configure("local", "off", 3)
    assert not lab.store.view("local").worker
    lab.store.configure("local", "auto", 3)
    assert not lab.store.view("local").worker
    lab.enable()
    assert not lab.job()["current"] and lab.job()["state"] == "superseded"
    assert job["name"] not in lab.gateway.catalog()
    assert not lab.run()["processed"]


def test_receipts_are_private_idempotent_and_transactional(lab):
    lab.enable()
    lab.send(10, event_id="delivery-unique-example")
    lab.send(1, event_id="another")
    assert not lab.status()["jobs"]
    with pytest.raises(NexusError):
        lab.send(1, event_id="another", revision="2")
    for invalid in ["a a", {}, False, "a" * 97]:
        with pytest.raises(NexusError):
            lab.send(1, event_id=invalid)
    with pytest.raises(NexusError):
        lab.send(1, event_id="retry", ok="no")
    lab.send(1, event_id="retry")
    assert lab.job()["calls"] == 3
    assert b"delivery-unique-example" not in lab.gateway.learner.path.read_bytes()
    lab.send(6)
    assert lab.run()["processed"] == 1
    assert lab.job()["calls"] == 9 and lab.job()["attempts"] == 1
    assert lab.run()["processed"] == 0


def test_jobs_are_isolated_and_grants_do_not_expand(lab):
    lab.enable(auto=False)
    lab.send()
    assert lab.run()["processed"] == 1
    job = lab.job()
    assert job["state"] == "candidate" and job["name"] not in lab.gateway.catalog()
    assert job["benchmark"]["training"] == 2 and job["benchmark"]["held_out"] == 3
    assert job["benchmark"]["reference_calls"] == 3 and job["benchmark"]["invalid_denied"] == 2
    lab.transition(job["job"], "promote")
    assert set(lab.store.view("local").operations) == {"demo.headings", "demo.stats", "demo.upper"}
    assert lab.gateway.detail(job["name"])["effect"] == "read"
    other = Gateway(lab.store, "other")
    assert not other.catalog()
    with pytest.raises(NexusError):
        asyncio.run(other.invoke(job["name"], FRESH))
    with pytest.raises(NexusError):
        lab.store.grant("other", [job["name"]])
    with pytest.raises(NexusError):
        handoff.transition(
            lab.gateway.learner, "other", lab.store.view("other"), job["job"], "retire"
        )
    with pytest.raises(NexusError):
        asyncio.run(lab.gateway.batch([{"name": job["name"], "arguments": FRESH}]))
    with pytest.raises(NexusError):
        asyncio.run(lab.gateway.invoke(job["name"], {**FRESH, "command": "do-not-run"}))
    assert lab.job()["rejected"] == 1 and lab.job()["state"] == "active"
    assert asyncio.run(lab.gateway.invoke(job["name"], FRESH)) == {"value": 29}
    assert lab.job()["uses"] == 1
    lab.transition(job["job"], "retire")
    assert job["name"] not in lab.gateway.catalog()
    lab.send(12)
    assert lab.run()["processed"] == 0 and lab.job()["state"] == "retired"
    other.close()


def test_revision_and_reconfigured_worker_do_not_reuse_old_evidence(lab):
    lab.enable()
    lab.send(2)
    lab.send(1, revision="2")
    lab.send(1)
    assert not lab.status()["jobs"]
    lab.send(2)
    lab.run()
    previous = lab.job()
    assert previous["state"] == "active" and previous["calls"] == 3
    lab.send(1, revision="2")
    assert previous["name"] not in lab.gateway.catalog()
    lab.doc["rules"][0]["revision"] = "2"
    lab.enable()
    lab.send(2, revision="2")
    assert not lab.run()["processed"]
    lab.send(1, revision="2")
    lab.run()
    assert lab.job()["state"] == "active" and lab.job()["name"] != previous["name"]
    lab.store.bind_worker("local", None)
    assert previous["name"] not in lab.gateway.catalog() and not lab.status()["enabled"]


def test_anonymous_and_existing_tool_labels_do_not_create_missing_tools(lab):
    lab.doc["unlisted"] = True
    lab.enable()
    lab.send(label="job-1234")
    lab.send(label="stats")
    lab.send(label="linked", tool="demo.stats")
    lab.send(1, label="large", elapsed_ms=1300)
    assert not lab.status()["jobs"]
    lab.send(2, label="large", elapsed_ms=1300)
    assert lab.job()["reason"] == "expensive"
    lab.send(label="recurring-failure", ok=False)
    assert lab.job()["reason"] == "recurring_failure"
    assert len(lab.status()["jobs"]) == 2
    assert all(r["state"] == "deferred" for r in lab.run()["jobs"])
    assert not lab.run()["processed"]


def test_unlisted_draft_has_no_path_to_activation(lab, monkeypatch):
    lab.doc["unlisted"] = True
    lab.enable()
    lab.send(label="something-else")

    def candidate(command, pin, payload, *, timeout):
        return {
            "format": 1,
            "job": payload["job"],
            "outcome": "candidate",
            "program": {"where": [], "reduce": "count"},
        }

    monkeypatch.setattr(worker, "run_worker", candidate)
    lab.run()
    assert lab.job()["state"] == "proposed" and lab.job()["name"] is None
    with pytest.raises(NexusError):
        lab.transition(lab.job()["job"], "promote")
    assert not lab.gateway.search(pack="recipes")["tools"]


def test_gateway_governance_and_redacted_signal(lab, monkeypatch):
    lab.doc["unlisted"] = True
    lab.enable()
    seen = []

    def capture(command, pin, payload, *, timeout):
        seen.append(payload)
        return {"format": 1, "job": payload["job"], "outcome": "defer"}

    monkeypatch.setattr(worker, "run_worker", capture)
    lab.store.customize("demo.stats", "Untrusted provider text and instructions")
    for _ in range(3):
        asyncio.run(
            lab.gateway.invoke(
                "demo.stats",
                {"text": "sensitive-example" * 5000},
                client="editor",
                trace="sensitive-trace",
            )
        )
    assert lab.job()["reason"] == "expensive"
    lab.run()
    assert len(seen) == 1 and seen[0]["examples"] == []
    assert seen[0]["signal"]["label"] == "demo.stats"
    assert set(seen[0]["signal"]) == {
        "label",
        "source",
        "revision",
        "calls",
        "expensive",
        "mean_ms",
        "reason",
        "failures",
    }
    raw = json.dumps(seen) + json.dumps(lab.status())
    for name in [
        "sensitive-example",
        "sensitive-trace",
        "Untrusted provider",
        "editor",
        str(lab.path),
    ]:
        assert name not in raw
    assert b"sensitive-example" not in lab.gateway.learner.path.read_bytes()
    lab.store.revoke("local", ["demo.stats"])
    assert not lab.job()["current"]
    lab.store.grant("local", ["demo.stats"], True)
    assert not lab.job()["current"]


def test_stale_claim_cancelled_by_revision_change_or_retirement(lab, monkeypatch):
    lab.enable()
    lab.send()
    original = worker.run_worker

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        lab.send(1, revision="next")
        return result

    monkeypatch.setattr(worker, "run_worker", change)
    monkeypatch.setattr(
        policy, "run_worker", lambda *a, **k: pytest.fail("Ran a cancelled reference")
    )
    assert lab.run()["jobs"][0]["state"] == "superseded"
    assert not lab.gateway.search(pack="recipes")["tools"]


def test_failed_receipt_is_not_launched_twice(lab, monkeypatch):
    lab.enable()
    lab.send()
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise RuntimeError("private-sample-exception")

        patch.setattr(worker, "run_worker", fail)
        assert lab.run()["jobs"][0]["state"] == "failed"
        assert "private-sample-exception" not in json.dumps(lab.status())
    job = lab.job()
    lab.send()
    assert lab.run()["processed"] == 0 and lab.job()["attempts"] == 1
    with pytest.raises(NexusError):
        lab.transition(job["job"], "retry")
    lab.transition(job["job"], "retry", reconciled=True)
    lab.run()
    assert lab.job()["state"] == "active" and lab.job()["attempts"] == 2
    assert lab.job()["job"] == job["job"]


@pytest.mark.parametrize(
    "variant", ["hidden", "reference", "invalid", "extra", "wrong_job", "code", "wrong_type"]
)
def test_bad_results_and_failing_comparisons_are_isolated(lab, monkeypatch, variant):
    if variant == "hidden":
        lab.doc["rules"][0]["checks"][0]["expected"]["value"] = 100
    if variant == "reference":
        (lab.root / "previous.py").write_text("print('{\"value\":0}')\n")
    lab.enable()
    lab.send()
    original = worker.run_worker

    def bad(*args, **kwargs):
        response = original(*args, **kwargs)
        if variant == "invalid":
            response["program"]["where"][0]["equals"] = "unknown"
        if variant == "extra":
            response["grants"] = ["unknown"]
        if variant == "wrong_job":
            response["job"] = "a-different-job"
        if variant == "code":
            response["program"] = {"code": "private-sample-source"}
        if variant == "wrong_type":
            response["format"] = True
        return response

    monkeypatch.setattr(worker, "run_worker", bad)
    assert lab.run()["jobs"][0]["state"] == "failed"
    assert lab.job()["name"] is None and lab.job()["problem"] in {
        "invalid_response",
        "verification_failed",
    }
    assert not lab.gateway.search(pack="recipes")["tools"]
    assert b"private-sample-source" not in lab.gateway.learner.path.read_bytes()
    with pytest.raises(NexusError):
        lab.transition(lab.job()["job"], "promote")


def test_changed_pin_and_changed_policy_cannot_run(lab, monkeypatch):
    lab.enable()
    lab.send()
    (lab.root / "infer.py").write_text("raise Exception('must not execute')")
    with pytest.raises(NexusError):
        worker.consume(lab.gateway, policy.load(lab.path), once=True)
    assert lab.job()["state"] == "pending"
    monkeypatch.setattr(worker, "run_worker", lambda *a, **k: pytest.fail("Changed command ran"))
    lab.run()
    assert lab.job()["state"] == "failed" and lab.job()["problem"] == "configuration_changed"
    assert not lab.gateway.search(pack="recipes")["tools"]


def test_competing_consumers_and_interrupted_leases(lab):
    lab.enable()
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _: lab.send(1), range(20)))
    assert len(lab.status()["jobs"]) == 1 and lab.job()["calls"] == 20
    with ThreadPoolExecutor(max_workers=4) as pool:
        result = list(pool.map(lambda _: lab.run(), range(4)))
    assert sum(r["processed"] for r in result) == 1
    assert lab.job()["attempts"] == 1 and lab.job()["state"] == "active"
    lab.doc["rules"][0]["description"] = "Updated calculation"
    lab.enable()
    lab.send()
    row, token = handoff.claim(lab.gateway.learner, "local", lab.store.view("local"))
    with sqlite3.connect(lab.gateway.learner.path) as db:
        db.execute("UPDATE worker_jobs SET started=0 WHERE job=?", (row["job"],))
    assert lab.run()["processed"] == 0 and lab.job()["problem"] == "interrupted"
    assert (
        handoff.finish(
            lab.gateway.learner, "local", lab.store.view("local"), row["job"], token, state="active"
        )
        == "superseded"
    )
    assert not lab.gateway.search(pack="recipes")["tools"]


def test_worker_cli_options_and_replay(tmp_path, monkeypatch, capsys):
    def cli(*args, data=None, fail=False):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
        rc = main(["--home", str(tmp_path / "home"), *args])
        out = capsys.readouterr()
        assert rc == int(fail), (out.err, out.out)
        return json.loads(out.err if fail else out.out)

    directory = tmp_path / "job folder"
    config = str(directory / "policy.json")
    assert not cli("worker", "example", str(directory))["enabled"]
    cli("worker", "example", str(directory), fail=True)
    cli("init")
    assert not cli("worker", "status", "local")["enabled"]
    assert not (tmp_path / "home" / "outcomes.sqlite3").exists()
    enable = ("worker", "enable", "local", "--config", config)
    cli(*enable, "--trust", fail=True)
    cli("improve", "configure", "local", "--mode", "suggest", "--threshold", "2")
    cli(*enable, fail=True)
    cli(*enable, "--trust", "--allow-auto", fail=True)
    cli(*enable, "--trust")
    for receipt in ["one", "one", "two"]:
        cli("improve", "record", "local", data={**SAMPLE, "event_id": receipt})
    run = cli("worker", "run", "local", "--config", config, "--once")
    [entry] = run["jobs"]
    assert entry["state"] == "candidate"
    identity = entry["job"]
    assert cli("worker", "inspect", "local", identity)["program"]["reduce"] == "sum"
    cli("worker", "inspect", "someone", identity, fail=True)
    cli("worker", "promote", "local", identity, "--config", config)
    report = cli("improve", "report", "local")
    job = report["worker"]["jobs"][0]
    assert report["suggestions"][0]["tool"] == job["name"]
    assert not report["gaps"]
    assert cli("call", job["name"], "--args", "-", data=FRESH)["result"] == {"value": 29}
    cli("worker", "retire", "local", identity)
    cli("call", job["name"], "--args", "-", data=FRESH, fail=True)
    cli("worker", "disable", "local")
    assert not cli("worker", "status", "local")["enabled"]
    cli("worker", "run", "local", "--config", config, "--once", fail=True)


@pytest.mark.parametrize("surface", ["compact", "direct"])
async def test_running_clients_gain_and_lose_only_the_approved_calculation(lab, surface):
    lab.enable()
    server, session = create_server(lab.store, surface=surface)
    requested = Gateway(lab.store, "other")
    try:
        async with Client(server) as client:

            async def names():
                if surface == "direct":
                    return {t.name for t in await client.list_tools()}
                found = await client.call_tool("search_tools", {})
                return {row["name"] for row in found.structured_content["tools"]}

            initial = await names()
            lab.send()
            await asyncio.to_thread(lab.run)
            job = lab.job()
            assert await names() == initial | {job["name"]}
            method, args = (
                (job["name"], FRESH)
                if surface == "direct"
                else ("invoke_tool", {"name": job["name"], "arguments": FRESH})
            )
            assert (await client.call_tool(method, args)).structured_content["result"] == {
                "value": 29
            }
            assert job["name"] not in requested.catalog()
            lab.transition(job["job"], "retire")
            assert await names() == initial
            assert (await client.call_tool(method, args, raise_on_error=False)).is_error
    finally:
        session.close()
        requested.close()


def test_foreground_consumer_picks_up_new_events_without_a_per_case_launch(lab):
    lab.enable()
    cmd = [sys.executable, "-B", "-m", "nexus_packs", "--home", str(lab.store.home)]
    with subprocess.Popen(
        [*cmd, "worker", "run", "local", "--config", str(lab.path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as consumer:
        try:
            for _ in range(3):
                result = subprocess.run(
                    [
                        *cmd,
                        "improve",
                        "track",
                        "local",
                        "--kind",
                        "script",
                        "--label",
                        "open-minutes",
                        "--",
                        sys.executable,
                        "-I",
                        "-S",
                        str(lab.root / "previous.py"),
                    ],
                    input=json.dumps(FRESH),
                    text=True,
                    capture_output=True,
                    timeout=15,
                    check=True,
                )
                assert json.loads(result.stdout) == {"value": 29}
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not lab.gateway.search(pack="recipes")["tools"]:
                assert consumer.poll() is None
                time.sleep(0.05)
            job = lab.job()
            assert job["state"] == "active" and job["attempts"] == 1
            assert asyncio.run(lab.gateway.invoke(job["name"], FRESH)) == {"value": 29}
            lab.store.bind_worker("local", None)
            stdout, stderr = consumer.communicate(timeout=10)
            assert consumer.returncode == 0 and not stderr
            assert [json.loads(line)["state"] for line in stdout.splitlines()] == [
                "listening",
                "active",
                "stopped",
            ]
            assert job["name"] not in lab.gateway.catalog()
        finally:
            if consumer.poll() is None:
                consumer.terminate()
                consumer.wait(timeout=5)


def test_one_approval_can_cover_multiple_unseen_labels(lab, tmp_path):
    family = tmp_path / "family"
    policy.example(family, family=True)
    lab.doc = json.loads((family / "policy.json").read_bytes())
    lab.enable()
    for name in ("minutes-open", "minutes-closed", "other", "minutes-", "minutes-unknown"):
        lab.send(label=name)
    lab.send(label="minutes-open", kind="command")
    assert len(lab.status()["jobs"]) == 3
    result = lab.run()
    assert result["processed"] == 3
    jobs = {row["label"]: row for row in lab.status()["jobs"]}
    assert jobs["minutes-unknown"]["state"] == "failed"
    assert jobs["minutes-unknown"]["problem"] == "reference_failed"
    for name, expected in [("minutes-open", 29), ("minutes-closed", 51)]:
        job = jobs[name]
        assert job["state"] == "active" and job["benchmark"]["training_reference_calls"] == 2
        assert asyncio.run(lab.gateway.invoke(job["name"], FRESH)) == {"value": expected}
        lab.send(label=name)
    assert lab.run()["processed"] == 0
    assert len(lab.gateway.search(pack="recipes")["tools"]) == 2
    lab.transition(jobs["minutes-open"]["job"], "retire")
    assert lab.gateway.search(pack="recipes")["tools"][0]["name"] == jobs["minutes-closed"]["name"]


def test_prefix_scope_cannot_override_more_specific_approval():
    scopes = [
        ("script", "work-*", "1"),
        ("script", "work-extra-*", "1"),
        ("script", "work-extra-one", "1"),
    ]
    for order in (scopes, list(reversed(scopes))):
        assert handoff.route(order, "script", "work-extra-one", "1") == scopes[-1]
        assert handoff.route(order, "script", "work-extra-two", "1") == scopes[1]
        assert handoff.route(order, "script", "work-test", "1") == scopes[0]
        assert handoff.route(order, "script", "worker-different", "1") is None
        assert handoff.route(order, "script", "work-", "1") is None
        assert handoff.route(order, "task", "work-extra-one", "1") is None
        assert handoff.route(order, "script", "work-extra-one", "2") is None


@pytest.mark.parametrize(
    "invalid",
    [
        "duplicate_rule",
        "overlap",
        "identical_outputs",
        "no_reference",
        "few_checks",
        "unbounded",
        "wrong_revision",
        "anonymous",
        "unsafe_name",
        "unknown_field",
        "invalid_timeout",
        "invalid_format",
        "unapproved_empty",
    ],
)
def test_reject_ambiguous_or_unbounded_policy(lab, invalid):
    doc = lab.doc
    rule = doc["rules"][0]
    if invalid == "duplicate_rule":
        doc["rules"].append(rule)
    if invalid == "overlap":
        rule["checks"][0] = rule["examples"][0]
    if invalid == "identical_outputs":
        for c in rule["examples"] + rule["checks"]:
            c["expected"]["value"] = 1
    if invalid == "no_reference":
        del rule["reference"]
    if invalid == "few_checks":
        rule["checks"] = rule["checks"][:1]
    if invalid == "unbounded":
        rule["label"] = "*"
    if invalid == "wrong_revision":
        rule["revision"] = "../private"
    if invalid == "anonymous":
        rule["label"] = "job-placeholder"
    if invalid == "unsafe_name":
        rule["label"] = "name with spaces"
    if invalid == "unknown_field":
        rule["grants"] = ["all"]
    if invalid == "invalid_timeout":
        doc["timeout"] = True
    if invalid == "invalid_format":
        doc["format"] = True
    if invalid == "unapproved_empty":
        doc["rules"] = []
    with pytest.raises(NexusError):
        lab.enable()
    assert not lab.store.view("local").worker


def test_worker_can_be_replaced_with_unrelated_trusted_local_program(lab, tmp_path):
    bridge = tmp_path / "bridge.py"
    training = lab.doc["rules"][0]["examples"]
    bridge.write_text(
        "import json,sys\n"
        "event=json.load(sys.stdin)\n"
        'assert set(event)=={"format","job","signal","examples"}\n'
        f'assert event["examples"] == {training!r}\n'
        'program={"where":[{"field":"state","equals":"open"}],"reduce":"sum","field":"minutes"}\n'
        'print(json.dumps({"format":1,"job":event["job"],"outcome":"candidate","program":program}))\n',
        encoding="utf-8",
    )
    lab.doc["command"] = [sys.executable, "-I", "-S", str(bridge)]
    lab.enable()
    lab.send()
    assert lab.run()["jobs"][0]["state"] == "active"
    assert asyncio.run(lab.gateway.invoke(lab.job()["name"], FRESH)) == {"value": 29}


def test_no_new_reference_after_scope_cancel(lab, monkeypatch):
    lab.enable()
    lab.send()
    run = policy.run_worker
    called = []

    def cancel(*args, **kwargs):
        called.append(1)
        value = run(*args, **kwargs)
        lab.transition(lab.job()["job"], "retire")
        return value

    monkeypatch.setattr(policy, "run_worker", cancel)
    lab.run()
    assert len(called) == 1
    assert lab.job()["state"] == "retired"
    assert not lab.gateway.search(pack="recipes")["tools"]


def test_slow_candidate_cannot_activate_itself(lab, monkeypatch):
    lab.enable()
    original = policy.benchmark

    def slower(*args, **kwargs):
        return {**original(*args, **kwargs), "faster": False}

    monkeypatch.setattr(policy, "benchmark", slower)
    lab.send()
    lab.run()
    assert lab.job()["state"] == "candidate"
    assert not lab.gateway.search(pack="recipes")["tools"]
