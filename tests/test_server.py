"""HTTP profiles and live permission changes over real loopback MCP connections."""

from __future__ import annotations

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from nexus_packs.errors import NexusError
from nexus_packs.gateway import Gateway
from nexus_packs.packs import discover
from nexus_packs.registry import Registry
from nexus_packs.server import Credentials, create_server


@contextmanager
def endpoint(tmp_path, surface):
    home = tmp_path / "remote"
    store = Registry(home)
    store.initialize()
    profiles = {"text": "demo.upper", "counts": "demo.stats"}
    tokens = {p: secrets.token_urlsafe(32) for p in profiles}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    endpoint = f"http://127.0.0.1:{port}/mcp"
    cmd = [
        sys.executable,
        "-B",
        "-m",
        "nexus_packs",
        "--home",
        str(home),
        "serve",
        "--transport",
        "http",
        "--surface",
        surface,
        "--port",
        str(port),
    ]
    env = {
        k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
    }
    env.update(HOME=str(tmp_path), PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    for name, tool in profiles.items():
        store.create_profile(name)
        store.grant(name, [tool], True)
        variable = "TEST_" + name.upper()
        cmd.extend(["--credential", name + "=" + variable])
        env[variable] = tokens[name]
    server = subprocess.Popen(
        cmd,
        env=env,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        limit = time.monotonic() + 20
        with httpx.Client(timeout=2, trust_env=False) as client:
            while time.monotonic() < limit:
                if server.poll() is not None:
                    pytest.fail("Test HTTP process exited before accepting requests")
                try:
                    if client.post(endpoint, json={}).status_code == 401:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
            else:
                pytest.fail("Gateway did not start or did not require authentication")
            assert (
                client.post(
                    endpoint, headers={"Authorization": "Bearer wrong"}, json={}
                ).status_code
                == 401
            )
            headers = {"Authorization": "Bearer " + tokens["counts"]}
            assert (
                client.post(
                    endpoint, headers={**headers, "Origin": "https://example.invalid"}, json={}
                ).status_code
                == 403
            )
            assert client.post(
                endpoint, headers={**headers, "Host": "example.invalid"}, json={}
            ).status_code in (400, 421)
        yield endpoint, tokens, store
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
        output = server.stderr.read()
        server.stderr.close()
        assert all(value.encode() not in output for value in tokens.values())
        assert b"private-marker-test" not in output


def connector(url, token, **headers):
    return Client(
        StreamableHttpTransport(url=url, headers={"Authorization": "Bearer " + token, **headers}),
        timeout=8,
    )


async def _names(client, mode):
    if mode == "compact":
        response = await client.call_tool("search_tools", {})
        return {row["name"] for row in response.structured_content["tools"]}
    return {tool.name for tool in await client.list_tools()}


async def _call(client, mode, name, **kwargs):
    arguments = {"text": "private-marker-test"}
    if mode == "compact":
        return await client.call_tool(
            "invoke_tool", {"name": name, "arguments": arguments}, **kwargs
        )
    return await client.call_tool(name, arguments, **kwargs)


@pytest.mark.parametrize("surface", ["compact", "direct"])
async def test_remote_profiles_and_revocation(tmp_path, surface):
    with endpoint(tmp_path, surface) as (url, tokens, registry):
        async with (
            connector(url, tokens["text"]) as text,
            connector(url, tokens["counts"]) as counts,
        ):
            for _ in range(3):
                assert await asyncio.gather(_names(text, surface), _names(counts, surface)) == [
                    {"demo.upper"},
                    {"demo.stats"},
                ]
                r1, r2 = await asyncio.gather(
                    _call(text, surface, "demo.upper"), _call(counts, surface, "demo.stats")
                )
                assert r1.structured_content["result"]["text"] == "PRIVATE-MARKER-TEST"
                assert r2.structured_content["result"]["words"] == 1
                denied = await _call(text, surface, "demo.stats", raise_on_error=False)
                assert denied.is_error
            registry.revoke("text", ["demo.upper"])
            assert not await _names(text, surface)
            assert (await _call(text, surface, "demo.upper", raise_on_error=False)).is_error
            assert await _names(counts, surface) == {"demo.stats"}


async def test_hybrid_local_gateway_over_remote_direct(tmp_path, monkeypatch):
    with endpoint(tmp_path, "direct") as (url, tokens, remote):
        monkeypatch.setenv("TEST_UPSTREAM", tokens["counts"])
        local = Registry(tmp_path / "local")
        local.initialize()
        source = {
            "format": 1,
            "name": "team",
            "version": "1.0.0",
            "description": "A shared direct profile",
            "source": {
                "kind": "mcp",
                "transport": "streamable_http",
                "url": url,
                "bearer_token_env": "TEST_UPSTREAM",
            },
        }
        pack = await discover(source, trust=True)
        assert [t["name"] for t in pack["tools"]] == ["demo.stats"]
        local.install(pack)
        local.review("team.demo.stats", "read")
        local.grant("local", ["team.demo.stats"], True)
        gateway = Gateway(local, "local")
        combined = await gateway.batch(
            [
                {"name": "demo.upper", "arguments": {"text": "locally"}},
                {"name": "team.demo.stats", "arguments": {"text": "server side"}},
            ]
        )
        assert combined["complete"]
        assert combined["results"][0]["result"]["text"] == "LOCALLY"
        assert combined["results"][1]["result"]["result"]["words"] == 2
        remote.revoke("counts", ["demo.stats"])
        with pytest.raises(NexusError):
            await gateway.invoke("team.demo.stats", {"text": "again"})
        assert tokens["counts"].encode() not in local.path.read_bytes()
        gateway.close()


def test_http_refuses_ambiguous_or_missing_identities(tmp_path, monkeypatch):
    registry = Registry(tmp_path)
    registry.initialize()
    registry.create_profile("other")
    monkeypatch.setenv("EXAMPLE_A", "too-short")
    with pytest.raises(NexusError):
        Credentials(registry, ["local=EXAMPLE_A"])
    monkeypatch.setenv("EXAMPLE_A", secrets.token_urlsafe(32))
    for bindings in ([], ["local=EXAMPLE_A", "other=EXAMPLE_A"], ["absent=EXAMPLE_A"]):
        with pytest.raises(NexusError):
            create_server(registry, bindings=bindings)
