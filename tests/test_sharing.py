"""Interchange between installations with independent approvals and no shared history."""

import json
from pathlib import Path

import pytest

from nexus_packs.cli import main
from nexus_packs.packs import discover, library
from nexus_packs.registry import Registry


@pytest.fixture
def cli(tmp_path, capsys):
    def call(*args, home="source", expected=0):
        code = main(["--home", str(tmp_path / home), *args])
        out = capsys.readouterr()
        assert code == expected, (out.err, out.out)
        return json.loads(out.out if not code else out.err)

    return call


def test_shared_job_is_benchmarked_again_and_bound_to_the_receiving_profile(cli, tmp_path):
    cli("init")
    cli("improve", "configure", "local", "--mode", "suggest")
    plan = cli("improve", "propose", "local", "--steps", "demo.stats", "demo.upper")
    assert plan["state"] == "candidate"
    cli("improve", "share", "local", plan["name"], expected=1)
    cli("improve", "promote", "local", plan["name"])
    payload = '{"step_1":{"text":"private input"},"step_2":{"text":"private text"}}'
    cli("call", plan["name"], "--args", payload)
    job = cli("improve", "share", "local", plan["name"])
    assert set(job) == {"format", "kind", "steps"}
    assert all(set(step) == {"name", "contract"} for step in job["steps"])
    assert "private" not in json.dumps(job)
    file = tmp_path / "transfer.json"
    file.write_text(json.dumps(job))

    def target(*args, **kwargs):
        return cli(*args, home="receiver", **kwargs)

    target("init")
    target("profile", "create", "analyst")
    target("improve", "configure", "analyst", "--mode", "auto")
    proposal = ("improve", "propose", "analyst", "--file", str(file))
    target(*proposal, expected=1)
    target("grant", "analyst", "demo.upper", "demo.stats", "--composable")
    received = target(*proposal)
    assert received["state"] == "candidate" and received["name"] != plan["name"]
    assert len(received["benchmark"]["checks"]) == 4
    assert received["name"] not in [r["name"] for r in target("list", "--profile", "analyst")]
    target("improve", "promote", "analyst", received["name"])
    result = target("call", received["name"], "--profile", "analyst", "--args", payload)["result"]
    assert result["complete"] and result["results"][0]["result"]["words"] == 2
    report = target("improve", "report", "analyst")["recipes"][0]
    assert report["seen"] == 0 and report["uses"] == 1 and report["baseline_ms"] is not None
    target("improve", "retire", "analyst", received["name"])
    target(*proposal, expected=1)
    job["steps"][0]["contract"] = "changed"
    file.write_text(json.dumps(job))
    assert "match" in target(*proposal, expected=1)["error"]
    file.write_text(json.dumps({**job, "code": "not accepted"}))
    target(*proposal, expected=1)


def test_starter_definitions_match_examples_and_no_source_execution(cli, tmp_path):
    examples = Path(__file__).resolve().parents[1] / "examples"
    for name, file in (("n8n", "openapi/n8n.json"), ("ruff", "cli/ruff.json")):
        assert library(name) == json.loads((examples / file).read_text())
    assert {item["name"] for item in cli("catalog")} == {"demo", "github", "ruff", "n8n"}
    assert cli("new", "data", "--cli", "nonexistent-command")["source"]["kind"] == "cli"
    assert (
        cli(
            "new",
            "data",
            "--mcp-url",
            "https://tools.example.org/mcp",
            "--token-env",
            "UPSTREAM_TOKEN",
        )["source"]["bearer_token_env"]
        == "UPSTREAM_TOKEN"
    )
    assert cli("new", "data", "--mcp-command", "server.exe", "--arg=--stdio")["source"]["args"] == [
        "--stdio"
    ]
    assert (
        cli(
            "new",
            "data",
            "--openapi",
            "docs/openapi.yml",
            "--base-url-env",
            "SERVICE_URL",
            "--api-key-env",
            "SERVICE_KEY",
            "--bearer",
        )["source"]["auth"]["prefix"]
        == "Bearer "
    )
    cli("new", "data", "--openapi", "file.json", expected=1)
    cli("new", "data", "--mcp-url", "http://example.org/", expected=1)
    assert not (tmp_path / "source").exists()


async def test_github_starter_is_local_and_does_not_confer_access(tmp_path):
    registry = Registry(tmp_path)
    registry.initialize(True)
    doc = await discover("github", trust=True)
    assert {v["name"] for v in doc["tools"]} == {"repository", "latest_release"}
    registry.install(doc)
    assert not registry.view("local").operations
    assert all(op.effect == "unknown" for op in registry.view(None).operations.values())
