"""Discover packages and compare immutable snapshots. No access is granted here."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from . import demo
from .errors import NexusError
from .validation import EFFECTS, LOCAL, MANIFEST_LIMIT, decode, digest, size, slug, validate_schema

ADAPTERS = {"openapi": "openapi", "mcp": "mcp", "cli": "cli_tool"}
MAX_TOOLS = 20000
LIBRARY = Path(__file__).resolve().parent / "library"
STARTERS = ("github", "n8n", "ruff")


def library(name: str | None = None):
    """Inspect built-in sources without importing a third-party extension."""
    if name:
        if name == "demo":
            return demo.describe()
        if name not in STARTERS:
            raise NexusError("Unknown built-in package. Run catalog to list them.")
        return read_file(LIBRARY / (name + ".json"))
    return [
        {
            "name": spec["name"],
            "description": spec["description"],
            "version": spec["version"],
            "kind": spec["source"]["kind"],
        }
        for spec in (library(key) for key in ("demo", *STARTERS))
    ]


def adapter(kind: str):
    if kind not in ADAPTERS:
        raise NexusError("Expected an openapi, mcp, cli or native source.")
    return import_module(f".adapters.{ADAPTERS[kind]}", package=__package__)


def providers() -> dict[str, str]:
    result = {"demo": "bundled"}
    for entry in entry_points(group="nexus_packs.providers"):
        if entry.name in result:
            result[entry.name] = "conflict"
        elif LOCAL.fullmatch(entry.name):
            result[entry.name] = entry.dist.version if entry.dist else "installed"
    return result


@lru_cache(maxsize=128)
def _native(name: str):
    if name == "demo":
        return demo
    matches = list(entry_points(group="nexus_packs.providers", name=name))
    if len(matches) != 1:
        raise NexusError("Expected one installed native provider. Check available providers.")
    try:
        return matches[0].load()
    except Exception:  # noqa: BLE001 - An independently installed provider can raise any exception.
        raise NexusError("Could not load the installed provider.") from None


def native_manifest(name: str) -> dict:
    slug(name)
    try:
        raw = _native(name).describe()
    except NexusError:
        raise
    except Exception:  # noqa: BLE001 - An independently installed provider can raise any exception.
        raise NexusError("Native provider could not describe its tools.") from None
    if (
        not isinstance(raw, dict)
        or raw.get("name") != name
        or raw.get("source") != {"kind": "native", "provider": name}
    ):
        raise NexusError("The installed provider identity does not match the manifest.")
    return validate_manifest(raw)


def _description(value, limit=16384) -> str:
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise NexusError("Expected a bounded plain text description.")
    return value


def validate_manifest(raw: dict) -> dict:
    if not isinstance(raw, dict) or set(raw) != {
        "format",
        "name",
        "version",
        "description",
        "source",
        "tools",
    }:
        raise NexusError("Invalid package manifest fields.")
    if type(raw["format"]) is not int or raw["format"] != 1:
        raise NexusError("Unsupported manifest format.")
    name = slug(raw["name"])
    if name == "recipes":
        raise NexusError("The recipes namespace is reserved.")
    try:
        if not isinstance(raw["version"], str) or len(raw["version"]) > 64:
            raise InvalidVersion
        Version(raw["version"])
    except InvalidVersion:
        raise NexusError("Use a package version such as 1.0.0.") from None
    _description(raw["description"])
    source = raw["source"]
    if not isinstance(source, dict) or not isinstance(source.get("kind"), str):
        raise NexusError("A source kind is required.")
    kind = source["kind"]
    if name == "demo" and kind != "native":
        raise NexusError("The demo namespace is reserved for the offline examples.")
    if kind == "native":
        if source != {"kind": "native", "provider": name}:
            raise NexusError("Invalid native source.")
    else:
        source = adapter(kind).normalize(source)
    items = raw["tools"]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_TOOLS:
        raise NexusError("Refusing an empty or overlarge tool catalogue.")
    keys = {"name", "description", "input_schema", "effect", "target"}
    names = set()
    for tool in items:
        if not isinstance(tool, dict) or set(tool) - {"output_schema"} != keys:
            raise NexusError("Invalid tool descriptor fields.")
        op = tool["name"]
        if not isinstance(op, str) or not LOCAL.fullmatch(op) or op in names:
            raise NexusError("Invalid or duplicate tool name.")
        names.add(op)
        _description(tool["description"])
        if not isinstance(tool["target"], dict):
            raise NexusError("Expected a provider target.")
        if kind == "native":
            if tool["target"] != {"name": op} or tool["effect"] not in (*EFFECTS, "unknown"):
                raise NexusError("Invalid native tool contract.")
        elif tool["effect"] != "unknown":
            raise NexusError("Discovered operations require local review.")
        validate_schema(tool["input_schema"])
        if tool["input_schema"].get("type", "object") != "object":
            raise NexusError("Tool input must be an object.")
        if "output_schema" in tool:
            validate_schema(tool["output_schema"])
    result = {**raw, "source": source, "tools": sorted(items, key=lambda t: t["name"])}
    size(result, MANIFEST_LIMIT)
    return result


def read_file(path: Path) -> dict:
    try:
        with path.open("rb") as file:
            raw = file.read(MANIFEST_LIMIT + 1)
    except OSError:
        raise NexusError("Cannot open the configuration file.") from None
    data = decode(raw)
    if not isinstance(data, dict):
        raise NexusError("Expected a JSON object.")
    return data


def definition(data: dict, base: Path) -> dict:
    """Read only source metadata. Tool contracts can never be supplied by a client."""
    if not isinstance(data, dict) or set(data) != {
        "format",
        "name",
        "description",
        "version",
        "source",
    }:
        raise NexusError("A source manifest needs format, name, description, version and source.")
    data = deepcopy(data)
    source = data["source"]
    if not isinstance(source, dict) or not isinstance(source.get("kind"), str):
        raise NexusError("Missing source kind.")
    if source["kind"] == "openapi":
        path = source.get("spec")
        if isinstance(path, str) and not re.match(r"^[a-z]+://", path, re.IGNORECASE):
            source["spec"] = str((base / path).resolve())
    # Check the identity before starting a trusted executable or fetching a spec.
    validate_manifest(
        {
            **data,
            "tools": [
                {
                    "name": "probe",
                    "description": "",
                    "input_schema": {},
                    "effect": "unknown",
                    "target": {"name": "probe"},
                }
            ],
        }
    )
    return data


def source_only(manifest: dict) -> dict:
    return {key: value for key, value in manifest.items() if key != "tools"}


async def discover(spec: str | dict, *, trust: bool, base: Path | None = None) -> dict:
    """Resolve installed providers or a local JSON definition. Never download executable code."""
    if spec in ("demo", "native:demo"):
        return native_manifest("demo")
    if not trust:
        raise NexusError("Inspect the package and its source first, then pass --trust.")
    if isinstance(spec, str):
        if spec in STARTERS:
            spec = str(LIBRARY / (spec + ".json"))
        if spec.startswith("native:"):
            return native_manifest(spec[7:])
        file = Path(spec).expanduser().resolve()
        spec, base = read_file(file), file.parent
    raw = definition(spec, base or Path.cwd())
    source = raw["source"]
    kind = source["kind"]
    if kind == "native":
        return native_manifest(raw["name"])
    module = adapter(kind)
    clean = module.normalize(source)
    try:
        tools = await module.discover(clean)
    except NexusError:
        raise
    except Exception:  # noqa: BLE001 - An independently installed provider can raise any exception.
        raise NexusError(
            "Provider discovery failed. Check its installation and configuration."
        ) from None
    return validate_manifest({**raw, "source": clean, "tools": tools})


def fingerprints(manifest: dict) -> dict[str, str]:
    """Bind permission to the operation and runtime destination, independent of pack notes."""
    binding = dict(manifest["source"])
    if binding["kind"] == "openapi":
        # A move of the specification file alone has no effect on a reviewed API route.
        binding.pop("spec", None)
    elif binding["kind"] == "native":
        binding["version"] = manifest["version"]
    source_id = digest(binding)
    return {tool["name"]: digest([source_id, tool]) for tool in manifest["tools"]}


def changes(old: dict | None, new: dict | None) -> dict:
    before = fingerprints(old) if old else {}
    after = fingerprints(new) if new else {}
    overlap = before.keys() & after.keys()
    changed = sorted(name for name in overlap if before[name] != after[name])
    return {
        "added": sorted(after.keys() - before.keys()),
        "changed": changed,
        "removed": sorted(before.keys() - after.keys()),
        "unchanged": len(overlap) - len(changed),
        "different": old != new,
    }


@dataclass(frozen=True)
class Operation:
    manifest: dict
    tool: dict
    fingerprint: str
    effect: str
    composable: bool = False
    description: str | None = None

    @property
    def name(self) -> str:
        return self.manifest["name"] + "." + self.tool["name"]

    def public(self) -> dict:
        result = {
            "name": self.name,
            "description": self.description or self.tool["description"] or self.name,
            "input_schema": self.tool["input_schema"],
            "effect": self.effect,
            "fingerprint": self.fingerprint,
            "composable": self.composable,
        }
        if "output_schema" in self.tool:
            result["output_schema"] = self.tool["output_schema"]
        return result

    async def call(self, arguments: dict) -> Any:
        source = self.manifest["source"]
        if source["kind"] == "native":
            name = self.manifest["name"]
            if native_manifest(name) != self.manifest:
                raise NexusError("Native package changed. Review the update first.")
            return await _native(name).invoke(self.tool["name"], arguments)
        return await adapter(source["kind"]).invoke(source, self.tool, arguments)
