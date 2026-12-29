import json
import os
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from nexus_packs.clients import CLIENTS, render
from nexus_packs.errors import NexusError

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {"profile": "local", "name": "nexus-packs", "surface": "compact"}


def test_codex_toml_preserves_paths_and_arguments(tmp_path):
    home = tmp_path / "Sam's project \U00020000"
    executable = str(tmp_path / "toolset" / "nexus-packs")
    text = render("codex", home=home, executable=executable, **DEFAULTS)
    assert tomllib.loads(text) == {
        "mcp_servers": {
            "nexus-packs": {
                "command": executable,
                "args": [
                    "--home",
                    str(home),
                    "serve",
                    "--profile",
                    "local",
                    "--surface",
                    "compact",
                ],
            }
        }
    }
    assert not home.exists()


@pytest.mark.parametrize("client", ["generic", "stdio", "pi", "t3", "claude-desktop", "vscode"])
def test_json_for_named_servers(client, tmp_path, monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", "synthetic-test-value")
    monkeypatch.chdir(tmp_path)
    text = render(client, home=Path("two homes"), profile="team", name="second", surface="direct")
    assert "synthetic-test-value" not in text
    server = {
        "command": "nexus-packs",
        "args": [
            "--home",
            str(tmp_path / "two homes"),
            "serve",
            "--profile",
            "team",
            "--surface",
            "direct",
        ],
    }
    if client == "vscode":
        assert json.loads(text) == {"servers": {"second": {"type": "stdio", **server}}}
    else:
        assert json.loads(text) == {"mcpServers": {"second": server}}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("client", ["codex", "generic"])
def test_windows_paths_remain_literal(client):
    home = Path(r"C:\Users\Sam O'Neil\Nexus Data")
    executable = r"C:\Program Files\Nexus\Scripts\nexus-packs.exe"
    text = render(client, home=home, executable=executable, **DEFAULTS)
    text = text.replace("\n", "\r\n")
    if client == "codex":
        server = tomllib.loads(text)["mcp_servers"]["nexus-packs"]
    else:
        server = json.loads(text)["mcpServers"]["nexus-packs"]
    assert server["command"] == executable
    assert server["args"][1] == str(home)


@pytest.mark.skipif(os.name == "nt", reason="The POSIX client uses sh quoting.")
@pytest.mark.parametrize("client", ["claude", "claude-code"])
def test_claude_code_safely_quotes_posix(tmp_path, client):
    home = tmp_path / 'team\'s $(touch injected); "notes"'
    executable = str(tmp_path / "tool's `touch injected`")
    text = render(client, home=home, executable=executable, **DEFAULTS)
    expected = [
        "mcp",
        "add",
        "--transport",
        "stdio",
        "--scope",
        "local",
        "nexus-packs",
        "--",
        executable,
        "--home",
        str(home),
        "serve",
        "--profile",
        "local",
        "--surface",
        "compact",
    ]
    assert shlex.split(text) == ["claude", *expected]
    # Only a temporary shell function runs. No installed client or account is used.
    result = subprocess.run(
        ["sh", "-c", "claude() { printf '%s\\n' \"$@\"; }\n" + text],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == expected
    assert list(tmp_path.iterdir()) == []


def test_claude_code_quotes_powershell_paths():
    home = Path(r"C:\O'Neil\Data & Tools\$HOME")
    exe = r"C:\Tools\Nexus Packs\Scripts\nexus-packs.exe"
    text = render("claude-code", home=home, executable=exe, **DEFAULTS)
    assert text == (
        "claude mcp add --transport stdio --scope local nexus-packs -- "
        r"'C:\Tools\Nexus Packs\Scripts\nexus-packs.exe' '--home' 'C:\O''Neil\Data & Tools\$HOME' "
        "'serve' '--profile' 'local' '--surface' 'compact'"
    )


@pytest.mark.parametrize("client", CLIENTS)
def test_two_connections_are_independent(client, tmp_path):
    first = render(client, home=tmp_path / "area-a", **DEFAULTS)
    second = render(
        client, home=tmp_path / "area-b", name="instance-b", profile="restricted", surface="direct"
    )
    assert "area-a" in first and "area-b" not in first
    assert "area-b" in second and "area-a" not in second
    assert "instance-b" in second and "restricted" in second
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "override",
    [
        {"client": "unknown"},
        {"name": "a.b"},
        {"name": "../private"},
        {"name": "--help"},
        {"profile": "local\nother"},
        {"surface": "unreviewed"},
        {"executable": ""},
        {"executable": "test\x00"},
        {"home": Path("${ACCESS_TOKEN}")},
        {"client": "t3", "name": "t3-code"},
        {"client": "t3", "name": "t3-code-direct"},
    ],
)
def test_invalid_options_do_not_emit_unsafe_commands(tmp_path, override):
    options = {"client": "codex", "home": tmp_path, **DEFAULTS, **override}
    with pytest.raises(NexusError):
        render(**options)


def test_installer_rejects_existing_directory(tmp_path):
    marker = tmp_path / "existing"
    marker.write_text("keep")
    if os.name == "nt":
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            pytest.skip("PowerShell is unavailable.")
        cmd = [
            shell,
            "-NoProfile",
            "-File",
            str(ROOT / "scripts/install.ps1"),
            "-InstallDir",
            str(tmp_path),
            "-Python",
            sys.executable,
        ]
    else:
        cmd = ["sh", str(ROOT / "scripts/install.sh"), str(tmp_path)]
    result = subprocess.run(
        cmd,
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHON": sys.executable},
    )
    assert result.returncode != 0
    assert "already exists" in result.stderr
    assert list(tmp_path.iterdir()) == [marker]
    assert marker.read_text() == "keep"


def test_connect_cli_leaves_the_home_and_client_config_unchanged(tmp_path):
    home = tmp_path / "O'Neil Data"
    config = tmp_path / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text("[mcp_servers.existing]\ncommand = 'keep'\n")
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "CODEX_HOME": str(config.parent),
        "PYTHONPATH": str(ROOT / "src"),
        "PYTHONUTF8": "1",
    }

    def run(*args):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "nexus_packs", "--home", str(home), *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        return result.stdout

    def snapshot():
        return {
            path: (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
            for path in tmp_path.rglob("*")
        }

    run("init")
    assert (home / "registry.sqlite3").is_file()
    before = snapshot()
    default = json.loads(run("connect", "generic"))["mcpServers"]["nexus-packs"]
    custom = tomllib.loads(run("connect", "codex", "--name", "sandbox", "--surface", "direct"))
    assert snapshot() == before
    assert default["args"] == [
        "--home",
        str(home.resolve()),
        "serve",
        "--profile",
        "local",
        "--surface",
        "compact",
    ]
    assert custom["mcp_servers"]["sandbox"] == {
        "command": default["command"],
        "args": [*default["args"][:-1], "direct"],
    }


@pytest.mark.skipif(os.name == "nt", reason="Applies to pip's POSIX shell launcher.")
def test_installer_refuses_ambiguous_launcher_path_before_writing(tmp_path):
    target = tmp_path / "Team $Lab"
    result = subprocess.run(
        ["sh", str(ROOT / "scripts/install.sh"), str(target)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHON": sys.executable},
    )
    assert result.returncode != 0
    assert "simple installation path" in result.stderr
    assert not target.exists()
