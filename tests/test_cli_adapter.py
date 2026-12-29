"""Use a disposable program whose metadata can change without replacing its executable."""

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from nexus_packs.adapters import cli_tool
from nexus_packs.errors import NexusError

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "cli"

PROGRAM = r"""
import json, os, pathlib, sys, time
root = pathlib.Path(__file__).parent
info = json.loads((root / 'state.json').read_text())
args = sys.argv[1:]
if args[:1] == ['--fixed']:
    args.pop(0)
if args in (['--version'], ['version']):
    print(info['version'])
elif args == ['--spec']:
    print(json.dumps(info['spec']))
elif args and args[-1] == '--help':
    if 'DECLARED' in os.environ:
        sys.exit(15)
    print(info['help'][' '.join(args[:-1])])
else:
    (root / 'called').write_text('called')
    mode = info.get('mode')
    if mode == 'timeout':
        time.sleep(20)
    elif mode == 'excess':
        sys.stderr.write('x' * (1024 * 1024 + 1))
    elif mode == 'error':
        sys.stderr.write('private diagnostic')
        sys.exit(4)
    elif mode == 'echo':
        print(os.environ['DECLARED'])
    elif mode == 'invalid':
        print('NaN')
    else:
        print(json.dumps({'args': args, 'declared': 'DECLARED' in os.environ,
                          'inherited': 'UNDECLARED' in os.environ,
                          'temporary': os.path.samefile(os.getcwd(), os.environ['HOME'])}))
"""


@pytest.fixture
def cli(tmp_path):
    script = tmp_path / "demo.py"
    script.write_text(PROGRAM)
    state = {
        "version": "demo 1.0",
        "help": {
            "": "Usage: demo [OPTIONS] COMMAND\nCommands:\n  old  Old command\n  list  Inspect\n",
            "old": "Usage: demo old [OPTIONS]\nOptions:\n  --all  Every item\n",
            "list": (
                "Usage: demo list [OPTIONS]\nOptions:\n"
                "  -v, --verbose  Show details\n  --label <NAME>  Label\n  --limit COUNT\n"
                "  --password VALUE\n  --maybe[=<TEXT>]\n  --help\n  -q\n"
                "Examples:\n  --ignored\n"
            ),
        },
        "spec": {
            "schema": 1,
            "commands": [
                {
                    "path": ["show", "item"],
                    "description": "Show one item",
                    "options": {
                        "--count": {"type": "integer", "required": True},
                        "--verbose": {"type": "boolean"},
                    },
                    "positionals": ["name"],
                    "output": "json",
                }
            ],
        },
    }

    def save():
        (tmp_path / "state.json").write_text(json.dumps(state))

    save()
    return {"kind": "cli", "executable": sys.executable, "args": [str(script)]}, state, save


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "other"},
        {"executable": "./demo"},
        {"executable": "some command"},
        {"args": "--version"},
        {"args": ["--api-key"]},
        {"args": ["--token=x"]},
        {"version_args": []},
        {"spec_args": []},
        {"timeout": True},
        {"timeout": 0},
        {"env": {"VAR": "literal value"}},
        {"env": {"PATH": "HOST_PATH"}},
        {"env": {"SystemRoot": "HOST_PATH"}},
        {"include": {"-cmd": []}},
        {"include": {"list": ["--password"]}},
        {"include": {"bad  spacing": []}},
        {"include": {"list": ["--ok", "--ok"]}},
        {"shell": True},
    ],
)
def test_reject_unsafe_sources(extra):
    with pytest.raises(NexusError):
        cli_tool.normalize({"kind": "cli", "executable": "demo", **extra})


def test_normalize_performs_no_io(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda *a, **kw: pytest.fail("no file lookup"))
    source = cli_tool.normalize({"kind": "cli", "executable": "demo", "env": {"X": "MISSING"}})
    assert cli_tool.normalize(source) == source
    assert source["version_args"] == ["--version"]


async def test_help_diff_and_approval_expiry(cli, tmp_path):
    source, state, save = cli
    before = {t["name"]: t for t in await cli_tool.discover(source)}
    assert set(before) == {"old", "list"}
    assert not (tmp_path / "called").exists()
    tool = before["list"]
    assert tool["effect"] == "unknown"
    assert set(tool["input_schema"]["properties"]) == {"label", "verbose", "limit"}
    assert tool["target"]["skipped_flags"] == ["--maybe", "--password"]
    state["help"]["list"] = state["help"]["list"].replace("--limit COUNT", "--limit")
    save()
    with pytest.raises(NexusError, match="changed"):
        await cli_tool.invoke(source, tool, {})
    assert not (tmp_path / "called").exists()
    state["version"] = "demo 2.0"
    state["help"][""] = "Usage: demo COMMAND\nCommands:\n  new  New command\n  list  Inspect"
    state["help"]["new"] = "Usage: demo new [OPTIONS]\nOptions:\n  --all"
    save()
    after = {t["name"]: t for t in await cli_tool.discover(source)}
    assert set(after) - set(before) == {"new"}
    assert set(before) - set(after) == {"old"}
    assert after["list"]["input_schema"]["properties"]["limit"]["type"] == "boolean"
    assert after["list"]["target"]["version"] == "demo 2.0"


async def test_literal_arguments_selection_and_minimal_environment(cli, monkeypatch, tmp_path):
    source, state, save = cli
    del state["help"]["old"]  # A probe of the excluded command would fail.
    save()
    monkeypatch.setenv("PUBLIC_SETTING", "unit-test-setting")
    monkeypatch.setenv("UNDECLARED", "other-setting")
    source.update(
        args=[*source["args"], "--fixed"],
        version_args=["version"],
        env={"DECLARED": "PUBLIC_SETTING"},
        include={"list": ["--label", "--verbose"]},
    )
    (tool,) = await cli_tool.discover(source)
    assert "unit-test-setting" not in json.dumps(tool)
    for arguments in (
        {"extra": True},
        {"limit": "1"},
        {"label": "--bad"},
        {"label": "@file"},
        {"label": "a\nb"},
        {"label": ""},
        {"verbose": "false"},
    ):
        with pytest.raises(NexusError):
            await cli_tool.invoke(source, tool, arguments)
    assert not (tmp_path / "called").exists()
    label = 'one; $(echo hello) "two"'
    result = json.loads(await cli_tool.invoke(source, tool, {"label": label, "verbose": True}))
    assert result == {
        "args": ["list", "--label", label, "--verbose"],
        "declared": True,
        "inherited": False,
        "temporary": True,
    }
    assert json.loads(await cli_tool.invoke(source, tool, {"verbose": False}))["args"] == ["list"]
    monkeypatch.delenv("PUBLIC_SETTING")
    with pytest.raises(NexusError, match="environment variable"):
        await cli_tool.invoke(source, tool, {})


async def test_nested_help_and_required_operands(cli):
    source, state, save = cli
    state["help"] = {
        "": "Usage: demo COMMAND\nSubcommands:\n  data  Data tools\n  help  Help",
        "data": "Usage: demo data <COMMAND>\nCommands:\n  read  Inspect\n  put  Write",
        "data read": "Usage: demo data read [OPTIONS]\nFile selection:\n      --include <GLOB>",
        "data put": "Usage: demo data put <FILE>",
    }
    save()
    (tool,) = await cli_tool.discover(source)
    assert tool["name"] == "data.read"
    assert tool["target"]["command"] == ["data", "read"]
    assert list(tool["input_schema"]["properties"]) == ["include"]


async def test_structured_spec_typed_values_and_drift(cli, tmp_path):
    source, state, save = cli
    source["spec_args"] = ["--spec"]
    (tool,) = await cli_tool.discover(source)
    assert tool["name"] == "show.item"
    for args in (
        {"name": "x"},
        {"count": 1},
        {"count": -1, "name": "x"},
        {"count": 1, "name": "--other"},
    ):
        with pytest.raises(NexusError):
            await cli_tool.invoke(source, tool, args)
    assert not (tmp_path / "called").exists()
    args = {"name": "one item", "count": 4, "verbose": True}
    assert (await cli_tool.invoke(source, tool, args))["args"] == [
        "show",
        "item",
        "--count",
        "4",
        "--verbose",
        "one item",
    ]
    state["spec"]["commands"][0]["positionals"] = ["other"]
    save()
    with pytest.raises(NexusError, match="changed"):
        await cli_tool.invoke(source, tool, args)
    with pytest.raises(NexusError, match="required"):
        await cli_tool.discover({**source, "include": {"show item": ["--count"]}})


async def test_reject_unsupported_spec_and_duplicate_commands(cli):
    source, state, save = cli
    source["spec_args"] = ["--spec"]
    commands = state["spec"]["commands"]
    commands.append(commands[0])
    save()
    with pytest.raises(NexusError, match="Duplicate"):
        await cli_tool.discover(source)
    commands.pop()
    commands[0]["options"]["--arbitrary"] = {"type": "array"}
    save()
    with pytest.raises(NexusError):
        await cli_tool.discover(source)


async def test_binds_binary_source_and_version(cli, tmp_path, monkeypatch):
    source, state, save = cli
    python = Path(sys.executable)
    monkeypatch.setenv("PATH", f".{os.pathsep}{python.parent}")
    source.update(executable=python.name, include={"list": []})
    (tool,) = await cli_tool.discover(source)
    assert Path(tool["target"]["executable"]) == python
    with pytest.raises(NexusError, match="changed"):
        await cli_tool.invoke({**source, "args": ["--fixed"]}, tool, {})
    state["version"] = "demo 2.0"
    save()
    with pytest.raises(NexusError, match="changed"):
        await cli_tool.invoke(source, tool, {})
    assert not (tmp_path / "called").exists()


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("error", "status 4"),
        ("timeout", "timed out"),
        ("excess", "limit"),
        ("echo", "environment value"),
        ("invalid", "JSON"),
    ],
)
async def test_command_failures_are_bounded_and_redacted(cli, monkeypatch, mode, message):
    source, state, save = cli
    source.update(spec_args=["--spec"], timeout=0.5, env={"DECLARED": "PUBLIC_SETTING"})
    monkeypatch.setenv("PUBLIC_SETTING", "unit-test-setting")
    state["mode"] = mode
    save()
    (tool,) = await cli_tool.discover(source)
    with pytest.raises(NexusError, match=message) as exc:
        await asyncio.wait_for(cli_tool.invoke(source, tool, {"count": 1, "name": "x"}), 5)
    assert "unit-test-setting" not in str(exc.value)
    assert "private diagnostic" not in str(exc.value)


async def test_structured_catalog_example():
    source = {
        "kind": "cli",
        "executable": sys.executable,
        "args": [str(EXAMPLES / "catalog.py")],
        "spec_args": ["--spec"],
        "include": {"lookup": ["item", "--units"]},
    }
    with pytest.raises(NexusError, match="parameter is missing"):
        await cli_tool.discover({**source, "include": {"lookup": ["item", "--unit"]}})
    (tool,) = await cli_tool.discover(source)
    result = await cli_tool.invoke(source, tool, {"item": "ruler", "units": "imperial"})
    assert result == {"item": "ruler", "length": "11.8 in"}


async def test_ruff_pack(tmp_path, monkeypatch):
    # Ruff is a test dependency. Isolate its executable and inspect only metadata.
    name = "ruff.exe" if os.name == "nt" else "ruff"
    exe = Path(sys.executable).with_name(name)
    if not exe.exists():
        exe = Path(shutil.which("ruff") or pytest.fail("Install the test extra for Ruff"))
    executable = tmp_path / name
    shutil.copy2(exe, executable)
    monkeypatch.setenv("PATH", str(tmp_path))
    source = json.loads((EXAMPLES / "ruff.json").read_text())["source"]
    tools = {t["name"]: t for t in await cli_tool.discover(source)}
    assert set(tools) == {"linter", "version"}
    assert list(tools["version"]["input_schema"]["properties"]) == ["output-format"]
    version = await cli_tool.invoke(source, tools["version"], {"output-format": "json"})
    assert json.loads(version)["version"] in tools["version"]["target"]["version"]
    executable.write_bytes(b"Changed executable")
    with pytest.raises(NexusError, match="changed"):
        await cli_tool.invoke(source, tools["version"], {})


async def test_root_discovery_never_executes_the_default_action(cli, tmp_path):
    source, state, save = cli
    state["help"] = {"": "Usage: demo [OPTIONS]\nOptions:\n  --help\n  --version"}
    save()
    source["include"] = {"": []}
    (tool,) = await cli_tool.discover(source)
    assert tool["name"] == "run" and tool["input_schema"]["properties"] == {}
    assert not (tmp_path / "called").exists()


async def test_preserves_equals_syntax(cli):
    source, state, save = cli
    state["help"] = {"": "Usage: demo [OPTIONS]\nOptions:\n  --size=NUMBER  An amount"}
    save()
    (tool,) = await cli_tool.discover(source)
    assert json.loads(await cli_tool.invoke(source, tool, {"size": "5"}))["args"] == ["--size=5"]


async def test_pack_preview_requires_trust_and_identifies_changes(cli, tmp_path):
    from nexus_packs import packs

    source, state, save = cli
    manifest = {
        "format": 1,
        "version": "1.0.0",
        "name": "cli-demo",
        "description": "Example",
        "source": source,
    }
    with pytest.raises(NexusError, match="trust"):
        await packs.discover(manifest, trust=False)
    before = await packs.discover(manifest, trust=True)
    assert not packs.changes(before, await packs.discover(manifest, trust=True))["different"]
    state["help"][""] = "Usage: demo COMMAND\nCommands:\n  added  Added\n  list  Inspect"
    state["help"]["added"] = "Usage: demo added"
    state["help"]["list"] = state["help"]["list"].replace("  --limit COUNT\n", "")
    save()
    after = await packs.discover(manifest, trust=True)

    def list_fields(doc):
        return next(t["input_schema"]["properties"] for t in doc["tools"] if t["name"] == "list")

    assert "limit" in list_fields(before) and "limit" not in list_fields(after)
    assert packs.changes(before, after) == {
        "added": ["added"],
        "removed": ["old"],
        "changed": ["list"],
        "unchanged": 0,
        "different": True,
    }
    assert not (tmp_path / "called").exists()


@pytest.mark.parametrize(
    ("selection", "failure"),
    [
        ({"list": ["--verbose", "--missing"]}, "parameter"),
        ({"list": ["--verbose", "--maybe"]}, "parameter"),
        ({"list": ["verbose"]}, "parameter"),
        ({"list": ["--verbose"], "unknown": []}, "command"),
        ({"list": ["--verbose"], "": []}, "command"),
    ],
)
async def test_help_include_rejects_unsupported_entries(cli, selection, failure, tmp_path):
    source, _, _ = cli
    with pytest.raises(NexusError, match=f"{failure} is missing or unsupported"):
        await cli_tool.discover({**source, "include": selection})
    assert not (tmp_path / "called").exists()


async def test_explicit_selection_cannot_shrink_after_discovery(cli, tmp_path):
    source, state, save = cli
    source["include"] = {"list": ["--label", "--limit"], "old": []}
    tools = {tool["name"]: tool for tool in await cli_tool.discover(source)}
    state["help"]["list"] = state["help"]["list"].replace("  --limit COUNT\n", "")
    save()
    with pytest.raises(NexusError, match="parameter is missing"):
        await cli_tool.discover(source)
    with pytest.raises(NexusError, match="parameter is missing"):
        await cli_tool.invoke(source, tools["list"], {})
    state["help"][""] = "Usage: demo COMMAND\nCommands:\n  old  Old command"
    save()
    with pytest.raises(NexusError, match="command is missing"):
        await cli_tool.discover(source)
    with pytest.raises(NexusError, match="command is missing"):
        await cli_tool.invoke(source, tools["old"], {})
    assert not (tmp_path / "called").exists()


async def test_structured_include_requires_exact_commands_and_parameters(cli):
    source, _, _ = cli
    source["spec_args"] = ["--spec"]
    include = {"show item": ["name", "--count"]}
    with pytest.raises(NexusError, match="command is missing"):
        await cli_tool.discover({**source, "include": {**include, "show missing": []}})
    with pytest.raises(NexusError, match="parameter is missing"):
        await cli_tool.discover({**source, "include": {"show item": ["name", "--count", "extra"]}})


def test_windows_basics_do_not_copy_host_environment(monkeypatch):
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("UNDECLARED", "other-setting")
    directory = r"C:\Temp\demo"
    assert cli_tool._windows_env(directory) == {
        "SYSTEMROOT": r"C:\Windows",
        "WINDIR": r"C:\Windows",
        "PATH": r"C:\Windows\System32;C:\Windows",
        "USERPROFILE": directory,
        "TEMP": directory,
        "TMP": directory,
    }
