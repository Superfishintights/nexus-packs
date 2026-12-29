import base64
import gzip
import json
import re
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit, urlunsplit

import pytest

from nexus_packs.adapters import openapi
from nexus_packs.errors import NexusError
from nexus_packs.validation import RESPONSE_LIMIT, validate_value

EXAMPLES = Path(__file__).parents[1] / "examples" / "openapi"
AUTH = {"env": "DEMO_WORKFLOW_KEY", "header": "X-Workflow-Key"}


def source(spec=EXAMPLES / "v1.json"):
    return {"kind": "openapi", "spec": str(spec), "base_url_env": "DEMO_SERVICE_URL", "auth": AUTH}


def template():
    return json.loads((EXAMPLES / "v1.json").read_text())


async def compile_doc(tmp_path, spec):
    path = tmp_path / "spec.json"
    path.write_text(spec if isinstance(spec, str) else json.dumps(spec))
    return {t["name"]: t for t in await openapi.discover(source(path))}


@pytest.fixture
def service(monkeypatch):
    calls = []
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def serve(self):
            length = int(self.headers.get("Content-Length", 0))
            calls.append((self.command, self.path, self.headers, self.rfile.read(length)))
            status, payload, headers = replies.pop(0)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(payload)
            except OSError:
                pass  # The client may stop reading an oversized or refused response.

        do_GET = do_POST = do_PATCH = do_DELETE = serve

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        address = f"http://127.0.0.1:{http.server_port}"
        thread = Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        monkeypatch.setenv("DEMO_SERVICE_URL", address + "/api/v1/")
        monkeypatch.setenv("DEMO_WORKFLOW_KEY", "demo-test-value")
        try:
            yield address, calls, replies
        finally:
            http.shutdown()
            thread.join()


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "rest"},
        {"token": "inline"},
        {"spec": "http://example.org/spec"},
        {"base_url": "https://example.org"},
        {"base_url_env": "BAD name"},
        {"spec": urlunsplit(("https", "test:fixture@example.org", "/spec", "", ""))},
        {"spec": "https://example.org/spec?k=bad"},
        {"spec": "file:///tmp/other"},
        {"spec": "\n"},
        {"spec": "http://127.0.0.1/%2e%2e/a"},
        {"auth": {"env": "KEY", "header": "Host"}},
        {"auth": {"header": "X-Key", "value": "inline"}},
        {"auth": {"header": "X-Forwarded-Host", "env": "KEY"}},
        {"auth": {"header": "Authorization", "env": "KEY", "prefix": "inline "}},
        {"auth": {"header": "X-API-Key\nInjected", "env": "KEY"}},
    ],
)
def test_reject_configuration(change):
    with pytest.raises(NexusError):
        openapi.normalize(source() | change)


async def test_examples_change_only_affected_operations(monkeypatch):
    monkeypatch.delenv("DEMO_SERVICE_URL", raising=False)
    monkeypatch.delenv("DEMO_WORKFLOW_KEY", raising=False)
    old, new = [
        {t["name"]: t for t in await openapi.discover(source(EXAMPLES / filename))}
        for filename in ("v1.json", "v2.json")
    ]
    assert old.keys() - new.keys() == {"deleteWorkflow"}
    assert new.keys() - old.keys() == {"activateWorkflow"}
    assert old["getWorkflow"] == new["getWorkflow"]
    assert old["listWorkflows"] != new["listWorkflows"]
    assert all(tool["effect"] == "unknown" for tool in [*old.values(), *new.values()])
    assert "output_schema" not in old["deleteWorkflow"]
    assert old["getWorkflow"]["output_schema"]["required"] == ["id", "name"]
    assert "$ref" not in json.dumps(old)


async def test_contract_covers_details_outside_input_output(tmp_path):
    spec = template()
    original = await compile_doc(tmp_path, spec)
    op = spec["paths"]["/workflows"]["get"]
    op["responses"]["400"] = {"description": "Bad request"}
    changed = await compile_doc(tmp_path, spec)
    assert original["getWorkflow"] == changed["getWorkflow"]
    assert original["listWorkflows"]["target"] != changed["listWorkflows"]["target"]
    spec["components"]["securitySchemes"]["apiKey"]["name"] = "X-Other-Key"
    updated = await compile_doc(tmp_path, spec)
    assert original["getWorkflow"]["target"] != updated["getWorkflow"]["target"]


async def test_stable_names_parameter_override_and_nullable(tmp_path):
    spec = template()
    item = spec["paths"]["/workflows/{id}"]
    item["get"]["parameters"] = [
        {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}
    ]
    item["get"].pop("operationId")
    item["delete"]["operationId"] = "🧰" * 200
    spec["components"]["schemas"]["Workflow"]["properties"]["name"]["nullable"] = True
    tools = await compile_doc(tmp_path, spec)
    assert tools == await compile_doc(tmp_path, spec)
    assert all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,78}", name) for name in tools)
    getter = next(t for t in tools.values() if t["description"] == "Get a workflow")
    assert getter["input_schema"]["properties"]["id"] == {"type": "integer"}
    assert getter["output_schema"]["properties"]["name"]["type"] == ["string", "null"]


async def test_fetch_and_invoke_separate_destinations(service, tmp_path):
    address, calls, replies = service
    spec = template()
    spec["servers"] = [{"url": address + "/wrong"}]
    spec["paths"]["/workflows"]["get"]["parameters"] += [
        {
            "name": "labels[]",
            "in": "query",
            "schema": {"type": "array", "items": {"type": "string"}},
        }
    ]
    replies.append((200, json.dumps(spec).encode(), {"Content-Type": "application/json"}))
    cfg = source(address + "/spec")
    tool = next(t for t in await openapi.discover(cfg) if t["name"] == "listWorkflows")
    assert calls[0][1] == "/spec" and "X-Workflow-Key" not in calls[0][2]
    replies.append((200, b"[]", {"Content-Type": "application/json; charset=utf-8"}))
    args = {"limit": 4, "labels[]": ["new", "x=y&a=1"]}
    assert await openapi.invoke(cfg, tool, args) == []
    method, path, headers, body = calls[1]
    assert method == "GET" and urlsplit(path).path == "/api/v1/workflows"
    assert parse_qs(urlsplit(path).query) == {"limit": ["4"], "labels[]": args["labels[]"]}
    assert headers["X-Workflow-Key"] == "demo-test-value" and body == b""
    assert len(calls) == 2 and "demo-test-value" not in json.dumps(tool)


async def test_handwritten_rest_and_credential_prefix(service):
    address, calls, replies = service
    cfg = {
        "kind": "openapi",
        "spec": str(EXAMPLES / "manual.yaml"),
        "base_url": address + "/",
        "auth": {"header": "Authorization", "prefix": "Bearer ", "env": "DEMO_WORKFLOW_KEY"},
    }
    [tool] = await openapi.discover(cfg)
    replies.append((204, b"", {}))
    args = {"item-id": "red hat", "dry-run": False, "body": {"name": "Hello"}}
    assert await openapi.invoke(cfg, tool, args) is None
    method, path, headers, body = calls[0]
    assert (method, path) == ("PATCH", "/items/red%20hat?dry-run=false")
    assert headers["Authorization"] == "Bearer demo-test-value"
    assert headers["Content-Type"] == "application/json" and json.loads(body) == args["body"]
    with pytest.raises(NexusError):
        await openapi.invoke(cfg, tool, args | {"body": {"unknown": True}})
    assert len(calls) == 1


async def test_no_network_for_invalid_input_or_auth(service, monkeypatch):
    _, calls, _ = service
    tools = {t["name"]: t for t in await openapi.discover(source())}
    tool = tools["getWorkflow"]
    for value in ("", "..", ".", "a/b", "a\\b", "%2e%2e", "x?a=1", "#frag", "a\nb", " / ", 3):
        with pytest.raises(NexusError):
            await openapi.invoke(source(), tool, {"id": value})
    for args in ({"limit": 101}, {"url": "https://example.org"}, {"body": {}}, {"limit": True}):
        with pytest.raises(NexusError):
            await openapi.invoke(source(), tools["listWorkflows"], args)
    for value in ("", "bad\r\nAdditional: header"):
        monkeypatch.setenv("DEMO_WORKFLOW_KEY", value)
        with pytest.raises(NexusError):
            await openapi.invoke(source(), tool, {"id": "1"})
    assert not calls


async def test_refused_responses_do_not_redirect_or_echo(service):
    address, calls, replies = service
    tool = next(t for t in await openapi.discover(source()) if t["name"] == "listWorkflows")
    media = {"Content-Type": "application/json"}
    for reply in (
        (302, b"", {"Location": address + "/untrusted"}),
        (403, b"private server error", {}),
        (200, b'"demo-\\u0074est-value"', media),
        (200, b"not json", media),
        (200, b"{}", {"Content-Type": "text/plain"}),
        (200, b'{"k":1, "k":2}', media),
        (200, b"NaN", media),
        (200, b"", media),
        (200, b"0" * (RESPONSE_LIMIT + 1), media),
        (200, b"{}", media | {"Content-Encoding": "gzip"}),
    ):
        replies.append(reply)
        with pytest.raises(NexusError) as err:
            await openapi.invoke(source(), tool, {})
        assert "demo-test-value" not in str(err.value)
        assert "private server error" not in str(err.value)
    replies.append((301, b"", {"Location": address + "/untrusted"}))
    with pytest.raises(NexusError):
        await openapi.discover(source(address + "/spec"))
    assert all("/untrusted" not in path for _, path, _, _ in calls)


@pytest.mark.parametrize(
    "invalid",
    [
        '{"openapi":"3.0.3","openapi":"3.1.0"}',
        "openapi: 3.0.3\nopenapi: 3.0.2",
        "bad: &alias [*alias]",
        "!!python/object:builtins.object {}",
        {"openapi": "2.0"},
    ],
)
async def test_reject_invalid_files(tmp_path, invalid):
    with pytest.raises(NexusError):
        await compile_doc(tmp_path, invalid)


async def test_reject_unsafe_paths_ambiguous_operations_and_references(tmp_path, service):
    address, calls, _ = service
    for unsafe in ("//example.org", "/../admin", "/%2e%2e/", "/x?x=y", "/x\\y", "/{missing}"):
        spec = template()
        spec["paths"][unsafe] = spec["paths"].pop("/workflows")
        with pytest.raises(NexusError):
            await compile_doc(tmp_path, spec)
    for ref in (address + "/untrusted", "#/components/schemas/Workflow", "#/missing"):
        spec = template()
        spec["components"]["schemas"]["Workflow"] = {"$ref": ref}
        with pytest.raises(NexusError):
            await compile_doc(tmp_path, spec)
    for change in (
        {"operationId": "getWorkflow"},
        {"parameters": [{"name": "id", "in": "header", "schema": {"type": "string"}}]},
        {"parameters": [{"name": "body", "in": "query", "schema": {"type": "string"}}]},
        {"parameters": [{"name": "id", "in": "query", "schema": {"type": "object"}}]},
        {"responses": {}},
        {"requestBody": {"content": {"text/plain": {"schema": {"type": "string"}}}}},
    ):
        spec = template()
        spec["paths"]["/workflows"]["get"].update(change)
        with pytest.raises(NexusError):
            await compile_doc(tmp_path, spec)
    assert not calls


async def test_path_value_cannot_choose_a_different_operation(service, tmp_path):
    _, calls, replies = service
    spec = template()
    spec["paths"]["/workflows/all"] = {
        "delete": {"operationId": "deleteAll", "responses": {"204": {"description": "Deleted"}}}
    }
    tools = await compile_doc(tmp_path, spec)
    for name in ("all", "ALL"):
        with pytest.raises(NexusError, match="different"):
            await openapi.invoke(source(), tools["deleteWorkflow"], {"id": name})
    replies.append((204, b"", {}))
    assert await openapi.invoke(source(), tools["deleteWorkflow"], {"id": "123"}) is None
    assert len(calls) == 1 and calls[0][1].endswith("/workflows/123")
    assert "reserved" not in tools["getWorkflow"]["target"]


async def test_pack_examples_round_trip():
    from nexus_packs.packs import changes, discover

    old, new, manual = [
        await discover(str(EXAMPLES / filename), trust=True)
        for filename in ("workflows.json", "workflows-v2.json", "items.json")
    ]
    assert changes(old, new) == {
        "added": ["activateWorkflow"],
        "changed": ["listWorkflows"],
        "removed": ["deleteWorkflow"],
        "unchanged": 1,
        "different": True,
    }
    assert manual["tools"][0]["name"] == "renameItem"


async def test_bound_encoded_query_before_request(service, tmp_path):
    _, calls, _ = service
    spec = template()
    key = "label" * 100
    spec["paths"]["/workflows"]["get"]["parameters"].append(
        {"in": "query", "name": key, "schema": {"type": "array", "items": {"type": "string"}}}
    )
    tools = await compile_doc(tmp_path, spec)
    for values in (["a"] * 100, ["é" * 3000]):
        with pytest.raises(NexusError, match="HTTP URL"):
            await openapi.invoke(source(), tools["listWorkflows"], {key: values})
    assert calls == []


async def test_gateway_authorizes_validates_and_rechecks_after_update(service, tmp_path):
    from nexus_packs.gateway import Gateway
    from nexus_packs.packs import discover
    from nexus_packs.registry import Registry

    _, calls, replies = service
    registry = Registry(tmp_path / "home")
    registry.initialize(empty=True)
    old = await discover(str(EXAMPLES / "workflows.json"), trust=True)
    new = await discover(str(EXAMPLES / "workflows-v2.json"), trust=True)
    original = registry.install(old)["revision"]
    gateway = Gateway(registry, "local")
    listing, getter = "workflows.listWorkflows", "workflows.getWorkflow"
    with pytest.raises(NexusError):
        await gateway.invoke(listing, {})
    for name in (listing, getter):
        registry.review(name, "read")
    registry.grant("local", [listing, getter])
    media = {"Content-Type": "application/json"}
    replies.append((200, b"[]", media))
    assert await gateway.invoke(listing, {"limit": 90}) == []
    replies.append((200, b'{"unexpected":"private-value"}', media))
    with pytest.raises(NexusError) as err:
        await gateway.invoke(getter, {"id": "1"})
    assert "private-value" not in str(err.value)
    registry.install(new, expected=original)
    for name in (listing, "workflows.activateWorkflow", "workflows.deleteWorkflow"):
        with pytest.raises(NexusError):
            await gateway.invoke(name, {})
    replies.append((200, b'{"id":"1","name":"Example"}', media))
    assert (await gateway.invoke(getter, {"id": "1"}))["name"] == "Example"
    registry.rollback("workflows", original)
    with pytest.raises(NexusError):
        await gateway.invoke(listing, {})
    assert len(calls) == 3
    assert b"demo-test-value" not in registry.path.read_bytes()


async def test_mixed_success_contract_does_not_advertise_one_schema(tmp_path):
    spec = template()
    item = spec["paths"]["/workflows"]["get"]
    item["responses"]["204"] = {"description": "No result"}
    tools = await compile_doc(tmp_path, spec)
    assert "output_schema" not in tools["listWorkflows"]
    spec["paths"]["/other"] = spec["paths"].pop("/workflows")
    moved = await compile_doc(tmp_path, spec)
    assert (
        moved["listWorkflows"]["target"]["contract"] != tools["listWorkflows"]["target"]["contract"]
    )


def operation_spec(**operation):
    return {
        "openapi": "3.0.3",
        "info": {"title": "Sample package", "version": "1"},
        "paths": {"/reports": {"post": {"operationId": "report", **operation}}},
    }


async def test_dates_stay_json_strings(tmp_path):
    tools = await compile_doc(
        tmp_path,
        """
openapi: 3.0.3
info: {title: Calendar demo, version: "1"}
paths:
  /events:
    get:
      operationId: events
      parameters:
        - name: day
          in: query
          schema: {type: string, default: 2024-09-15, example: 2025-01-01T12:16:40Z}
      responses:
        "204": {description: No events}
""",
    )
    schema = tools["events"]["input_schema"]["properties"]["day"]
    assert schema["default"] == "2024-09-15"
    assert schema["example"] == "2025-01-01T12:16:40Z"


async def test_recursive_models_are_local_and_directional(tmp_path):
    ref = {"$ref": "#/components/schemas/Tree"}
    media = {"application/json": {"schema": ref}}
    spec = operation_spec(
        requestBody={"required": True, "content": media},
        responses={"200": {"description": "Generated tree", "content": media}},
    )
    spec["components"] = {
        "schemas": {
            "Tree": {
                "type": "object",
                "required": ["name", "result", "instruction"],
                "properties": {
                    "name": {"type": "string"},
                    "result": {"type": "integer", "readOnly": True},
                    "instruction": {"type": "string", "writeOnly": True},
                    "children": {"type": "array", "items": ref},
                },
            }
        }
    }
    tool = (await compile_doc(tmp_path, spec))["report"]
    give = {"name": "leaf", "instruction": "count"}
    receive = {"name": "leaf", "result": 1}
    for contract, valid, forbidden, wrap in (
        (tool["input_schema"], give, receive, lambda data: {"body": data}),
        (tool["output_schema"], receive, give, lambda data: data),
    ):
        assert len(contract["$defs"]) == 1
        validate_value(contract, wrap(valid | {"children": [valid | {"children": [valid]}]}))
        with pytest.raises(NexusError):
            validate_value(contract, wrap(valid | {"children": [valid | forbidden]}))
        with pytest.raises(NexusError):
            validate_value(contract, wrap(valid | {"children": [{}]}))


async def test_idempotency_header_and_scalar_alternatives(service, tmp_path):
    _, calls, replies = service
    spec = operation_spec(
        parameters=[
            {"name": "Idempotency-Key", "in": "header", "schema": {"type": "string"}},
            {
                "name": "format",
                "in": "query",
                "schema": {
                    "anyOf": [
                        {"type": "string", "enum": ["plain"]},
                        {"type": "string", "pattern": "^custom-"},
                    ]
                },
            },
        ],
        responses={"201": {"description": "Created"}},
    )
    tool = (await compile_doc(tmp_path, spec))["report"]
    args = {"Idempotency-Key": "once-123", "format": "plain"}
    replies.append((201, b"", {}))
    assert await openapi.invoke(source(), tool, args) is None
    _, path, headers, _ = calls[0]
    assert path.endswith("/reports?format=plain")
    assert headers["Idempotency-Key"] == "once-123"
    assert headers["X-Workflow-Key"] == "demo-test-value"
    for bad in (
        {"Idempotency-Key": "ok\r\nHost: other"},
        {"Idempotency-Key": "x" * 256},
        {"Host": "other"},
        {"format": {}},
        {"format": "bad"},
    ):
        with pytest.raises(NexusError):
            await openapi.invoke(source(), tool, args | bad)
    assert len(calls) == 1


async def test_multipart_only_sends_explicit_inline_bytes(service, tmp_path):
    _, calls, replies = service
    schema = {
        "type": "object",
        "required": ["sheet", "mode"],
        "properties": {
            "sheet": {"type": "string", "format": "binary"},
            "mode": {"type": "string", "enum": ["append"]},
        },
    }
    spec = operation_spec(
        requestBody={"required": True, "content": {"multipart/form-data": {"schema": schema}}},
        responses={"204": {"description": "Imported"}},
    )
    tool = (await compile_doc(tmp_path, spec))["report"]
    payload = b"quantity\n7\n"
    file = {
        "filename": "report.csv",
        "data": base64.b64encode(payload).decode(),
        "content_type": "text/csv",
    }
    body = {"sheet": file, "mode": "append"}
    replies.append((204, b"", {}))
    assert await openapi.invoke(source(), tool, {"body": body}) is None
    _, _, headers, multipart = calls[0]
    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + headers["Content-Type"].encode() + b"\r\n\r\n" + multipart
    )
    fields = {
        part.get_param("name", header="content-disposition"): part for part in message.iter_parts()
    }
    assert fields["sheet"].get_filename() == "report.csv"
    assert fields["sheet"].get_content_type() == "text/csv"
    assert fields["sheet"].get_payload(decode=True) == payload
    assert fields["mode"].get_payload(decode=True) == b"append"
    for bad in (
        {"filename": "../file.csv"},
        {"data": "!"},
        {"path": "file.csv"},
        {"content_type": "text/plain\nInjected: x"},
    ):
        with pytest.raises(NexusError):
            await openapi.invoke(source(), tool, {"body": body | {"sheet": file | bad}})
    assert len(calls) == 1


async def test_gzip_download_stays_opaque_and_bounded(service, tmp_path):
    _, calls, replies = service
    media = {"application/gzip": {"schema": {"type": "string", "format": "binary"}}}
    spec = operation_spec(responses={"200": {"description": "Archive", "content": media}})
    tool = (await compile_doc(tmp_path, spec))["report"]
    payload = gzip.compress(b"Sample report")
    headers = {"Content-Type": "application/gzip"}
    replies.append((200, payload, headers))
    value = await openapi.invoke(source(), tool, {})
    assert calls[0][2]["Accept"] == "application/gzip"
    assert base64.b64decode(value) == payload
    validate_value(tool["output_schema"], value)
    for data, meta in (
        (b"not a gzip file", headers),
        (payload, {"Content-Type": "application/json"}),
        (payload, headers | {"Content-Encoding": "gzip"}),
        (payload + b"x" * (RESPONSE_LIMIT * 3 // 4), headers),
    ):
        replies.append((200, data, meta))
        with pytest.raises(NexusError):
            await openapi.invoke(source(), tool, {})
