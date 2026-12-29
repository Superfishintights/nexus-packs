"""Wire tests. A subprocess and a loopback server share a tiny test protocol peer."""

import asyncio
import inspect
import json
import logging
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlunsplit

import pytest

from nexus_packs.adapters import mcp
from nexus_packs.errors import NexusError
from nexus_packs.validation import LOCAL

STDIO = {"kind": "mcp", "transport": "stdio", "command": sys.executable}
HTTP = {"kind": "mcp", "transport": "streamable_http", "url": "https://example.org/mcp"}
FAKE_TOKEN = "synthetic-token-9F"
LONG_NAME = "_test/report:" + "a" * 100
INPUT = {
    "type": "object",
    "properties": {"message": {"type": "string"}},
    "required": ["message"],
    "additionalProperties": False,
}
ARGS = {"message": "a & b"}


def _respond(request, state):
    """Copied into a temporary Python process for the stdio tests."""
    method = request["method"]
    reply = {"jsonrpc": "2.0", "id": request.get("id")}
    if method == "server/discover":
        if state.get("modern"):
            result = {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}}}
        else:
            return {**reply, "error": {"code": -32601, "message": "Method not found"}}
    elif method == "initialize":
        result = {
            "protocolVersion": "2025-11-25",
            "serverInfo": {"name": "fixture", "version": "1"},
            "capabilities": {"tools": {}},
        }
    elif method == "tools/list":
        params = request.get("params") or {}
        index = int(params.get("cursor", "0"))
        result = {"tools": state["tools"][index : index + 1]}
        if index + 1 < len(state["tools"]):
            result["nextCursor"] = str(index + 1)
        if state.get("loop"):
            result = {"tools": [], "nextCursor": "0"}
    elif method == "tools/call":
        if "rpc_error" in state:
            return {**reply, "error": state["rpc_error"]}
        result = dict(state["reply"])
    else:
        return None
    if state.get("modern") and method == "tools/list":
        result.update(cacheScope="private", ttlMs=0, resultType="complete")
    if state.get("modern") and method == "tools/call":
        result.update(resultType="complete", isError=False)
    return {**reply, "result": result}


_PROCESS = (
    "import os, sys, time, json\nfrom pathlib import Path\n"
    + inspect.getsource(_respond)
    + """
folder = Path(sys.argv[1])
assert sys.argv[2:] == ["$MESSAGE_NAME", ";", ""]
assert os.environ.get("TEST_TOKEN") and not os.environ.get("UNRELATED_TOKEN")
print(os.environ["TEST_TOKEN"], file=sys.stderr)
(folder / "pid").write_text(str(os.getpid()))
for line in sys.stdin:
    req = json.loads(line)
    state = json.loads((folder / "state").read_text())
    with (folder / "ledger").open("a") as f:
        print(json.dumps([os.getpid(), req]), file=f)
    if state.get("hang"):
        time.sleep(60)
    if state.get("drop") and req["method"] == "tools/call":
        break
    response = _respond(req, state)
    if response:
        print(json.dumps(response), flush=True)
"""
)


class Peer:
    def __init__(self, directory):
        self.directory = directory
        self.ledger = directory / "ledger"
        self.ledger.touch()
        self.state = {
            "tools": [
                {"name": "plain", "inputSchema": INPUT},
                {
                    "name": LONG_NAME,
                    "description": "Echo",
                    "inputSchema": INPUT,
                    "outputSchema": INPUT,
                    "annotations": {"readOnlyHint": True},
                },
            ],
            "reply": {"content": [], "structuredContent": ARGS},
        }
        self.update()

    def update(self, **settings):
        self.state.update(settings)
        (self.directory / "state").write_text(json.dumps(self.state))

    def requests(self, method):
        rows = [json.loads(line) for line in self.ledger.read_text().splitlines()]
        return [(session, msg) for session, msg in rows if msg["method"] == method]


@pytest.fixture(params=["stdio", "streamable_http"])
def peer(tmp_path, request, monkeypatch):
    stub = Peer(tmp_path)
    unblock = threading.Event()
    monkeypatch.setenv("MESSAGE_NAME", FAKE_TOKEN)
    monkeypatch.setenv("UNRELATED_TOKEN", "must-not-be-inherited")
    if request.param == "stdio":
        script = tmp_path / "fixture.py"
        script.write_text(_PROCESS)
        stub.source = {
            **STDIO,
            "args": [str(script), str(tmp_path), "$MESSAGE_NAME", ";", ""],
            "env": {"TEST_TOKEN": "MESSAGE_NAME"},
        }
        yield stub
        return

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_error(405)

        def do_DELETE(self):
            self.send_response(204)
            self.end_headers()

        def do_POST(self):
            if (
                stub.state.get("dual_auth")
                and self.headers.get("X-Serverless-Authorization") != "Bearer cloud-test-identity"
            ):
                self.send_error(401)
                return
            if self.headers.get("Authorization") != "Bearer " + FAKE_TOKEN:
                self.send_error(401)
                return
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            session = self.headers.get("Mcp-Session-Id")
            if req["method"] == "initialize":
                session = "session-" + str(len(stub.requests("initialize")))
            with stub.ledger.open("a") as f:
                print(json.dumps([session, {**req, "path": self.path}]), file=f)
            if self.path != "/mcp":
                self.send_error(403)
                return
            if stub.state.get("redirect") == req["method"]:
                self.send_response(307)
                self.send_header("Location", "/unexpected")
                self.end_headers()
                return
            if stub.state.get("drop") and req["method"] == "tools/call":
                self.close_connection = True
                return
            if stub.state.get("block") == req["method"]:
                unblock.wait(5)
                self.close_connection = True
                return
            response = _respond(req, stub.state)
            if response is None:
                self.send_response(202)
                self.end_headers()
                return
            body = json.dumps(response).encode()
            mime = "application/json"
            if stub.state.get("sse"):
                mime = "text/event-stream"
                body = b"event: message\ndata: " + body + b"\n\n"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            if req["method"] == "initialize":
                self.send_header("Mcp-Session-Id", session)
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        stub.source = {
            **HTTP,
            "url": f"http://127.0.0.1:{server.server_port}/mcp",
            "bearer_token_env": "MESSAGE_NAME",
        }
        try:
            yield stub
        finally:
            unblock.set()
            server.shutdown()
            thread.join()


def test_normalize_without_credentials(monkeypatch):
    monkeypatch.delenv("MISSING", raising=False)
    source = {**HTTP, "bearer_token_env": "MISSING"}
    assert mcp.normalize(source) == {**source, "timeout_seconds": 30}
    assert mcp.normalize(STDIO) == {**STDIO, "args": [], "env": {}, "timeout_seconds": 30}
    for host in ("localhost:8080", "[::1]:8080", "127.0.0.2"):
        assert mcp.normalize({**HTTP, "url": f"http://{host}/mcp"})


@pytest.mark.parametrize(
    "source",
    [
        {},
        None,
        {**STDIO, "kind": "cli"},
        {**STDIO, "transport": "sse"},
        {**STDIO, "env": {"TOKEN": "raw-token"}},
        {**STDIO, "env": {"Bad Name": "VAR"}},
        {**STDIO, "command": "run this"},
        {**STDIO, "command": "./server"},
        {**STDIO, "args": ["\0"]},
        {**STDIO, "args": [1]},
        {**STDIO, "args": "x"},
        {**STDIO, "url": "https://example.org"},
        {**STDIO, "timeout_seconds": True},
        {**HTTP, "timeout_seconds": 0},
        {**HTTP, "timeout_seconds": 301},
        {**HTTP, "command": "ignored"},
        {**HTTP, "headers": {"Authorization": "raw-token"}},
        {**HTTP, "bearer_token_env": "x-y"},
        {**HTTP, "bearer_token_env": None},
    ],
)
def test_reject_invalid_configuration(source):
    with pytest.raises(NexusError):
        mcp.normalize(source)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org",
        "http://localhost.example.org",
        "http://127.0.0.1@example.org",
        "http://127.0.0.1\\@example.org",
        "http://[::1]example.org",
        "http://127.1",
        urlunsplit(("https", "test:fixture@example.org", "", "", "")),
        "https://example.org:0",
        "https://bad..host",
        "https://-bad.example.org",
        "https://example.org:99999",
        "https://example.org/?token=value",
        "https://example.org/#",
        "https://",
        "ftp://localhost",
        "\thttp://localhost",
        "http://loca\nlhost",
        "http://127.0.0.1%2eexample.org",
        None,
    ],
)
def test_reject_endpoint(url):
    with pytest.raises(NexusError):
        mcp.normalize({**HTTP, "url": url})


async def test_pagination_invoke_and_same_session(peer):
    plain, tool = await mcp.discover(peer.source)
    assert plain["description"] == plain["name"] == "plain"
    assert LOCAL.fullmatch(tool["name"]) and len(tool["name"]) == 79
    assert tool["target"]["name"] == LONG_NAME
    assert re.fullmatch("[a-f0-9]{64}", tool["target"]["contract_sha256"])
    assert tool["effect"] == "unknown"
    assert tool["output_schema"] == INPUT
    local = {**tool, "effect": "read", "description": "My local description"}
    assert await mcp.invoke(peer.source, local, ARGS) == ARGS
    ((session, req),) = peer.requests("tools/call")
    assert session and req["params"]["name"] == LONG_NAME and req["params"]["arguments"] == ARGS
    assert [s for s, _ in peer.requests("tools/list")].count(session) == 2
    assert len(peer.requests("initialize")) == 2


async def test_changes_and_removals_block_stale_calls(peer):
    plain, original = await mcp.discover(peer.source)
    first, second = peer.state["tools"]
    third = {**first, "name": "extra"}
    peer.update(tools=[third, second, first])
    added, unchanged, reordered = await mcp.discover(peer.source)
    assert added["name"] == "extra" and unchanged == original and reordered == plain
    for change in [
        {"annotations": {"readOnlyHint": False}},
        {"inputSchema": {"type": "object"}},
        {"description": "Now behaves differently"},
        {"outputSchema": {"type": "object"}},
    ]:
        peer.update(tools=[first, {**second, **change}])
        with pytest.raises(NexusError, match="changed"):
            await mcp.invoke(peer.source, original, ARGS)
    peer.update(tools=[first])
    assert await mcp.discover(peer.source) == [plain]
    with pytest.raises(NexusError, match="disappeared"):
        await mcp.invoke(peer.source, original, ARGS)
    assert peer.requests("tools/call") == []


async def test_modern_and_sse_return_content_as_data(peer):
    peer.update(modern=True, sse=True, reply={"content": [{"type": "text", "text": "literal {}"}]})
    plain, _ = await mcp.discover(peer.source)
    assert await mcp.invoke(peer.source, plain, ARGS) == peer.state["reply"]
    assert not peer.requests("initialize")


async def test_missing_environment_reference_never_connects(peer, monkeypatch):
    monkeypatch.delenv("MESSAGE_NAME")
    with pytest.raises(NexusError, match="missing"):
        await mcp.discover(peer.source)
    assert peer.ledger.read_text() == ""


async def test_invalid_inputs_never_sent(peer):
    _, tool = await mcp.discover(peer.source)
    for args in [{}, {"message": 2}, {"message": float("nan")}, {"message": "x" * 300000}]:
        with pytest.raises(NexusError, match="arguments"):
            await mcp.invoke(peer.source, tool, args)
    assert len(peer.requests("initialize")) == 1
    assert not peer.requests("tools/call")


async def test_discovery_rejects_bad_metadata(peer):
    first, second = peer.state["tools"]
    for tools in [
        [first, first],
        [{**first, "inputSchema": {"type": "string"}}],
        [{**first, "name": ""}],
        [{**first, "inputSchema": {"$ref": "https://example.org/schema"}}],
        [{**second, "outputSchema": {"type": "nonsense"}}],
        [{**first, "description": FAKE_TOKEN}],
    ]:
        peer.update(tools=tools)
        with pytest.raises(NexusError, match="discovery"):
            await mcp.discover(peer.source)
    peer.update(loop=True)
    with pytest.raises(NexusError, match="discovery"):
        await mcp.discover(peer.source)


async def test_bad_results_and_errors_never_escape_or_retry(peer, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    _, tool = await mcp.discover(peer.source)
    for index, settings in enumerate(
        [
            {"reply": {"content": [], "isError": True}},
            {"reply": {"content": []}},
            {"reply": {"content": [], "structuredContent": {"message": False}}},
            {"reply": {"content": [], "structuredContent": {"message": FAKE_TOKEN}}},
            {"rpc_error": {"code": -32020, "message": FAKE_TOKEN}},
            {"drop": True},
        ],
        1,
    ):
        peer.update(**settings)
        with pytest.raises(NexusError, match="before retrying") as exc:
            await mcp.invoke(peer.source, tool, ARGS)
        assert len(peer.requests("tools/call")) == index
        assert FAKE_TOKEN not in str(exc.value) + caplog.text + capfd.readouterr().err


async def test_transport_limits(peer, monkeypatch):
    monkeypatch.setattr(mcp, "_MAX_BYTES", 4096)
    peer.update(tools=[{**peer.state["tools"][0], "description": "a" * 8192}])
    with pytest.raises(NexusError, match="discovery"):
        await mcp.discover(peer.source)


async def test_session_lifecycle(peer):
    if peer.source["transport"] == "stdio":
        peer.update(hang=True)
        with pytest.raises(NexusError, match="timed out"):
            await mcp.discover({**peer.source, "timeout_seconds": 1})
        if os.name == "posix":
            with pytest.raises(ProcessLookupError):
                os.kill(int((peer.directory / "pid").read_text()), 0)
    else:
        _, tool = await mcp.discover(peer.source)
        peer.update(redirect="tools/call")
        with pytest.raises(NexusError, match="before retrying"):
            await mcp.invoke(peer.source, tool, ARGS)
        assert [r["path"] for _, r in peer.requests("tools/call")] == ["/mcp"]


async def test_cancel_releases_session(peer):
    peer.update(hang=True, block="server/discover")
    running = asyncio.create_task(mcp.discover(peer.source))
    try:
        async with asyncio.timeout(5):
            while not peer.requests("server/discover"):
                await asyncio.sleep(0.01)
    finally:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    if peer.source["transport"] == "stdio" and os.name == "posix":
        with pytest.raises(ProcessLookupError):
            os.kill(int((peer.directory / "pid").read_text()), 0)


async def test_structured_scalar_is_validated_without_publishing_object_schema(peer):
    first = peer.state["tools"][0]
    peer.update(
        modern=True,
        tools=[{**first, "outputSchema": {"type": "integer"}}],
        reply={"content": [], "structuredContent": 0},
    )
    (tool,) = await mcp.discover(peer.source)
    assert "output_schema" not in tool
    assert await mcp.invoke(peer.source, tool, ARGS) == 0
    peer.update(reply={"content": [], "structuredContent": "not an integer"})
    with pytest.raises(NexusError, match="before retrying"):
        await mcp.invoke(peer.source, tool, ARGS)


async def test_target_or_schema_tampering_cannot_redirect_a_call(peer):
    _, tool = await mcp.discover(peer.source)
    for override in [
        {"target": {**tool["target"], "name": "plain"}},
        {"target": {**tool["target"], "contract_sha256": "0" * 64}},
        {"input_schema": {}},
        {"output_schema": {}},
    ]:
        with pytest.raises(NexusError, match="changed"):
            await mcp.invoke(peer.source, {**tool, **override}, ARGS)
    assert not peer.requests("tools/call")


async def test_gateway_reviews_and_invalidates_changed_permissions(peer):
    from nexus_packs.gateway import Gateway
    from nexus_packs.packs import discover
    from nexus_packs.registry import Registry

    definition = {
        "format": 1,
        "name": "counter",
        "version": "1.0.0",
        "description": "Fixture pack",
        "source": peer.source,
    }
    store = Registry(peer.directory / "home")
    store.initialize(empty=True)
    gate = Gateway(store, "local")
    try:
        name = "counter.plain"
        with pytest.raises(NexusError):
            await discover(definition, trust=False)
        assert not peer.ledger.read_text()
        installed = store.install(await discover(definition, trust=True))
        with pytest.raises(NexusError):
            store.grant("local", [name])
        store.review(name, "read")
        with pytest.raises(NexusError):
            await gate.invoke(name, ARGS)
        store.grant("local", [name])
        assert await gate.invoke(name, ARGS) == ARGS
        first, second = peer.state["tools"]
        peer.update(tools=[{**first, "annotations": {"readOnlyHint": False}}, second])
        with pytest.raises(NexusError):
            await gate.invoke(name, ARGS)
        assert len(peer.requests("tools/call")) == 1
        fresh = await discover(definition, trust=True)
        changed = store.install(fresh, expected=installed["revision"])
        assert changed["changed"] == ["plain"]
        assert name not in gate.catalog()
        with pytest.raises(NexusError):
            store.grant("local", [name])
    finally:
        gate.close()


async def test_separate_identity_for_cloud_run(peer, monkeypatch):
    if peer.source["transport"] != "streamable_http":
        with pytest.raises(NexusError):
            mcp.normalize({**peer.source, "cloud_run_id_token_env": "EXAMPLE_IDENTITY"})
        return
    peer.update(dual_auth=True)
    source = {**peer.source, "cloud_run_id_token_env": "EXAMPLE_IDENTITY"}
    monkeypatch.delenv("EXAMPLE_IDENTITY", raising=False)
    with pytest.raises(NexusError):
        await mcp.discover(source)
    monkeypatch.setenv("EXAMPLE_IDENTITY", FAKE_TOKEN)
    with pytest.raises(NexusError):
        await mcp.discover(source)
    monkeypatch.setenv("EXAMPLE_IDENTITY", "cloud-test-identity")
    tools = await mcp.discover(source)
    assert len(tools) == 2
    assert await mcp.invoke(source, tools[1], ARGS) == ARGS
    assert "cloud-test-identity" not in json.dumps(tools)


@pytest.mark.parametrize(
    "flag", ["--token", "--api-key=value", "--my-secret", "Authorization: Bearer value"]
)
def test_reject_credential_flags(flag):
    with pytest.raises(NexusError):
        mcp.normalize({**STDIO, "args": [flag]})
