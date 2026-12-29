"""Bounded JSON and local-only schemas for untrusted model inputs."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from hashlib import sha256
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry

from .errors import NexusError

REQUEST_LIMIT = 256 * 1024
RESPONSE_LIMIT = 1024 * 1024
MANIFEST_LIMIT = 32 * 1024 * 1024
NAME = re.compile(r"[a-z][a-z0-9-]{0,47}")
LOCAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,78}")
ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
EFFECTS = ("read", "write", "destructive", "admin", "utility")


def slug(value: str) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise NexusError("Use a lowercase name with at most 48 letters, digits and hyphens.")
    return value


def parts(name: str) -> tuple[str, str]:
    if not isinstance(name, str):
        raise NexusError("Expected a qualified tool name.")
    pack, _, operation = name.partition(".")
    if not LOCAL.fullmatch(operation):
        raise NexusError("Expected a qualified tool name such as demo.stats.")
    return slug(pack), operation


def encode(data: Any) -> str:
    try:
        return json.dumps(
            data, separators=(",", ":"), ensure_ascii=False, sort_keys=True, allow_nan=False
        )
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise NexusError("Expected a finite JSON value.") from None


def size(data: Any, limit: int = REQUEST_LIMIT) -> int:
    try:
        length = len(encode(data).encode())
    except UnicodeError:
        raise NexusError("Invalid Unicode.") from None
    if length > limit:
        raise NexusError(f"JSON exceeds the {limit}-byte limit.")
    return length


def digest(data: Any) -> str:
    return sha256(encode(data).encode()).hexdigest()


def _pairs(items: list[tuple]) -> dict:
    obj = dict(items)
    if len(obj) != len(items):
        raise NexusError("Duplicate JSON key.")
    return obj


def decode(text: str | bytes, limit: int = MANIFEST_LIMIT) -> Any:
    if len(text) > limit:
        raise NexusError("JSON input is too large.")
    try:
        obj = json.loads(text, object_pairs_hook=_pairs)
        size(obj, limit)
        return obj
    except NexusError:
        raise
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise NexusError("Invalid JSON.") from None


def _check_refs(node: Any, root: dict, depth: int = 0) -> None:
    if depth > 64:
        raise NexusError("Schema nesting exceeds 64 levels.")
    if isinstance(node, dict):
        for key, item in node.items():
            if key in ("$ref", "$dynamicRef", "$recursiveRef") and isinstance(item, str):
                if not item.startswith("#/") and item != "#":
                    raise NexusError("Only local JSON pointer references are supported.")
                current = root
                for part in item.split("/")[1:]:
                    part = part.replace("~1", "/").replace("~0", "~")
                    try:
                        current = current[int(part)] if isinstance(current, list) else current[part]
                    except (ValueError, TypeError, IndexError, KeyError):
                        raise NexusError("Unresolved local schema reference.") from None
            _check_refs(item, root, depth + 1)
    elif isinstance(node, list):
        for item in node:
            _check_refs(item, root, depth + 1)


@lru_cache(maxsize=512)
def _validator(serialized: str) -> Draft202012Validator:
    schema = json.loads(serialized)
    _check_refs(schema, schema)
    try:
        Draft202012Validator.check_schema(schema)
        return Draft202012Validator(schema, registry=Registry())
    except Exception:  # noqa: BLE001 - Validation extensions can raise provider-specific errors.
        raise NexusError("Invalid JSON Schema.") from None


def validate_schema(schema: dict) -> None:
    if not isinstance(schema, dict):
        raise NexusError("A schema must be a JSON object.")
    size(schema)
    _validator(encode(schema))


def validate_value(schema: dict, value: Any) -> None:
    validate_schema(schema)
    try:
        valid = _validator(encode(schema)).is_valid(value)
    except Exception:  # noqa: BLE001 - Validation extensions can raise provider-specific errors.
        valid = False
    if not valid:
        raise NexusError("Value does not match the tool schema.")
