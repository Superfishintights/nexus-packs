"""Operator-only package lifecycle. These functions are never exposed as MCP tools."""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from . import __version__
from .diff import details
from .errors import NexusError
from .improve import Learner
from .packs import changes, discover, providers, read_file, source_only
from .registry import Registry
from .validation import MANIFEST_LIMIT, digest, encode, slug


async def install(store: Registry, sources: list[str], *, trust: bool):
    """Resolve every source before committing any. Discovery can run trusted provider code."""
    if not sources:
        raise NexusError("Choose at least one package source.")
    # Fail before launching any program when the home has not been initialized.
    store.profiles()
    documents = [await discover(source, trust=trust) for source in sources]
    with store.transaction(write=True) as db:
        installed = [store._install(db, doc, None) for doc in documents]
    return installed[0] if len(installed) == 1 else {"packages": installed}


async def update(
    store: Registry,
    selected: list[str],
    *,
    replacement: str | None = None,
    trust=False,
    apply=False,
    expected=None,
):
    if len(selected) != 1 and (replacement or expected):
        raise NexusError("Select exactly one package with --manifest or --expect.")
    plans = []
    for name in selected:
        rev, current = store.current(name)
        spec = replacement if replacement else source_only(current)
        if not replacement and current["source"] == {"kind": "native", "provider": "demo"}:
            spec = "demo"
        candidate = await discover(spec, trust=trust)
        if candidate["name"] != name:
            raise NexusError("Replacement must have the installed package name.")
        pin = digest(candidate)
        if expected is not None and pin != expected:
            raise NexusError("The proposed package changed after review.")
        delta = changes(current, candidate)
        summary = {
            "name": name,
            "previous_revision": rev,
            "candidate": pin,
            "version": candidate["version"],
            "previous_version": current["version"],
            "details": details(current, candidate),
            **delta,
        }
        plans.append((summary, candidate))
    if apply:
        # Discovery never holds a database lock. Compare every prior revision
        # inside one transaction so a failed update cannot publish half a set.
        with store.transaction(write=True) as db:
            for summary, candidate in plans:
                info = store._install(db, candidate, summary["previous_revision"])
                summary["revision"] = info["revision"]
    return {"applied": apply, "packages": [summary for summary, _ in plans]}


async def apply_lock(store: Registry, path: Path, *, trust=False, accept_grants=False):
    if not trust:
        raise NexusError("Inspect all package sources, then pass --trust.")
    bundle = read_file(path)
    if (
        set(bundle) != {"format", "packages", "profiles", "reviews", "descriptions"}
        or type(bundle["format"]) is not int
        or bundle["format"] != 1
        or not isinstance(bundle["packages"], list)
        or not all(isinstance(bundle[k], dict) for k in ("profiles", "reviews", "descriptions"))
    ):
        raise NexusError("Invalid environment lock.")
    if store.packages() or [profile["name"] for profile in store.profiles()] != ["local"]:
        raise NexusError("Use a fresh home created with init --empty.")
    for profile, config in bundle["profiles"].items():
        slug(profile)
        if (
            not isinstance(config, dict)
            or set(config) != {"improve", "threshold", "grants"}
            or not isinstance(config["grants"], dict)
        ):
            raise NexusError("Invalid profile in lock.")
    docs = []
    for package in bundle["packages"]:
        if (
            not isinstance(package, dict)
            or set(package) != {"definition", "lock"}
            or not isinstance(package["definition"], dict)
        ):
            raise NexusError("Expected a locked source definition.")
        doc = await discover(package["definition"], base=path.resolve().parent, trust=True)
        docs.append(doc)
    store.restore(bundle, docs, accept_grants=accept_grants)
    return {"installed": len(docs), "accepted_grants": accept_grants}


def doctor(store: Registry, profile: str) -> dict:
    """Check local requirements without executing any upstream program or request."""
    view = store.view(profile)
    issues = []
    with store.transaction() as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            issues.append("Registry integrity check failed.")
    available = providers()
    installed = store.packages()
    for package in installed:
        name = package["name"]
        _, doc = store.current(name)
        source = doc["source"]
        if source["kind"] == "native" and available.get(name) not in ("bundled", doc["version"]):
            issues.append(f"{name}: matching native provider is missing or ambiguous.")
        executable = source.get("command") or source.get("executable")
        if executable and not shutil.which(executable):
            issues.append(f"{name}: executable unavailable.")
        variables = [
            *source.get("env", {}).values(),
            source.get("bearer_token_env"),
            source.get("base_url_env"),
            source.get("cloud_run_id_token_env"),
            source.get("auth", {}).get("env"),
        ]
        if any(key and not os.environ.get(key) for key in variables):
            issues.append(f"{name}: required environment variable is unset.")
        spec = source.get("spec")
        if spec and "://" not in spec and not Path(spec).is_file():
            issues.append(f"{name}: local specification is missing for refresh.")
    if view.mode != "off":
        try:
            learner = Learner(store.home / "outcomes.sqlite3")
            learner.report(profile)
        except (OSError, sqlite3.Error, ValueError, KeyError):
            issues.append("Learning database unavailable. Ordinary grants remain usable.")
    return {
        "ok": not issues,
        "issues": issues,
        "version": __version__,
        "python": ".".join(map(str, sys.version_info[:3])),
        "profile": profile,
        "packages": len(installed),
        "granted_tools": len(view.operations),
        "improve": view.mode,
        "checked": "Local registry and prerequisites only.",
    }


def export_bundle(store: Registry, destination: Path) -> dict:
    """Build a movable, private directory with local API specs and no runtime history."""
    bundle = store.export()
    destination = destination.expanduser().absolute()
    if destination.exists() or not destination.parent.is_dir():
        raise NexusError("Choose a new bundle directory under an existing parent.")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".pack-export-") as scratch:
        root = Path(scratch) / "bundle"
        root.mkdir(mode=0o700)
        count = 0
        for item in bundle["packages"]:
            definition = item["definition"]
            source = definition["source"]
            if source["kind"] != "openapi" or "://" in source["spec"]:
                continue
            path = Path(source["spec"])
            if not path.is_file():
                raise NexusError("The local OpenAPI document is unavailable.")
            with path.open("rb") as handle:
                blob = handle.read(MANIFEST_LIMIT + 1)
            if len(blob) > MANIFEST_LIMIT:
                raise NexusError("The local specification is too large.")
            suffix = ".json" if path.suffix.lower() == ".json" else ".yaml"
            relative = "specs/" + definition["name"] + suffix
            (root / "specs").mkdir(exist_ok=True)
            (root / relative).write_bytes(blob)
            source["spec"] = relative
            count += 1
        (root / "nexus-lock.json").write_text(encode(bundle) + "\n", encoding="utf-8")
        if destination.exists():
            raise NexusError("The selected bundle directory already exists.")
        root.rename(destination)
    return {
        "created": True,
        "specifications": count,
        "lock": "nexus-lock.json",
        "notice": "Keep this configuration private. Inspect manifests, paths and API specs before sharing.",
    }
