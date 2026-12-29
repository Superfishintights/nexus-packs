"""Opt in with scripts/test-standard-servers.sh. Normal pytest runs stay offline."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from nexus_packs.adapters import mcp

PACKAGES = os.environ.get("NEXUS_PACKS_TEST_SERVERS")
pytestmark = pytest.mark.skipif(not PACKAGES, reason="run scripts/test-standard-servers.sh")

CONVERSION = {
    "date": "2024-01-02",
    "time": "16:15",
    "source_timezone": "UTC",
    "target_timezone": "Asia/Tokyo",
}


@pytest.fixture
def sources(tmp_path):
    # Enough for git status, without touching the checkout or inheriting a Git config.
    repo = tmp_path / "example"
    (repo / ".git/refs").mkdir(parents=True)
    (repo / ".git/objects").mkdir()
    (repo / ".git/HEAD").write_text("ref: refs/heads/main\n")
    (repo / "example.txt").write_text("sample\n")

    # Mount only runtime files, the server wheels and the disposable repository.
    # The test runner's Python environment and the user's home stay outside.
    base = Path(sys.base_prefix)
    # fmt: off
    args = [
        "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
        "--ro-bind", "/usr/bin", "/usr/bin",
        "--ro-bind", "/usr/lib", "/usr/lib",
        "--ro-bind-try", "/usr/lib64", "/usr/lib64",
        "--ro-bind", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--symlink", "usr/bin", "/bin",
        "--ro-bind", str(Path(sys.executable).resolve()), "/runtime/bin/python",
        "--ro-bind", str(base / "lib"), "/runtime/lib",
        "--ro-bind-try", str(base / "lib64"), "/runtime/lib64",
        "--ro-bind", PACKAGES, "/packages",
        "--ro-bind", str(repo), "/fixture",
        "--tmpfs", "/tmp", "--dev", "/dev", "--proc", "/proc", "--chdir", "/fixture",
        "--setenv", "PATH", "/usr/bin",
        "--setenv", "HOME", "/tmp",
        "--setenv", "PYTHONPATH", "/packages",
        "--setenv", "PYTHONTZPATH", "/packages/tzdata/zoneinfo",
        "--setenv", "GIT_OPTIONAL_LOCKS", "0",
        "--", "/runtime/bin/python", "-BSP", "-m",
    ]
    # fmt: on
    source = {"kind": "mcp", "transport": "stdio", "command": shutil.which("bwrap")}
    return {
        "time": {**source, "args": args + ["mcp_server_time", "--local-timezone", "UTC"]},
        "git": {**source, "args": args + ["mcp_server_git", "--repository", "/fixture"]},
    }


@pytest.mark.parametrize(
    "pack, count, allowed, blocked",
    [
        ("time", 3, "convert_time", "get_current_time"),
        ("git", 15, "git_status", "git_add"),
    ],
)
def test_upstream_catalog(sources, pack, count, allowed, blocked):
    tools = asyncio.run(mcp.discover(sources[pack]))
    assert len(tools) == count
    by_name = {tool["name"]: tool for tool in tools}
    assert blocked in by_name
    assert {tool["effect"] for tool in tools} == {"unknown"}
    assert by_name[allowed]["description"]
    assert by_name[allowed]["input_schema"]["type"] == "object"


def test_local_gateway(tmp_path, sources):
    command = [sys.executable, "-B", "-m", "nexus_packs", "--home", str(tmp_path / "home")]
    env = {
        "HOME": str(tmp_path),
        "PATH": os.defpath,
        "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
    }

    def cli(*args, expect_error=None):
        proc = subprocess.run(
            [*command, *args],
            cwd=tmp_path,
            env=env,
            timeout=60,
            check=False,
            capture_output=True,
            text=True,
        )
        if expect_error is None:
            assert proc.returncode == 0, proc.stderr
        else:
            assert proc.returncode != 0
            assert expect_error in (proc.stderr + proc.stdout).lower()

    cli("init", "--empty")
    for name, source in sources.items():
        manifest = {
            "format": 1,
            "name": name,
            "version": "1.0.0",
            "description": f"Reference {name} server",
            "source": source,
        }
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(manifest))
        cli("install", str(path), expect_error="--trust")
        cli("install", str(path), "--trust")
    for name in ("time.convert_time", "git.git_status"):
        cli("grant", "local", name, expect_error="review")
        cli("review", name, "--effect", "read")
        cli("grant", "local", name)

    gateway = StdioServerParameters(
        command=command[0],
        args=[*command[1:], "serve", "--profile", "local"],
        cwd=tmp_path,
        env=env,
    )
    asyncio.run(check_profile(gateway, cli))
    assert not (tmp_path / "example/.git/index").exists()


async def check_profile(gateway, cli):
    async with Client(gateway, read_timeout_seconds=45) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert names == {"search_tools", "get_tool", "invoke_tool", "batch_read"}

        async def call(tool, **arguments):
            reply = await client.call_tool(tool, arguments)
            assert not reply.is_error, reply.content
            return reply.structured_content

        async def denied(tool, **arguments):
            reply = await client.call_tool(tool, arguments)
            assert reply.is_error
            assert "unavailable in this profile" in reply.content[0].text

        listings = (await call("search_tools"))["tools"]
        assert {tool["name"] for tool in listings} == {"time.convert_time", "git.git_status"}
        for name, key in (("time.convert_time", "time"), ("git.git_status", "repo_path")):
            detail = (await call("get_tool", name=name))["tool"]
            assert detail["name"] == name
            assert detail["effect"] == "read"
            assert key in detail["input_schema"]["required"]

        calls = [
            {"name": "time.convert_time", "arguments": CONVERSION},
            {"name": "git.git_status", "arguments": {"repo_path": "/fixture"}},
        ]
        converted, status = [(await call("invoke_tool", **request))["result"] for request in calls]
        assert converted["target"]["datetime"] == "2024-01-03T01:15:00+09:00"
        block = status["content"][0]
        assert block["type"] == "text" and "example.txt" in block["text"]

        for name, arguments in (
            ("time.get_current_time", {"timezone": "UTC"}),
            ("git.git_add", {"repo_path": "/fixture", "files": ["example.txt"]}),
        ):
            await denied("get_tool", name=name)
            await denied("invoke_tool", name=name, arguments=arguments)

        # Change permissions from another process without restarting this MCP client.
        await denied("batch_read", calls=calls)
        await asyncio.to_thread(
            cli, "grant", "local", "time.convert_time", "git.git_status", "--composable"
        )
        batch = await call("batch_read", calls=calls)
        assert batch["complete"] and all(row["ok"] for row in batch["results"])
        assert [row["result"] for row in batch["results"]] == [converted, status]

        await asyncio.to_thread(cli, "revoke", "local", "git.git_status")
        remaining = (await call("search_tools"))["tools"]
        assert [tool["name"] for tool in remaining] == ["time.convert_time"]
        await denied("invoke_tool", **calls[1])
        await denied("batch_read", calls=calls)


@pytest.mark.skipif(
    not os.getenv("NEXUS_PACKS_OLDER_SERVERS"), reason="requires both server distributions"
)
async def test_upstream_upgrade_and_downgrade(tmp_path, sources):
    """Swap only the external wheel directory. Keep the gateway source identity unchanged."""
    from nexus_packs.admin import update
    from nexus_packs.errors import NexusError
    from nexus_packs.gateway import Gateway
    from nexus_packs.packs import discover
    from nexus_packs.registry import Registry

    old = Path(os.environ["NEXUS_PACKS_OLDER_SERVERS"])
    current = tmp_path / "active-server-distribution"
    current.symlink_to(old, target_is_directory=True)
    store = Registry(tmp_path / "registry")
    store.initialize(empty=True)
    gateway = Gateway(store, "local")
    names = ["time", "git"]
    checks = {
        "time.get_current_time": {"timezone": "UTC"},
        "git.git_status": {"repo_path": "/fixture"},
    }
    additions = {
        "time": ["get_time_ago"],
        "git": ["git_diff_summary", "git_merge", "git_remote"],
    }
    pins = {}
    for name in names:
        source = sources[name]
        args = source["args"]
        args[args.index(PACKAGES)] = str(current)
        spec = {
            "name": name,
            "version": "1.0.0",
            "format": 1,
            "description": "Version fixture",
            "source": source,
        }
        doc = await discover(spec, trust=True)
        assert len(doc["tools"]) == {"time": 2, "git": 12}[name]
        pins[name] = store.install(doc)["revision"]

    async def verify_access():
        for name, args in checks.items():
            store.review(name, "read")
            store.grant("local", [name], True)
            value = await gateway.invoke(name, args)
            assert ("example.txt" if name.startswith("git.") else "UTC") in json.dumps(value)

    try:
        await verify_access()
        store.customize("git.git_status", "Fixture status")
        current.unlink()
        current.symlink_to(PACKAGES, target_is_directory=True)
        for name, args in checks.items():
            with pytest.raises(NexusError):
                await gateway.invoke(name, args)
        preview = await update(store, names, trust=True)
        for pack in preview["packages"]:
            assert pack["added"] == additions[pack["name"]]
            assert len(pack["changed"]) == {"time": 2, "git": 12}[pack["name"]]
            assert not pack["removed"]
        assert set(gateway.catalog()) == set(checks)  # preview has no effect
        await update(store, names, trust=True, apply=True)
        assert not gateway.catalog()
        for name in [*checks, "git.git_merge", "time.get_time_ago"]:
            with pytest.raises(NexusError):
                store.grant("local", [name])
        await verify_access()
        assert gateway.detail("git.git_status")["description"] == "Fixture status"
        current.unlink()
        current.symlink_to(old, target_is_directory=True)
        downgrade = await update(store, names, trust=True)
        for pack in downgrade["packages"]:
            assert pack["removed"] == additions[pack["name"]]
        for name in names:
            store.rollback(name, pins[name])
        assert not gateway.catalog()
        await verify_access()
        assert gateway.detail("git.git_status")["description"] == "Fixture status"
        assert not (tmp_path / "example" / ".git" / "index").exists()
    finally:
        gateway.close()
