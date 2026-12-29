"""Discover and invoke tools on an operator-configured MCP server."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import signal
import subprocess
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from urllib.parse import urlsplit

import anyio
import httpx2
from anyio.abc import ObjectReceiveStream, ObjectSendStream
from anyio.streams.buffered import BufferedByteReceiveStream
from mcp import Client, types
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import SessionMessage

from nexus_packs.errors import NexusError
from nexus_packs.validation import (
    ENV,
    LOCAL,
    RESPONSE_LIMIT,
    digest,
    encode,
    size,
    validate_schema,
    validate_value,
)

_MAX_BYTES = 8 * 1024 * 1024
_MAX_PAGES = 100
_MAX_TOOLS = 4096
_COMMAND = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+@-]*")
_COMMON = {"kind", "transport", "timeout_seconds"}
_TOKEN_HEADERS = {
    "bearer_token_env": "Authorization",
    "cloud_run_id_token_env": "X-Serverless-Authorization",
}
_SENSITIVE_FLAG = re.compile(
    r"^--?(?:.*[-_])?(?:pass(?:word|phrase)?|token|api[-_]?key|secret|cookie|authorization)(?:=|$)",
    re.IGNORECASE,
)


def _text(value, limit=4096):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable()


def _endpoint(value):
    if not _text(value) or not value.isascii() or any(c in value for c in " \\?#"):
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if not host or parts.port == 0:
            return False
        if not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[a-fA-F\d:.]+\])(?::\d+)?", parts.netloc):
            return False
        if ":" not in host and (
            len(host) > 253
            or not all(
                re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in host.rstrip(".").split(".")
            )
            or host.endswith("..")
        ):
            return False
        if parts.scheme == "https":
            return True
        return parts.scheme == "http" and (
            host == "localhost" or ipaddress.ip_address(host).is_loopback
        )
    except ValueError:
        return False


def normalize(source: dict) -> dict:
    """Check the public configuration without resolving environment names or connecting."""
    if not isinstance(source, dict) or source.get("kind") != "mcp":
        raise NexusError("Expected an MCP source")
    timeout = source.get("timeout_seconds", 30)
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise NexusError("MCP timeout_seconds must be an integer from 1 to 300")
    normalized = {**source, "timeout_seconds": timeout}
    if source.get("transport") == "stdio":
        if source.keys() - _COMMON - {"command", "args", "env"}:
            raise NexusError("Unexpected MCP stdio field")
        command = source.get("command")
        if not _text(command) or not (_COMMAND.fullmatch(command) or os.path.isabs(command)):
            raise NexusError("MCP command must be an executable name or absolute path")
        if os.name == "nt" and not command.lower().endswith(".exe"):
            raise NexusError("On Windows, specify a native .exe command")
        args = source.get("args", [])
        if (
            not isinstance(args, list)
            or len(args) > 256
            or not all(
                isinstance(arg, str) and len(arg) <= 16384 and "\0" not in arg for arg in args
            )
        ):
            raise NexusError("MCP args must be a list of fixed strings")
        if any(
            _SENSITIVE_FLAG.match(arg)
            or arg.lower().lstrip().startswith(("authorization:", "bearer ", "x-api-key:"))
            for arg in args
        ):
            raise NexusError("Use MCP environment references, never credentials in arguments")
        env = source.get("env", {})
        if (
            not isinstance(env, dict)
            or len(env) > 64
            or not all(
                isinstance(name, str) and ENV.fullmatch(name)
                for pair in env.items()
                for name in pair
            )
        ):
            raise NexusError("MCP env must map child environment names to parent environment names")
        if os.name == "nt" and len({key.upper() for key in env}) != len(env):
            raise NexusError("Duplicate MCP environment names")
        normalized.update(args=list(args), env=dict(env))
    elif source.get("transport") == "streamable_http":
        if source.keys() - _COMMON - {"url", *_TOKEN_HEADERS}:
            raise NexusError("Unexpected MCP Streamable HTTP field")
        if not _endpoint(source.get("url")):
            raise NexusError(
                "Use an HTTPS MCP endpoint or loopback HTTP, without credentials, query or fragment"
            )
        refs = [source[k] for k in _TOKEN_HEADERS if k in source]
        if not all(isinstance(v, str) and ENV.fullmatch(v) for v in refs) or len(set(refs)) != len(
            refs
        ):
            raise NexusError("Use distinct credential environment names for MCP headers")
    else:
        raise NexusError("MCP transport must be stdio or streamable_http")
    return normalized


def _credentials(source):
    names = set(source.get("env", {}).values())
    names.update(source[key] for key in _TOKEN_HEADERS if key in source)
    values = {name: os.environ.get(name) for name in names}
    if not all(values.values()):
        raise NexusError("A required MCP environment variable is missing or empty")
    tokens = [values[source[key]] for key in _TOKEN_HEADERS if key in source]
    if any(not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value) for value in tokens) or len(
        set(tokens)
    ) != len(tokens):
        raise NexusError("Invalid or reused MCP bearer token")
    return values


def _check_data(value, secrets, limit):
    size(value, limit)
    if secrets:
        encoded = encode(value)
        if any(encode(secret)[1:-1] in encoded for secret in secrets.values()):
            raise NexusError("MCP data contains a configured credential")


# The SDK's stdio transport buffers an entire line before parsing. Apply a wire
# limit first and construct only the two streams expected by the SDK client.
class _Reader(ObjectReceiveStream):
    def __init__(self, pipe):
        self.pipe = BufferedByteReceiveStream(pipe)
        self.remaining = _MAX_BYTES

    async def receive(self):
        try:
            line = await self.pipe.receive_until(b"\n", self.remaining)
        except anyio.IncompleteRead:
            raise anyio.EndOfStream from None
        self.remaining -= len(line) + 1
        if self.remaining < 0:
            raise NexusError("MCP stdio input exceeded the session limit")
        return SessionMessage(types.jsonrpc_message_adapter.validate_json(line, by_name=False))

    async def aclose(self):
        await self.pipe.aclose()


class _Writer(ObjectSendStream):
    def __init__(self, pipe):
        self.pipe = pipe

    async def send(self, item):
        data = item.message.model_dump_json(by_alias=True, exclude_unset=True).encode()
        await self.pipe.send(data + b"\n")

    async def aclose(self):
        # _stdio owns shutdown, including the deadline for closing stdin.
        pass


@asynccontextmanager
async def _stdio(source, secrets):
    inherited = ("PATH", "SYSTEMROOT") if os.name == "nt" else ("PATH",)
    env = {k: os.environ[k] for k in inherited if k in os.environ}
    env.update({child: secrets[parent] for child, parent in source["env"].items()})
    process = await anyio.open_process(
        [source["command"], *source["args"]],
        env=env,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name == "posix",
    )
    try:
        yield _Reader(process.stdout), _Writer(process.stdin)
    finally:
        with anyio.CancelScope(shield=True):
            with anyio.move_on_after(0.5), suppress(OSError, anyio.BrokenResourceError):
                await process.stdin.aclose()
                await process.wait()
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                elif process.returncode is None:
                    process.kill()
            with anyio.move_on_after(2):
                await process.aclose()


class _LimitedStream(httpx2.AsyncByteStream):
    def __init__(self, stream, budget):
        self.stream = stream
        self.budget = budget

    async def __aiter__(self):
        async for chunk in self.stream:
            self.budget(len(chunk))
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


@asynccontextmanager
async def _http(source, secrets):
    remaining = _MAX_BYTES

    def consume(size):
        nonlocal remaining
        remaining -= size
        if remaining < 0:
            raise NexusError("MCP HTTP input exceeded the session limit")

    async def guard(response):
        # The SDK has its own redirect loop even with follow_redirects=False.
        if 300 <= response.status_code < 400:
            raise NexusError("MCP redirects are disabled")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise NexusError("Compressed MCP responses are disabled")
        response.stream = _LimitedStream(response.stream, consume)

    headers = {"Accept-Encoding": "identity"}
    for key, header in _TOKEN_HEADERS.items():
        if key in source:
            headers[header] = "Bearer " + secrets[source[key]]
    async with (
        httpx2.AsyncClient(
            headers=headers,
            event_hooks={"response": [guard]},
            trust_env=False,
            timeout=source["timeout_seconds"],
            follow_redirects=False,
        ) as http,
        streamable_http_client(source["url"], http_client=http) as streams,
    ):
        yield streams


@contextmanager
def _quiet_wire_logs():
    # SDK diagnostics can quote upstream bytes, arguments and session IDs. Only
    # suppress records in this call's context, including its transport tasks.
    active = ContextVar("mcp_call", default=False)
    token = active.set(True)

    def allow(record):
        return not active.get()

    loggers = [
        logging.getLogger(name)
        for name in (
            "mcp.client.streamable_http",
            "mcp.client.session",
            "mcp.shared.jsonrpc_dispatcher",
            "httpx2",
            "httpcore2.http11",
        )
    ]
    for logger in loggers:
        logger.addFilter(allow)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(allow)
        active.reset(token)


def _project(item):
    if not _text(item.name):
        raise NexusError("Invalid MCP tool name")
    name = item.name
    if not LOCAL.fullmatch(name):
        prefix = re.sub("[^A-Za-z0-9._-]", "_", name).lstrip("._-")[:62] or "tool"
        name = prefix + "-" + hashlib.sha256(name.encode()).hexdigest()[:16]
    validate_schema(item.input_schema)
    if item.input_schema.get("type", "object") != "object":
        raise NexusError("MCP input schema must describe an object")
    if item.description and ("\0" in item.description or len(item.description) > 16384):
        raise NexusError("Invalid MCP tool description")
    contract = item.model_dump(
        mode="json",
        by_alias=True,
        exclude_none=True,
        include={
            "name",
            "title",
            "description",
            "input_schema",
            "output_schema",
            "annotations",
            "execution",
        },
    )
    tool = {
        "name": name,
        "description": item.description or name,
        "input_schema": item.input_schema,
        "effect": "unknown",
        "target": {
            "name": item.name,
            "contract_sha256": digest(contract),
        },
    }
    if item.output_schema is not None:
        validate_schema(item.output_schema)
        if item.output_schema.get("type") == "object":
            tool["output_schema"] = item.output_schema
    return tool


async def _list(session):
    tools = {}
    cursors = set()
    params = None
    for _ in range(_MAX_PAGES):
        page = await session.list_tools(params=params)
        if page.result_type != "complete":
            raise NexusError("Incomplete MCP listing")
        for item in page.tools:
            tool = _project(item)
            if tool["name"] in tools or len(tools) >= _MAX_TOOLS:
                raise NexusError("Duplicate MCP tool name or tool limit exceeded")
            tools[tool["name"]] = (tool, item.output_schema)
        cursor = page.next_cursor
        if cursor is None:
            return tools
        if cursor in cursors or len(cursor) > 4096:
            raise NexusError("Invalid MCP pagination cursor")
        cursors.add(cursor)
        params = types.PaginatedRequestParams(cursor=cursor)
    raise NexusError("MCP page limit exceeded")


def _result(reply, schema):
    if (
        not isinstance(reply, types.CallToolResult)
        or reply.is_error
        or reply.result_type != "complete"
    ):
        raise NexusError("MCP server reported an unsuccessful call")
    if "structured_content" in reply.model_fields_set:
        data = reply.structured_content
        if schema is not None:
            validate_value(schema, data)
        return data
    if schema is not None:
        raise NexusError("MCP structured output is missing")
    return {
        "content": [
            block.model_dump(mode="json", by_alias=True, exclude_unset=True)
            for block in reply.content
        ]
    }


async def _run(source, tool=None, arguments=None):
    secrets = _credentials(source)
    transport = _stdio if source["transport"] == "stdio" else _http
    error = "MCP connection or initialization failed"
    try:
        with _quiet_wire_logs(), anyio.fail_after(source["timeout_seconds"]):
            async with Client(
                transport(source, secrets), cache=None, validate_tool_results=False
            ) as client:
                error = "MCP discovery failed or returned invalid, duplicate or excessive metadata"
                listing = await _list(client.session)
                tools = [entry for entry, _ in listing.values()]
                _check_data(tools, secrets, _MAX_BYTES)
                if tool is None:
                    return tools
                error = "MCP tool changed or disappeared. Refresh the pack before calling it"
                live, schema = listing[tool["name"]]
                # Local effect and description overrides do not change the upstream contract.
                if encode(live) != encode(
                    {**tool, "effect": "unknown", "description": live["description"]}
                ):
                    raise NexusError(error)
                error = (
                    "MCP call failed or returned invalid data. Check the outcome before retrying"
                )
                # The high-level client can relist and retry calls. A raw session
                # sends exactly one tools/call using the listing just checked.
                reply = await client.session.call_tool(live["target"]["name"], arguments)
                result = _result(reply, schema)
                _check_data(result, secrets, RESPONSE_LIMIT)
                return result
    except TimeoutError:
        error = "MCP operation timed out. Check the outcome before retrying"
    except Exception:  # noqa: BLE001 - SDK exception groups can contain secrets
        raise NexusError(error) from None
    raise NexusError(error) from None


async def discover(source: dict) -> list[dict]:
    """Get the full, validated catalog in a fresh MCP session."""
    return await _run(normalize(source))


async def invoke(source: dict, tool: dict, arguments: dict):
    """Revalidate the selected tool and issue a single call in that session."""
    source = normalize(source)
    if not isinstance(tool, dict) or not isinstance(arguments, dict):
        raise NexusError("Invalid MCP tool or arguments")
    try:
        tool = json.loads(encode(tool))
        size(arguments)
        arguments = json.loads(encode(arguments))
        validate_value(tool["input_schema"], arguments)
    except (KeyError, TypeError, ValueError, RecursionError):
        raise NexusError("Invalid MCP tool or arguments") from None
    return await _run(source, tool, arguments)
