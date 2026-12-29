"""Public administrative flows, using disposable installations only."""

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nexus_packs.admin import apply_lock, doctor, export_bundle, update
from nexus_packs.cli import main
from nexus_packs.errors import NexusError
from nexus_packs.gateway import Gateway
from nexus_packs.packs import changes, discover, read_file, validate_manifest
from nexus_packs.registry import Registry
from nexus_packs.validation import decode, digest, validate_schema, validate_value

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "openapi"


@pytest.fixture
def registry(tmp_path):
    store = Registry(tmp_path / "first")
    store.initialize()
    return store


def test_initialization_is_private_and_never_resets(registry):
    before = registry.path.read_bytes()
    with pytest.raises(NexusError, match="Already initialized"):
        registry.initialize(empty=True)
    assert registry.path.read_bytes() == before
    if os.name != "nt":
        assert registry.path.stat().st_mode & 0o077 == 0
    assert doctor(registry, "local")["ok"]
    assert registry.profiles() == [{"name": "local", "improve": "off", "threshold": 3}]
    assert not (registry.home / "outcomes.sqlite3").exists()


def test_profile_isolation_and_no_implicit_grants(registry):
    registry.create_profile("reader")
    registry.create_profile("other")
    registry.grant("reader", ["demo.stats"])
    assert set(registry.view("reader").operations) == {"demo.stats"}
    assert not registry.view("other").operations
    with pytest.raises(NexusError):
        registry.grant("other", ["demo.stats", "missing.read"])
    assert not registry.view("other").operations
    with pytest.raises(NexusError):
        registry.create_profile("Bad Name")
    with pytest.raises(NexusError):
        Gateway(registry, None)
    a = registry.view("reader").operations["demo.stats"]
    registry.revoke("reader", ["demo.stats"])
    registry.grant("reader", ["demo.stats"])
    b = registry.view("reader").operations["demo.stats"]
    assert a.fingerprint != b.fingerprint


async def test_update_preview_apply_stale_review_and_rollback(registry):
    first = await discover(str(EXAMPLES / "workflows.json"), trust=True)
    second = str(EXAMPLES / "workflows-v2.json")
    old_rev = registry.install(first)["revision"]
    stable, changed = "workflows.getWorkflow", "workflows.listWorkflows"
    for tool in [stable, changed]:
        registry.review(tool, "read")
    registry.customize(changed, "Local wording")
    registry.grant("local", [stable, changed], True)
    registry.create_profile("reader")
    registry.grant("reader", [changed])
    original = registry.view(None).operations[changed].fingerprint
    preview = (await update(registry, ["workflows"], replacement=second, trust=True))["packages"][0]
    assert preview["changed"] == ["listWorkflows"]
    assert preview["added"] == ["activateWorkflow"]
    assert preview["removed"] == ["deleteWorkflow"]
    fields = {f["field"]: f for f in preview["details"]["fields"]}
    assert fields["/input_schema/properties/limit/maximum"]["after"] == 50
    assert fields["/input_schema/properties/active"]["action"] == "added"
    assert changed in registry.view("reader").operations
    with pytest.raises(NexusError, match="after review"):
        await update(
            registry, ["workflows"], replacement=second, trust=True, apply=True, expected="mismatch"
        )
    assert registry.current("workflows")[0] == old_rev
    await update(
        registry,
        ["workflows"],
        replacement=second,
        trust=True,
        expected=preview["candidate"],
        apply=True,
    )
    assert stable in registry.view("local").operations
    assert changed not in registry.view("local").operations
    assert changed not in registry.view("reader").operations
    assert registry.view(None).operations[changed].description == "Local wording"
    with pytest.raises(NexusError, match="changed"):
        registry.review(changed, "read", original)
    with pytest.raises(NexusError):
        registry.grant("reader", [changed])
    assert registry.view(None).operations["workflows.activateWorkflow"].effect == "unknown"
    registry.review(changed, "read")
    registry.grant("reader", [changed])
    registry.rollback("workflows", old_rev)
    assert changed not in registry.view("reader").operations
    assert stable in registry.view("local").operations
    assert registry.release("workflows", old_rev) == first
    with pytest.raises(NexusError):
        registry.rollback("demo", old_rev)
    assert len(registry.history("workflows")) == 2
    assert registry.history("workflows")[1]["active"]
    registry.remove("workflows")
    assert stable not in registry.view("local").operations
    registry.rollback("workflows", old_rev)
    assert stable not in registry.view("local").operations


async def test_broken_source_and_concurrent_refresh_are_atomic(registry, tmp_path, monkeypatch):
    directory = tmp_path / "source"
    shutil.copytree(EXAMPLES, directory)
    doc = await discover(str(directory / "workflows.json"), trust=True)
    rev = registry.install(doc)["revision"]
    registry.review("workflows.getWorkflow", "read")
    registry.grant("local", ["workflows.getWorkflow"])
    (directory / "v1.json").write_text("{", encoding="utf-8")
    with pytest.raises(NexusError):
        await update(registry, ["demo", "workflows"], trust=True, apply=True)
    assert registry.current("workflows")[0] == rev
    assert "workflows.getWorkflow" in registry.view("local").operations
    shutil.copyfile(directory / "v2.json", directory / "v1.json")
    candidate = await discover(str(directory / "workflows.json"), trust=True)
    registry.install(candidate, rev)
    with pytest.raises(NexusError, match="during discovery"):
        registry.install(doc, rev)
    assert registry.current("workflows")[1] == candidate
    assert len(registry.history("workflows")) == 2
    assert not changes(candidate, registry.current("workflows")[1])["different"]


async def test_migration_keeps_specs_but_excludes_outcomes_and_credentials(
    registry, tmp_path, monkeypatch
):
    source = tmp_path / "api"
    shutil.copytree(EXAMPLES, source)
    secret = secrets.token_urlsafe(32)
    monkeypatch.setenv("DEMO_WORKFLOW_KEY", secret)
    registry.install(await discover(str(source / "workflows.json"), trust=True))
    registry.review("workflows.listWorkflows", "read")
    registry.grant("local", ["workflows.listWorkflows"], True)
    registry.configure("local", "suggest", 5)
    registry.customize("workflows.listWorkflows", "Reviewed wording")
    registry.create_profile("empty")
    root = tmp_path / "transfer"
    export_bundle(registry, root)
    with pytest.raises(NexusError):
        export_bundle(registry, root)
    source.rename(tmp_path / "original-moved")
    moved = root.rename(tmp_path / "on-second-machine")
    lock = moved / "nexus-lock.json"
    data = lock.read_text(encoding="utf-8")
    assert secret not in data and str(tmp_path) not in data
    assert len(list(moved.rglob("*"))) == 3
    first = Registry(tmp_path / "second")
    first.initialize(True)
    with pytest.raises(NexusError):
        await apply_lock(first, lock, accept_grants=True)
    await apply_lock(first, lock, trust=True)
    assert not first.view("local").operations
    assert first.view("local").mode == "off"
    with pytest.raises(NexusError):
        await apply_lock(first, lock, trust=True, accept_grants=True)
    second = Registry(tmp_path / "third")
    second.initialize(True)
    await apply_lock(second, lock, trust=True, accept_grants=True)
    assert set(second.view("local").operations) == set(registry.view("local").operations)
    assert second.view("local").threshold == 5
    assert not second.view("empty").operations
    assert (
        second.view("local").operations["workflows.listWorkflows"].description == "Reviewed wording"
    )
    assert not (second.home / "outcomes.sqlite3").exists()
    shutil.copyfile(EXAMPLES / "v2.json", moved / "specs/workflows.json")
    third = Registry(tmp_path / "fourth")
    third.initialize(True)
    with pytest.raises(NexusError, match="differ"):
        await apply_lock(third, lock, trust=True, accept_grants=True)
    assert third.packages() == []


async def test_untrusted_sources_and_invalid_manifests(tmp_path):
    raw = read_file(EXAMPLES / "workflows.json")
    raw["source"]["spec"] = str(EXAMPLES / "v1.json")
    with pytest.raises(NexusError):
        await discover(raw, trust=False)
    for name in ("demo", "recipes", "not.a.namespace", "../dir"):
        with pytest.raises(NexusError):
            await discover({**raw, "name": name}, trust=True)
    valid = await discover(raw, trust=True)
    for change in (
        {"tools": []},
        {"tools": valid["tools"] * 2},
        {"version": "bad version"},
        {"format": True},
        {"unknown": 1},
    ):
        with pytest.raises(NexusError):
            validate_manifest({**valid, **change})
    with pytest.raises(NexusError):
        validate_manifest({**valid, "tools": [{**valid["tools"][0], "effect": "read"}]})


def test_json_constraints_and_no_external_references():
    for text in ('{"same":1,"same":2}', '{"x":NaN}', "[Infinity]", "{"):
        with pytest.raises(NexusError):
            decode(text)
    for schema in (
        {"$ref": "https://example.invalid/file"},
        {"$ref": "#/$defs/absent"},
        {"properties": {"x": {"$dynamicRef": "file:///not-loaded"}}},
        {"type": "invalid"},
    ):
        with pytest.raises(NexusError):
            validate_schema(schema)
    validate_value({"$defs": {"n": {"type": "number"}}, "$ref": "#/$defs/n"}, 1)
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})


def test_cli_usage_and_machine_readable_review(tmp_path, capsys):
    base = ["--home", str(tmp_path / "cli")]

    def invoke(*args, expected=0):
        assert main([*base, *args]) == expected
        output = capsys.readouterr()
        return json.loads(output.out if expected == 0 else output.err)

    assert invoke("init")["initialized"]
    assert invoke("doctor")["ok"]
    assert "error" in invoke("init", expected=1)
    assert invoke("call", "demo.stats", "--args", '{"text":"two words"}')["result"]["words"] == 2
    assert invoke("profile", "create", "restricted")
    assert invoke("list", "--profile", "restricted") == []
    assert invoke("grant", "restricted", "demo.stats")["granted"] == ["demo.stats"]
    assert invoke("search", "stats", "--profile", "restricted")["total"] == 1
    first = invoke("install", str(EXAMPLES / "workflows.json"), "--trust")
    invoke("customize", "workflows.listWorkflows", "--description", "Custom text")
    current = invoke("inspect", "workflows.listWorkflows")
    assert current["provider_description"] != current["description"]
    invoke("review", current["name"], "--effect", "read", "--expect", current["fingerprint"])
    invoke("grant", "restricted", current["name"])
    update_args = [
        "update",
        "workflows",
        "--manifest",
        str(EXAMPLES / "workflows-v2.json"),
        "--trust",
    ]
    plan = invoke(*update_args)["packages"][0]
    invoke(*update_args, "--apply", "--expect", plan["candidate"])
    revision = str(first["revision"])
    assert invoke("diff", "workflows", "--revision", revision)["changed"] == plan["changed"]
    assert invoke("inspect", "workflows.listWorkflows", "--revision", revision)["historical"]
    assert invoke("list", "--profile", "restricted")[0]["name"] == "demo.stats"
    invoke("rollback", "workflows", "--revision", revision)
    assert invoke("history", "workflows")[1]["active"]
    invoke("remove", "workflows")
    assert len(invoke("packages")) == 1


def test_unicode_redirected_output(tmp_path):
    cmd = [sys.executable, "-m", "nexus_packs", "--home", str(tmp_path / "cli")]
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    subprocess.run([*cmd, "init"], env=env, check=True, capture_output=True)
    out = subprocess.run(
        [*cmd, "call", "demo.upper", "--args", "-"],
        capture_output=True,
        input=json.dumps({"text": "é東ß"}).encode(),
        env=env,
        check=True,
    )
    assert json.loads(out.stdout.decode("utf-8"))["result"] == {"text": "É東SS"}


def test_no_access_through_compose_after_grant_change(registry):
    gateway = Gateway(registry, "local")
    registry.review("demo.stats", "write")
    assert "demo.stats" not in registry.view("local").operations
    with pytest.raises(NexusError):
        registry.grant("local", ["demo.stats"], True)
    registry.grant("local", ["demo.stats"])
    with pytest.raises(NexusError):
        asyncio.run(gateway.batch([{"name": "demo.stats", "arguments": {"text": "example"}}]))


async def test_install_many_rolls_back_entire_set_on_error(tmp_path):
    from nexus_packs.admin import install

    store = Registry(tmp_path / "destination")
    store.initialize(empty=True)
    workflow = str(EXAMPLES / "workflows.json")
    with pytest.raises(NexusError):
        await install(store, ["demo", workflow], trust=False)
    with pytest.raises(NexusError):
        await install(store, ["github", str(tmp_path / "absent.json")], trust=True)
    with pytest.raises(NexusError):
        await install(store, ["github", workflow, "github"], trust=True)
    assert not store.packages() and not store.history("github")
    added = await install(store, ["demo", "github", workflow], trust=True)
    assert [p["name"] for p in added["packages"]] == ["demo", "github", "workflows"]
    assert not store.view("local").operations
    with pytest.raises(NexusError):
        await install(store, [str(EXAMPLES / "items.json"), "demo"], trust=True)
    assert not store.history("items")
