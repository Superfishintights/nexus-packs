"""Render reviewable MCP launch settings without reading or editing client files."""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path, PureWindowsPath

from .errors import NexusError
from .validation import slug

CLIENTS = (
    "codex",
    "claude",
    "claude-code",
    "claude-desktop",
    "vscode",
    "pi",
    "t3",
    "generic",
    "stdio",
)


def _powershell_literal(value: str) -> str:
    # PowerShell also treats typographic single quotes as string delimiters.
    if any(ch in value for ch in "\u2018\u2019\u201a\u201b"):
        raise NexusError("Use a path without typographic quotes for PowerShell.")
    return "'" + value.replace("'", "''") + "'"


def render(
    client: str,
    *,
    home: Path,
    profile: str,
    name: str,
    surface: str,
    executable: str = "nexus-packs",
) -> str:
    """Return a single config fragment or Claude Code registration command."""
    if client not in CLIENTS:
        raise NexusError("Unknown client.")
    if surface not in ("compact", "direct"):
        raise NexusError("Choose compact or direct.")
    slug(profile)
    slug(name)
    if client == "t3" and name in ("t3-code", "t3-code-direct"):
        raise NexusError("This server name is reserved by T3 Code.")

    # GUI apps and editor sessions may start the server in a different directory.
    if not PureWindowsPath(home).is_absolute():
        home = home.expanduser().absolute()
    directory = str(home)
    for path in (executable, directory):
        if not path.strip() or not path.isprintable() or "${" in path:
            raise NexusError("Use a printable path without variable substitutions.")

    args = ["--home", directory, "serve", "--profile", profile, "--surface", surface]
    if client == "codex":
        # JSON string and array syntax is also valid TOML for these printable strings.
        command = json.dumps(executable, ensure_ascii=False)
        arguments = json.dumps(args, ensure_ascii=False)
        return f"[mcp_servers.{name}]\ncommand = {command}\nargs = {arguments}"
    if client in ("claude", "claude-code"):
        prefix = f"claude mcp add --transport stdio --scope local {name} -- "
        if os.name == "nt" or PureWindowsPath(directory).is_absolute():
            return prefix + " ".join(_powershell_literal(arg) for arg in [executable, *args])
        return prefix + shlex.join([executable, *args])

    server = {"command": executable, "args": args}
    if client == "vscode":
        config = {"servers": {name: {"type": "stdio", **server}}}
    else:
        config = {"mcpServers": {name: server}}
    return json.dumps(config, indent=2, ensure_ascii=False)
