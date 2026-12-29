"""Check stateless process startup without using a real cloud account."""

import json

import pytest

from nexus_packs import container
from nexus_packs.errors import NexusError
from nexus_packs.registry import Registry


async def test_cloud_run_contract_is_per_instance_and_uses_explicit_trust(tmp_path, monkeypatch):
    source = Registry(tmp_path / "source")
    source.initialize()
    source.create_profile("team")
    source.grant("team", ["demo.stats"])
    lock = tmp_path / "nexus-lock.json"
    lock.write_text(json.dumps(source.export()))
    monkeypatch.setenv("PORT", "8187")
    monkeypatch.setenv("NEXUS_PACKS_LOCK", str(lock))
    monkeypatch.delenv("NEXUS_PACKS_TRUST_LOCK", raising=False)
    monkeypatch.setenv("NEXUS_PACKS_BINDINGS", "team=TEAM_TOKEN")
    monkeypatch.setenv("NEXUS_PACKS_ALLOWED_HOSTS", "example.run.app")
    instances = []

    async def serve(store, **kwargs):
        instances.append(store.home)
        assert kwargs["transport"] == "http" and kwargs["host"] == "0.0.0.0"
        assert kwargs["credentials"] == ["team=TEAM_TOKEN"] and kwargs["port"] == 8187
        assert kwargs["allowed_hosts"] == ["example.run.app"]
        assert set(store.view("team").operations) == {"demo.stats"}
        store.revoke("team", ["demo.stats"])

    monkeypatch.setattr(container, "serve", serve)
    with pytest.raises(NexusError):
        await container.start()
    monkeypatch.setenv("NEXUS_PACKS_TRUST_LOCK", "yes")
    await container.start()
    await container.start()
    assert len(instances) == 2 and len(set(instances)) == 2
    assert not any(path.exists() for path in instances)


async def test_container_persistent_registry_does_not_reset_permissions(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PACKS_LOCK", raising=False)
    monkeypatch.setenv("NEXUS_PACKS_HOME", str(tmp_path))
    seen = []

    async def serve(store, **kwargs):
        seen.append(len(store.view("local").operations))
        store.revoke("local", ["demo.stats"])

    monkeypatch.setattr(container, "serve", serve)
    await container.start()
    await container.start()
    assert seen == [3, 2]
