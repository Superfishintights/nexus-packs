"""The documented offline demo uses an isolated installation for every test."""

import io
import json
import subprocess
import sys

import pytest

from nexus_packs.cli import main


@pytest.fixture
def cli(tmp_path, capsys, monkeypatch):
    def call(*args, data=None, denied=False):
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(data).encode()))
        monkeypatch.setattr(sys, "stdin", stdin)
        code = main(["--home", str(tmp_path), *args])
        output = capsys.readouterr()
        assert code == int(denied), output.err
        assert not (output.out if denied else output.err)
        return json.loads(output.err if denied else output.out)

    call("init")
    return call


def test_offline_demo_learns_promotes_and_retires(cli, tmp_path):
    cli("call", "demo.stats", "--args", '{"text":"hello"}')
    assert not (tmp_path / "outcomes.sqlite3").exists()
    cli("improve", "configure", "local", "--mode", "suggest", "--threshold", "3")
    for trace in ("first", "second", "third"):
        for name in ("demo.stats", "demo.upper"):
            cli("call", name, "--args", '{"text":"hello"}', "--trace", trace)
    [candidate] = cli("improve", "report", "local")["recipes"]
    assert candidate["state"] == "candidate"
    assert candidate["steps"] == ["demo.stats", "demo.upper"]
    recipe = candidate["name"]
    args = '{"step_1":{"text":"blue sky"},"step_2":{"text":"hello"}}'
    cli("call", recipe, "--args", args, denied=True)
    cli("improve", "promote", "local", recipe)
    assert cli("search", "--pack", "recipes")["tools"][0]["name"] == recipe
    result = cli("call", recipe, "--args", args)["result"]
    assert result["complete"]
    assert result["results"][0]["result"]["words"] == 2
    assert result["results"][1]["result"]["text"] == "HELLO"
    assert cli("improve", "report", "local")["recipes"][0]["uses"] == 1
    cli("improve", "configure", "local", "--mode", "off")
    report = cli("improve", "report", "local")
    assert not report["enabled"] and not report["suggestions"]
    cli("call", recipe, "--args", args, denied=True)
    cli("improve", "configure", "local", "--mode", "suggest")
    cli("improve", "retire", "local", recipe)
    cli("call", recipe, "--args", args, denied=True)
    assert cli("improve", "report", "local")["recipes"][0]["reason"] == "manual"


def test_record_only_imports_structural_metadata(cli, tmp_path):
    record = ("improve", "record", "local")
    sample = {"kind": "script", "label": "daily-count", "ok": True, "elapsed_ms": 1800}
    cli(*record, data=sample, denied=True)
    cli("improve", "configure", "local", "--mode", "auto", "--threshold", "2")
    for _ in range(2):
        cli(*record, data=sample)
        cli(*record, data={**sample, "label": "stats", "ok": False, "elapsed_ms": 20})
    invalid = {**sample, "command": "discarded command"}
    response = cli(*record, data=invalid, denied=True)
    report = cli("improve", "report", "local")
    assert "discarded command" not in json.dumps(response)
    assert b"discarded command" not in (tmp_path / "outcomes.sqlite3").read_bytes()
    assert not report["recipes"]
    assert {gap["reason"] for gap in report["gaps"]} == {
        "expensive",
        "recurring_failure",
        "repeated_external",
    }
    assert report["suggestions"][0]["tool"] == "demo.stats"
    assert report["operations"][0]["mean_ms"] == 1800
    assert report["operations"][0]["expensive"] == 2
    assert report["operations"][1]["failures"] == 2
    cli("revoke", "local", "demo.stats")
    assert not cli("improve", "report", "local")["suggestions"]


def test_real_grant_change_permanently_invalidates_the_previous_recipe(cli):
    cli("improve", "configure", "local", "--mode", "auto", "--threshold", "2")
    batch = [{"name": "demo." + op, "arguments": {"text": "local"}} for op in ("stats", "upper")]
    for _ in range(2):
        assert cli("batch", data=batch)["complete"]
    [original] = cli("improve", "report", "local")["recipes"]
    assert original["state"] == "active" and original["batches"] == 2
    cli("revoke", "local", "demo.stats")
    cli("grant", "local", "demo.stats", "--composable")
    cli(
        "call",
        original["name"],
        "--args",
        '{"step_1":{"text":"a"},"step_2":{"text":"b"}}',
        denied=True,
    )
    [retired] = cli("improve", "report", "local")["recipes"]
    assert retired["reason"] == "grant_or_schema_changed"
    assert not cli("search", "--pack", "recipes")["tools"]


def test_operator_run_preserves_streams_and_hides_command_data(cli, tmp_path):
    def track(profile):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "nexus_packs",
                "--home",
                str(tmp_path),
                "improve",
                "track",
                profile,
                "--",
                sys.executable,
                "-c",
                "import sys; print('sample stdout', input()); print('sample error', file=sys.stderr); sys.exit(7)",
                "private-arg",
            ],
            input="fixture input\n",
            text=True,
            capture_output=True,
            check=False,
        )

    denied = track("local")
    assert denied.returncode != 7 and "sample" not in denied.stdout
    cli("improve", "configure", "local", "--mode", "auto", "--threshold", "2")
    for _ in range(2):
        child = track("local")
        assert child.returncode == 7
        assert child.stdout == "sample stdout fixture input\n"
        assert child.stderr == "sample error\n"
    history = cli("improve", "report", "local")
    [metric] = history["operations"]
    assert metric["failures"] == metric["calls"] == 2
    assert metric["source"] == "command"
    assert not history["recipes"]
    cli("profile", "create", "other")
    cli("improve", "configure", "other", "--mode", "suggest")
    assert track("other").returncode == 7
    [other] = cli("improve", "report", "other")["operations"]
    assert other["label"] != metric["label"]
    persisted = (tmp_path / "outcomes.sqlite3").read_bytes() + json.dumps(history).encode()
    for value in [b"sample stdout", b"fixture input", b"sample error", b"private-arg", b"sys.exit"]:
        assert value not in persisted


def test_single_call_batches_end_singleton_sequences(cli):
    cli("improve", "configure", "local", "--mode", "auto", "--threshold", "2")
    batch = [{"name": "demo.upper", "arguments": {"text": "hello"}}]
    for trace in ("first", "second"):
        cli("call", "demo.stats", "--args", '{"text":"hello"}', "--trace", trace)
        cli("batch", "--trace", trace, data=batch)
        cli("call", "demo.headings", "--args", '{"text":"hello"}', "--trace", trace)
    report = cli("improve", "report", "local")
    assert not report["recipes"]
    assert len(report["operations"]) == 3
    assert all(item["calls"] == 2 for item in report["operations"])


def test_external_gap_suggests_only_currently_permitted_reads(cli):
    cli("improve", "configure", "local", "--mode", "auto", "--threshold", "2")
    job = {"kind": "script", "label": "count-words", "ok": True, "elapsed_ms": 20}
    for _ in range(2):
        cli("improve", "record", "local", data=job)
        cli("improve", "record", "local", data={**job, "label": "job-count-words"})
    report = cli("improve", "report", "local")
    assert not report["recipes"] and not report["suggestions"]
    gaps = {gap["label"]: gap for gap in report["gaps"]}
    assert gaps["count-words"]["reads_to_check"] == ["demo.stats"]
    assert "reads_to_check" not in gaps["job-count-words"]
    cli("revoke", "local", "demo.stats")
    after = cli("improve", "report", "local")
    assert "demo.stats" not in json.dumps(after)
    cli("review", "demo.stats", "--effect", "write")
    cli("grant", "local", "demo.stats")
    assert "demo.stats" not in json.dumps(cli("improve", "report", "local"))
