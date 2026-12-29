"""Compile a bounded OpenAPI subset into reviewable, fixed HTTP operations."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import os
import re
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote, unquote, urlsplit

import httpx
import yaml

from nexus_packs.errors import NexusError
from nexus_packs.validation import (
    ENV,
    LOCAL,
    RESPONSE_LIMIT,
    decode,
    digest,
    encode,
    size,
    validate_schema,
    validate_value,
)

_MAX_BYTES = 4 * 1024 * 1024
_URL_LIMIT = 16 * 1024
_METHODS = {"get", "post", "put", "patch", "delete"}
_SCALARS = ("string", "integer", "number", "boolean")
_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.-]+)\}")


def _require(ok: object, message: str = "Invalid or unsupported OpenAPI document") -> None:
    if not ok:
        raise NexusError(message)


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _path(path: str, template: bool = False) -> list[str]:
    _require(
        isinstance(path, str)
        and len(path) <= _URL_LIMIT
        and path.startswith("/")
        and "//" not in path,
        "Unsafe API path",
    )
    names = []
    for part in path.strip("/").split("/"):
        if template and (match := _PLACEHOLDER.fullmatch(part)):
            names.append(match[1])
        else:
            _require(
                part not in {".", ".."} and re.fullmatch(r"[\w.~-]*", part, re.ASCII),
                "Unsafe API path",
            )
    _require(len(set(names)) == len(names), "Repeated path parameter")
    return names


def _url(value: str) -> str:
    message = "Use an HTTPS URL or literal loopback HTTP URL without credentials, query or fragment"
    _require(
        _text(value)
        and len(value) <= _URL_LIMIT
        and re.fullmatch(r"[!-~]+", value)
        and not set("@?#%\\") & set(value),
        message,
    )
    try:
        parts = urlsplit(value)
        _require(parts.hostname and parts.port != 0 and not parts.netloc.endswith(":"), message)
        if parts.scheme == "http":
            _require(ipaddress.ip_address(parts.hostname).is_loopback, message)
        else:
            _require(parts.scheme == "https", message)
        _path(parts.path or "/")
        return str(httpx.URL(value))
    except (ValueError, httpx.InvalidURL):
        raise NexusError(message) from None


def normalize(source: dict) -> dict:
    """Validate configuration without opening files, connecting or reading the environment."""
    message = "Invalid OpenAPI source"
    _require(isinstance(source, dict) and source.get("kind") == "openapi", message)
    _require(source.keys() <= {"kind", "spec", "base_url", "base_url_env", "auth"}, message)
    _require(("base_url" in source) != ("base_url_env" in source), "Set base_url or base_url_env")
    spec = source.get("spec")
    _require(_text(spec) and spec == spec.strip() and not re.search(r"[\x00-\x1f]", spec), message)
    _require(not spec.startswith(("//", "\\")), message)
    if (
        "://" in spec
        or re.match(r"^[A-Za-z][\w+.-]+:", spec)
        and not re.match(r"^[A-Za-z]:[/\\]", spec)
    ):
        spec = _url(spec)
    result = {"kind": "openapi", "spec": spec}
    if "base_url" in source:
        result["base_url"] = _url(source["base_url"]).rstrip("/")
    else:
        env = source["base_url_env"]
        _require(isinstance(env, str) and ENV.fullmatch(env), message)
        result["base_url_env"] = env
    if "auth" in source:
        auth = source["auth"]
        _require(isinstance(auth, dict) and auth.keys() <= {"header", "env", "prefix"}, message)
        header, env, prefix = auth.get("header"), auth.get("env"), auth.get("prefix", "")
        _require(isinstance(env, str) and ENV.fullmatch(env), message)
        _require(
            isinstance(header, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", header), message
        )
        _require(
            header.lower() == "authorization" or header.lower().startswith("x-"),
            "Use Authorization or an X- credential header",
        )
        _require(
            not header.lower().startswith(
                ("x-forwarded", "x-http-method", "x-method-override", "x-original", "x-rewrite")
            ),
            message,
        )
        _require(prefix in ("", "Bearer ", "Token "), message)
        result["auth"] = {"header": header, "env": env, "prefix": prefix}
    return result


def _pairs(entries: list) -> dict:
    result = {}
    for name, value in entries:
        _require(isinstance(name, str) and name not in result, "Invalid or duplicate document key")
        result[name] = value
    return result


class _Loader(yaml.SafeLoader):
    # OpenAPI examples and defaults must remain JSON values, including ISO date strings.
    yaml_implicit_resolvers: ClassVar[dict] = {
        key: [(tag, pattern) for tag, pattern in rules if tag != "tag:yaml.org,2002:timestamp"]
        for key, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def compose_node(self, parent, index):
        _require(not self.check_event(yaml.AliasEvent), "YAML aliases are unsupported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        return _pairs(
            [
                (self.construct_object(k, deep=deep), self.construct_object(v, deep=deep))
                for k, v in node.value
            ]
        )


def _decode(data: bytes, *, spec: bool = False) -> Any:
    try:
        text = data.decode("utf-8-sig")
        if spec and not text.lstrip().startswith(("{", "[")):
            value = yaml.load(text, Loader=_Loader)
        else:
            return decode(text, _MAX_BYTES if spec else RESPONSE_LIMIT)
        size(value, _MAX_BYTES)  # Reject non-JSON YAML types and non-finite numbers.
        return value
    except (ValueError, TypeError, RecursionError, OverflowError, yaml.YAMLError):
        raise NexusError(
            "Invalid OpenAPI JSON or YAML" if spec else "Invalid JSON response"
        ) from None


async def _request(
    method: str,
    url: str,
    *,
    headers=None,
    query=None,
    content=None,
    files=None,
    empty=(),
    spec=False,
) -> bytes:
    try:
        async with (
            asyncio.timeout(20),
            httpx.AsyncClient(
                timeout=10,
                follow_redirects=False,
                trust_env=False,
                headers={"Accept-Encoding": "identity"},
            ) as client,
            client.stream(
                method, url, headers=headers, params=query, content=content, files=files
            ) as response,
        ):
            _require(response.is_success, f"OpenAPI request failed (HTTP {response.status_code})")
            _require(
                response.headers.get("content-encoding", "identity").lower() == "identity",
                "Compressed HTTP responses are unsupported",
            )
            binary = not spec and headers["Accept"] == "application/gzip"
            limit = _MAX_BYTES if spec else RESPONSE_LIMIT
            if binary:
                limit = (RESPONSE_LIMIT - 2) // 4 * 3  # Base64 plus the JSON string quotes.
            data = bytearray()
            async for chunk in response.aiter_raw():
                data.extend(chunk)
                _require(len(data) <= limit, "HTTP response too large")
            if not data:
                _require(response.status_code in (204, 205, *empty), "Empty HTTP response")
                return b""
            if not spec:
                media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if binary:
                    _require(
                        media == "application/gzip" and data.startswith(b"\x1f\x8b"),
                        "Expected a gzip file",
                    )
                else:
                    _require(
                        media == "application/json" or media.endswith("+json"),
                        "Expected an HTTP JSON response",
                    )
            return bytes(data)
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, OSError):
        raise NexusError("OpenAPI request failed") from None


def _local(spec: str) -> bytes:
    try:
        file = Path(spec)
        _require(file.is_file(), "OpenAPI file unavailable")
        with file.open("rb") as stream:
            data = stream.read(_MAX_BYTES + 1)
        _require(len(data) <= _MAX_BYTES, "OpenAPI file too large")
        return data
    except OSError:
        raise NexusError("OpenAPI file unavailable") from None


def _resolve(document: dict) -> tuple[dict, dict]:
    """Resolve local JSON pointers with a shared budget for reference expansion."""
    budget = 8 * _MAX_BYTES
    active = {}
    definitions = {}

    def expand(node, depth=0, descent=0):
        nonlocal budget
        budget -= len(node) if isinstance(node, str) else 64
        _require(depth <= 64 and budget >= 0, "OpenAPI reference cycle or expansion limit")
        if isinstance(node, list):
            return [expand(item, depth + 1, descent) for item in node]
        if not isinstance(node, dict):
            return node
        budget -= sum(map(len, node))
        _require(budget >= 0, "OpenAPI expansion limit")
        _require(
            "$dynamicRef" not in node and "$recursiveRef" not in node,
            "Unsupported OpenAPI reference",
        )
        if "$ref" in node:
            ref = node["$ref"]
            _require(
                _text(ref) and ref.startswith("#/"), "Only local OpenAPI references are supported"
            )
            _require(
                node.keys() <= {"$ref", "summary", "description"}, "Unsupported reference siblings"
            )
            target = document
            for part in unquote(ref[2:], errors="strict").split("/"):
                _require(not re.search(r"~(?![01])", part))
                key = part.replace("~1", "/").replace("~0", "~")
                if isinstance(target, list):
                    _require(
                        re.fullmatch(r"0|[1-9][0-9]*", key) and int(key) < len(target),
                        "Unresolved OpenAPI reference",
                    )
                    target = target[int(key)]
                else:
                    _require(
                        isinstance(target, dict) and key in target, "Unresolved OpenAPI reference"
                    )
                    target = target[key]
            # Only allow recursion through a child value. A standalone alias cycle
            # would revalidate the same instance forever.
            name = "local_" + digest(ref)
            if ref in active:
                _require(
                    ref.startswith("#/components/schemas/") and descent > active[ref],
                    "Invalid OpenAPI reference cycle",
                )
                definitions.setdefault(name, None)
                result = {"$ref": "#/$defs/" + name}
            else:
                active[ref] = descent
                result = expand(target, depth + 1, descent)
                del active[ref]
                _require(isinstance(result, dict))
                if name in definitions and definitions[name] is None:
                    definitions[name] = dict(result)
            for key in node.keys() - {"$ref"}:
                _require(_text(node[key]))
                result[key] = node[key]
            return result
        return {
            key: expand(
                value, depth + 1, descent + (key in ("properties", "items", "additionalProperties"))
            )
            for key, value in node.items()
        }

    return expand(document), definitions


def _schema(schema: dict, legacy: bool, *, output: bool = False) -> dict:
    _require(isinstance(schema, dict), "Expected a JSON schema")
    if not legacy:
        return schema
    result = dict(schema)
    if "properties" in schema:
        fields = schema["properties"]
        excluded = {k for k, v in fields.items() if v.get("writeOnly" if output else "readOnly")}
        result["properties"] = {
            k: False if k in excluded else _schema(v, True, output=output)
            for k, v in fields.items()
        }
        if excluded and "required" in schema:
            result["required"] = [k for k in schema["required"] if k not in excluded]
    for key in ("items", "additionalProperties", "not"):
        if isinstance(schema.get(key), dict):
            result[key] = _schema(schema[key], True, output=output)
    for key in ("allOf", "oneOf", "anyOf"):
        if key in schema:
            result[key] = [_schema(v, True, output=output) for v in schema[key]]
    if "nullable" in result:
        _require(isinstance(result["nullable"], bool) and isinstance(result.get("type"), str))
        if result.pop("nullable"):
            result["type"] = [result["type"], "null"]
    for limit in ("minimum", "maximum"):
        exclusive = "exclusive" + limit.capitalize()
        if exclusive in result:
            _require(isinstance(result[exclusive], bool) and limit in result)
            if result.pop(exclusive):
                result[exclusive] = result.pop(limit)
    return result


def _linked(schema: dict, definitions: dict, legacy: bool, *, output: bool = False) -> dict:
    """Keep recursive references local to this tool's schema and its validation root."""
    if definitions:
        needed = {}

        def visit(node):
            if isinstance(node, list):
                for value in node:
                    visit(value)
            elif isinstance(node, dict):
                if "$ref" in node:
                    name = node["$ref"].removeprefix("#/$defs/")
                    if name not in needed:
                        needed[name] = _schema(definitions[name], legacy, output=output)
                        visit(needed[name])
                for value in node.values():
                    visit(value)

        visit(schema)
        if needed:
            _require("$defs" not in schema, "Conflicting schema definitions")
            schema = {**schema, "$defs": needed}
    validate_schema(schema)
    return schema


def _parameters(items: list) -> dict:
    _require(isinstance(items, list))
    by_key = {}
    for item in items:
        name, location = item["name"], item["in"]
        _require(_text(name) and re.fullmatch(r"[A-Za-z0-9_.$\[\]-]+", name))
        _require(
            location in ("path", "query")
            or (location == "header" and name.lower() == "idempotency-key"),
            "Only path, query and Idempotency-Key parameters are supported",
        )
        _require((name, location) not in by_key, "Duplicate OpenAPI parameter")
        by_key[name, location] = item
    return by_key


def _scalar_schema(schema: dict) -> bool:
    if "type" in schema:
        return schema["type"] in _SCALARS
    variants = schema.get("anyOf") or schema.get("oneOf")
    return bool(variants) and all(_scalar_schema(variant) for variant in variants)


_FILENAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,126}"
_MEDIA = r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,62}/[A-Za-z0-9][A-Za-z0-9.+_-]{0,62}"


def _multipart_schema(schema: dict) -> tuple[dict, list]:
    _require(
        schema.get("type") == "object"
        and schema.get("properties")
        and schema.get("additionalProperties", False) is False,
        "Multipart requires named fields",
    )
    fields, binary = {}, []
    for name, field in schema["properties"].items():
        _require(
            re.fullmatch(r"[A-Za-z0-9_.-]+", name) and field.get("type") in _SCALARS,
            "Unsupported multipart field",
        )
        if field.get("format") != "binary":
            fields[name] = field
            continue
        _require(
            field["type"] == "string" and field.keys() <= {"type", "format", "description", "title"}
        )
        binary.append(name)
        fields[name] = {
            "type": "object",
            "description": field.get("description", "Inline file"),
            "properties": {
                "filename": {"type": "string", "pattern": "^" + _FILENAME + "$"},
                "data": {
                    "type": "string",
                    "contentEncoding": "base64",
                    "description": "Base64 file bytes",
                },
                "content_type": {"type": "string", "pattern": "^" + _MEDIA + "$"},
            },
            "required": ["filename", "data"],
            "additionalProperties": False,
        }
    return {**schema, "properties": fields, "additionalProperties": False}, sorted(binary)


def _inputs(
    item: dict, operation: dict, path_names: list, legacy: bool, definitions: dict
) -> tuple[dict, dict]:
    merged = _parameters(item.get("parameters", [])) | _parameters(operation.get("parameters", []))
    props, required, query, paths = {}, [], [], set()
    options = {}
    for (name, location), param in merged.items():
        _require(name not in props and name != "body", "Ambiguous OpenAPI parameter name")
        _require(
            isinstance(param.get("required", False), bool)
            and isinstance(param.get("explode", True), bool)
        )
        _require(
            "content" not in param
            and not param.get("allowReserved")
            and not param.get("allowEmptyValue")
        )
        is_path = location == "path"
        style = "form" if location == "query" else "simple"
        _require(param.get("style", style) == style, "Unsupported OpenAPI parameter style")
        schema = _schema(param["schema"], legacy)
        if is_path:
            _require(param.get("required") is True, "Path parameters must be required")
            paths.add(name)
        elif location == "header":
            _require(schema.get("type") == "string" and "idempotency_header" not in options)
            options["idempotency_header"] = name
        else:
            query.append(name)
        if location == "query" and schema.get("type") == "array":
            _require(
                param.get("explode", True) is True
                and schema.get("items", {}).get("type") in _SCALARS,
                "Query arrays must use repeated scalar values",
            )
        else:
            _require(_scalar_schema(schema), "Expected a scalar parameter schema")
        if param.get("required"):
            required.append(name)
        if "description" in param:
            _require(isinstance(param["description"], str))
            schema = {**schema, "description": param["description"]}
        props[name] = schema
    _require(paths == set(path_names), "Path template and parameter names differ")
    if "requestBody" in operation:
        body = operation["requestBody"]
        _require(isinstance(body.get("required", False), bool))
        content = body["content"]
        _require(
            set(content) in ({"application/json"}, {"multipart/form-data"}),
            "Unsupported request media type",
        )
        media = next(iter(content))
        _require("encoding" not in content[media], "Custom request encoding is unsupported")
        props["body"] = _schema(content[media]["schema"], legacy)
        if media == "multipart/form-data":
            props["body"], options["multipart"] = _multipart_schema(props["body"])
        if "description" in body:
            _require(isinstance(body["description"], str))
            props["body"] = {**props["body"], "description": body["description"]}
        if body.get("required"):
            required.append("body")
    result = {
        "type": "object",
        "properties": props,
        "required": sorted(required),
        "additionalProperties": False,
    }
    return _linked(result, definitions, legacy), {"query": sorted(query), **options}


def _output(responses: dict, legacy: bool, definitions: dict) -> tuple[dict | None, dict]:
    _require(
        isinstance(responses, dict) and any(not k.startswith("x-") for k in responses),
        "Missing OpenAPI responses",
    )
    schemas, empty, options = [], [], {}
    for code, response in responses.items():
        if code.startswith("x-"):
            continue
        _require(
            re.fullmatch(r"default|[1-5](?:\d\d|XX)", code)
            and isinstance(response["description"], str)
        )
        if not code.startswith("2"):
            continue
        content = response.get("content", {})
        if not content:
            if code.isdigit():
                empty.append(int(code))
            schema = None
        elif set(content) == {"application/gzip"}:
            raw = content["application/gzip"]["schema"]
            _require(raw.get("type") == "string" and raw.get("format") == "binary")
            options["response_media"] = "application/gzip"
            schema = {
                "type": "string",
                "contentEncoding": "base64",
                "contentMediaType": "application/gzip",
                "description": "Base64-encoded gzip bytes",
            }
        else:
            _require(set(content) == {"application/json"}, "Unsupported HTTP response media type")
            schema = content["application/json"].get("schema")
            if schema is not None:
                schema = _linked(
                    _schema(schema, legacy, output=True), definitions, legacy, output=True
                )
        schemas.append(schema)
    if empty:
        options["empty_status"] = sorted(empty)
    consistent = (
        "default" not in responses and schemas and all(schema == schemas[0] for schema in schemas)
    )
    _require("response_media" not in options or consistent, "Ambiguous binary response")
    return (schemas[0] if consistent else None), options


def _operation_name(operation: dict, method: str, path: str) -> str:
    raw = operation.get("operationId", f"{method}_{path}")
    _require(_text(raw), "Invalid OpenAPI operationId")
    if LOCAL.fullmatch(raw):
        return raw
    prefix = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-") or "operation"
    return prefix[:66] + "_" + hashlib.sha256(raw.encode()).hexdigest()[:12]


def _guard_routes(tools: list[dict]) -> None:
    """Prevent a dynamic route from invoking a different, more specific operation."""
    routes = {}
    for tool in tools:
        target = tool["target"]
        node = routes.setdefault(target["method"], {})
        for part in target["path"].strip("/").split("/"):
            node = node.setdefault("*" if part.startswith("{") else part.lower(), {})
        _require(None not in node, "Ambiguous OpenAPI routes")
        node[None] = True

    for tool in tools:
        target = tool["target"]
        if "{" not in target["path"]:
            continue
        matches = [(routes[target["method"]], {})]
        for part in target["path"].strip("/").split("/"):
            following = []
            for node, reserved in matches:
                if part.startswith("{"):
                    for key, child in node.items():
                        if key is not None:
                            rule = reserved if key == "*" else {**reserved, part[1:-1]: key}
                            following.append((child, rule))
                else:
                    following.extend((node[k], reserved) for k in (part.lower(), "*") if k in node)
            matches = following
        blocked = [rule for node, rule in matches if None in node and rule]
        if blocked:
            target["reserved"] = sorted(blocked, key=encode)


def _compile(doc: dict, definitions: dict) -> list[dict]:
    version = doc["openapi"]
    _require(re.fullmatch(r"3\.[01]\.[0-9]+", version), "Expected OpenAPI 3.0 or 3.1")
    _require(_text(doc["info"]["title"]) and _text(doc["info"]["version"]))
    _require(isinstance(doc["paths"], dict) and doc["paths"], "Missing OpenAPI paths")
    if "jsonSchemaDialect" in doc:
        _require(
            doc["jsonSchemaDialect"]
            in (
                "https://json-schema.org/draft/2020-12/schema",
                "https://spec.openapis.org/oas/3.1/dialect/base",
            ),
            "Unsupported OpenAPI schema dialect",
        )
    legacy = version.startswith("3.0.")
    schemes = doc.get("components", {}).get("securitySchemes", {})
    tools, templates = {}, set()
    for path, item in doc["paths"].items():
        if path.startswith("x-"):
            continue
        path_names = _path(path, template=True)
        skeleton = _PLACEHOLDER.sub("{}", path)
        _require(skeleton not in templates, "Ambiguous OpenAPI paths")
        templates.add(skeleton)
        _require(isinstance(item, dict) and item.keys() & _METHODS, "Missing OpenAPI operation")
        common = {k: v for k, v in item.items() if k not in _METHODS}
        _require(
            all(
                k in ("parameters", "servers", "description", "summary") or k.startswith("x-")
                for k in common
            ),
            "Unsupported OpenAPI path field or HTTP method",
        )
        for method in sorted(item.keys() & _METHODS):
            operation = item[method]
            name = _operation_name(operation, method, path)
            _require(name not in tools, "Duplicate OpenAPI operation name")
            description = (
                operation.get("description")
                or operation.get("summary")
                or f"{method.upper()} {path}"
            )
            _require(_text(description) and len(description) <= 16384 and "\0" not in description)
            inputs, request_options = _inputs(item, operation, path_names, legacy, definitions)
            output, response_options = _output(operation["responses"], legacy, definitions)
            security = operation.get("security", doc.get("security", []))
            _require(isinstance(security, list) and all(isinstance(s, dict) for s in security))
            used = {key: schemes[key] for requirement in security for key in requirement}
            contract = [
                version,
                method,
                path,
                doc.get("jsonSchemaDialect"),
                doc.get("servers"),
                security,
                used,
                common,
                operation,
            ]
            target = {
                "method": method.upper(),
                "path": path,
                **request_options,
                **response_options,
                "contract": digest(contract),
            }
            tool = {
                "name": name,
                "description": description,
                "input_schema": inputs,
                "effect": "unknown",
                "target": target,
            }
            if output is not None:
                tool["output_schema"] = output
            tools[name] = tool
    _require(tools, "No OpenAPI operations found")
    result = [tools[name] for name in sorted(tools)]
    _guard_routes(result)
    return result


async def discover(source: dict) -> list[dict]:
    """Fetch only the description. Never consult API credentials or server overrides."""
    spec = normalize(source)["spec"]
    if "://" in spec:
        data = await _request("GET", spec, spec=True)
    else:
        data = await asyncio.to_thread(_local, spec)
    try:
        return _compile(*_resolve(_decode(data, spec=True)))
    except NexusError:
        raise
    except (
        AttributeError,
        IndexError,
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
        OverflowError,
    ):
        raise NexusError("Invalid OpenAPI document") from None


def _scalar(value: Any) -> str:
    _require(isinstance(value, (str, int, float, bool)), "Expected a scalar HTTP parameter")
    return str(value).lower() if isinstance(value, bool) else str(value)


def _segment(value: Any) -> str:
    part = _scalar(value)
    _require(
        part
        and part == part.strip()
        and part not in (".", "..")
        and re.fullmatch(r"[A-Za-z0-9._~ -]+", part),
        "Unsafe API path parameter",
    )
    return quote(part, safe="")


def _multipart(body: dict, binary: list) -> dict:
    """Construct parts from inline values. Never open a path supplied by a caller."""
    _require(body, "Multipart body must contain at least one field")
    files = {}
    for name, value in body.items():
        if name in binary:
            filename = value["filename"]
            media = value.get("content_type", "application/octet-stream")
            _require(
                re.fullmatch(_FILENAME, filename) and re.fullmatch(_MEDIA, media),
                "Invalid multipart filename or media type",
            )
            files[name] = (filename, base64.b64decode(value["data"], validate=True), media)
        else:
            files[name] = (None, _scalar(value))
    return files


async def invoke(source: dict, tool: dict, arguments: dict) -> Any:
    """Run one reviewed operation. Never download a replacement contract during a call."""
    config = normalize(source)
    try:
        size(arguments)
        validate_value(tool["input_schema"], arguments)
        target = tool["target"]
        method = target["method"]
        _require(
            isinstance(method, str) and method.lower() in _METHODS and method == method.upper()
        )
        paths = _path(target["path"], template=True)
        query = target["query"]
        _require(
            isinstance(query, list)
            and len(query) == len(set(query))
            and not (set(paths) | {"body"}) & set(query)
        )
        permitted = set(paths) | set(query) | {"body"}
        idempotency = target.get("idempotency_header")
        if idempotency:
            _require(idempotency.lower() == "idempotency-key" and idempotency not in permitted)
            permitted.add(idempotency)
        _require(arguments.keys() <= permitted)
        path = _PLACEHOLDER.sub(lambda m: _segment(arguments[m[1]]), target["path"])
        for reserved in target.get("reserved", []):
            _require(
                not all(
                    _scalar(arguments[key]).lower() == value for key, value in reserved.items()
                ),
                "Path arguments select a different OpenAPI operation",
            )
        base = config.get("base_url") or _url(os.environ.get(config["base_url_env"], "")).rstrip(
            "/"
        )
        params = []
        budget = _URL_LIMIT - len(base) - len(path)
        for key in query:
            if key not in arguments:
                continue
            values = arguments[key] if isinstance(arguments[key], list) else [arguments[key]]
            _require(values, "Empty query arrays are unsupported")
            for value in values:
                text = _scalar(value)
                budget -= len(key) + len(text) + 2
                _require(budget >= 0, "HTTP URL too long")
                params.append((key, text))
        encoded = httpx.QueryParams(params)
        _require(
            len(base + path) + bool(params) + len(str(encoded)) <= _URL_LIMIT, "HTTP URL too long"
        )
        accept = target.get("response_media", "application/json")
        _require(accept in ("application/json", "application/gzip"))
        headers = {"Accept": accept}
        if idempotency and idempotency in arguments:
            key = arguments[idempotency]
            _require(re.fullmatch(r"[!-~]{1,255}", key), "Invalid idempotency header")
            headers[idempotency] = key
        content = files = None
        if "body" in arguments:
            if "multipart" in target:
                files = _multipart(arguments["body"], target["multipart"])
            else:
                headers["Content-Type"] = "application/json"
                content = encode(arguments["body"]).encode()
        secret = None
        if auth := config.get("auth"):
            secret = os.environ.get(auth["env"])
            _require(
                secret
                and len(secret) <= 8192
                and secret == secret.strip()
                and re.fullmatch(r"[ -~]+", secret),
                "Missing or invalid OpenAPI credential",
            )
            headers[auth["header"]] = auth["prefix"] + secret
        data = await _request(
            method,
            base + path,
            headers=headers,
            query=encoded,
            content=content,
            files=files,
            empty=target.get("empty_status", ()),
        )
        if not data:
            return None
        result = (
            base64.b64encode(data).decode("ascii")
            if accept == "application/gzip"
            else _decode(data)
        )
        if secret and (secret.encode() in data or encode(secret)[1:-1] in encode(result)):
            raise NexusError("Service response contained the API credential")
        return result
    except NexusError:
        raise
    except (
        AttributeError,
        IndexError,
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
        OverflowError,
    ):
        raise NexusError("Invalid OpenAPI operation or arguments") from None
