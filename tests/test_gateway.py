"""Permissions, bounded dispatch, freshness, partial outcomes and learning barriers."""

import asyncio
import json

import pytest

from nexus_packs import demo
from nexus_packs.admin import doctor
from nexus_packs.errors import NexusError
from nexus_packs.gateway import Gateway
from nexus_packs.registry import Registry
from nexus_packs.validation import REQUEST_LIMIT, RESPONSE_LIMIT


@pytest.fixture
def gateway(tmp_path):
    storage = Registry(tmp_path / "home")
    storage.initialize()
    gateway = Gateway(storage, "local")
    yield gateway
    gateway.close()


def request(name, text="two words"):
    return {"name": "demo." + name, "arguments": {"text": text}}


def test_discovery_pagination_filter_and_revoke(gateway):
    assert gateway.search("demo.stats")["tools"][0]["name"] == "demo.stats"
    assert gateway.search("nothing-matches")["total"] == 0
    assert gateway.search("words", effect="read", pack="demo")["total"] == 1
    assert gateway.search("words", effect="write")["total"] == 0
    assert gateway.search("", limit=2)["next_offset"] == 2
    tail = gateway.search("", limit=2, offset=2)
    assert tail["total"] == 3 and len(tail["tools"]) == 1 and tail["next_offset"] is None
    assert gateway.search('!"*$')["tools"] == []
    assert gateway.search("words", pack="none")["tools"] == []
    assert gateway.search("words", offset=300)["tools"] == []
    with pytest.raises(NexusError):
        gateway.search("words", limit=True)
    with pytest.raises(NexusError):
        gateway.search("words", offset=-1)
    with pytest.raises(NexusError):
        gateway.search("words", effect="unknown")
    other = Registry(gateway.store.home)
    other.revoke("local", ["demo.stats"])
    assert gateway.search("words")["total"] == 0
    with pytest.raises(NexusError):
        gateway.detail("demo.stats")


async def test_preflight_denial_never_starts_a_sibling(gateway, monkeypatch):
    calls = []

    async def spy(name, arguments):
        calls.append(name)
        return {}

    monkeypatch.setattr(demo, "invoke", spy)
    for bad in [
        [],
        [request("stats")] * 9,
        [request("stats"), request("missing")],
        [request("stats"), {"name": "demo.stats", "arguments": {"wrong": 3}}],
        [request("stats"), {**request("upper"), "profile": "another"}],
    ]:
        with pytest.raises(NexusError):
            await gateway.batch(bad)
    with pytest.raises(NexusError):
        await gateway.invoke("demo.stats", {"text": "a" * REQUEST_LIMIT})
    assert calls == []


async def test_outage_preserves_other_results_and_never_echoes_private_errors(gateway, monkeypatch):
    original = demo.invoke
    calls = []

    async def respond(name, args):
        calls.append(name)
        if name == "upper":
            raise RuntimeError("synthetic private diagnostic")
        return await original(name, args)

    monkeypatch.setattr(demo, "invoke", respond)
    result = await gateway.batch([request("stats"), request("upper"), request("headings")])
    assert result["complete"] is False
    assert [r["ok"] for r in result["results"]] == [True, False, True]
    assert result["results"][0]["result"]["words"] == 2
    assert "private diagnostic" not in json.dumps(result)
    assert sorted(calls) == ["headings", "stats", "upper"]
    with pytest.raises(NexusError, match="Verify the outcome"):
        await gateway.invoke("demo.upper", {"text": "x"})
    assert calls.count("upper") == 2


async def test_batch_honours_order_output_budget_and_concurrency(gateway, monkeypatch):
    active = peak = 0

    async def large(name, args):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.003)
        active -= 1
        return args["text"] * (RESPONSE_LIMIT // 4)

    monkeypatch.setattr(demo, "invoke", large)
    result = await gateway.batch([request("stats", str(i)) for i in range(8)])
    assert peak == 4
    assert result["complete"] is False
    assert len(json.dumps(result).encode()) <= RESPONSE_LIMIT
    assert [item["result"][0] for item in result["results"] if item["ok"]] == ["0", "1", "2"]


async def test_recheck_after_queueing_and_stale_fingerprint(gateway, monkeypatch):
    ready = asyncio.Event()
    resume = asyncio.Event()
    started = []

    async def pause(name, args):
        started.append(name)
        if len(started) == 4:
            ready.set()
        await resume.wait()
        return {}

    monkeypatch.setattr(demo, "invoke", pause)
    pin = gateway.detail("demo.stats")["fingerprint"]
    task = asyncio.create_task(gateway.batch([request("stats")] * 8))
    await asyncio.wait_for(ready.wait(), 2)
    other = Registry(gateway.store.home)
    other.revoke("local", ["demo.stats"])
    other.grant("local", ["demo.stats"], True)
    resume.set()
    result = await task
    assert len(started) == 4
    assert [row["ok"] for row in result["results"]] == [True] * 4 + [False] * 4
    with pytest.raises(NexusError):
        await gateway.invoke("demo.stats", {"text": "x"}, expected=pin)


async def test_broken_optional_outcomes_does_not_break_ordinary_reads(gateway):
    gateway.store.configure("local", "auto", 3)
    (gateway.store.home / "outcomes.sqlite3").write_bytes(b"not a database")
    assert gateway.search()["total"] == 3
    assert (await gateway.invoke("demo.stats", {"text": "x"}))["words"] == 1
    assert not doctor(gateway.store, "local")["ok"]


async def test_denied_operation_interrupts_sequence_without_teaching_a_recipe(gateway):
    gateway.store.configure("local", "auto", 2)
    for trace in ["first", "second"]:
        await gateway.invoke("demo.stats", {"text": "x"}, trace=trace)
        with pytest.raises(NexusError):
            await gateway.invoke("demo.private", {}, trace=trace)
        await gateway.invoke("demo.upper", {"text": "y"}, trace=trace)
    report = gateway.learner.report("local")
    assert not report["recipes"]
    assert "demo.private" not in json.dumps(report)
