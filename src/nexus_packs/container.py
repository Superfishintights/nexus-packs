"""Start a single stateless HTTP process. Never download a package at startup."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .admin import apply_lock
from .errors import NexusError
from .registry import Registry
from .server import serve


async def start():
    lock = os.environ.get("NEXUS_PACKS_LOCK")
    try:
        port = int(os.getenv("PORT", "8080"))
    except ValueError:
        raise NexusError("PORT must be an integer.") from None
    hosts = os.getenv("NEXUS_PACKS_ALLOWED_HOSTS", "localhost:8080,127.0.0.1:8080")
    credentials = os.getenv("NEXUS_PACKS_BINDINGS", "local=NEXUS_PACKS_TOKEN")
    with TemporaryDirectory() as scratch:
        if lock:
            if os.environ.get("NEXUS_PACKS_TRUST_LOCK") != "yes":
                raise NexusError("Inspect the lock and explicitly set NEXUS_PACKS_TRUST_LOCK=yes.")
            # No shared mutable SQLite state between ephemeral service replicas.
            registry = Registry(Path(scratch) / "instance")
            registry.initialize(empty=True)
            await apply_lock(registry, Path(lock), trust=True, accept_grants=True)
        else:
            registry = Registry(Path(os.getenv("NEXUS_PACKS_HOME", "/data")))
            if not registry.path.exists():
                registry.initialize()
        await serve(
            registry,
            transport="http",
            profile="local",
            client_id="http",
            surface=os.getenv("NEXUS_PACKS_SURFACE", "compact"),
            host="0.0.0.0",
            port=port,
            credentials=credentials.split(","),
            allowed_hosts=hosts.split(","),
        )


def main():
    try:
        asyncio.run(start())
    except NexusError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception:  # noqa: BLE001 - Do not print upstream errors to shared service logs.
        print(
            "Startup failed. Check local permissions, dependencies and configuration.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
