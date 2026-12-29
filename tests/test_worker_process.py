"""Exercise local workers using only the current interpreter and disposable files."""

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from nexus_packs.errors import NexusError
from nexus_packs.improve.worker_process import pin_worker, run_worker

LIMIT = 128 * 1024
PROGRAM = r"""
import json, os, sys, time
mode = sys.argv[1]
if mode == "stuck":
    time.sleep(20)
raw = sys.stdin.buffer.read()
if mode == "closed":
    os.close(1)
    os.close(2)
    time.sleep(20)
elif mode == "ok":
    print(json.dumps({
        "raw": raw.decode("utf-8"),
        "arg": sys.argv[2],
        "cwd": os.getcwd(),
        "private": os.path.samefile(os.getcwd(), os.environ["HOME"]),
        "inherited": "HOST_SETTING" in os.environ or "PATH" in os.environ,
    }))
elif mode == "boundary":
    assert len(raw) == 131072
    sys.stderr.buffer.write(b"x" * 131072)
    sys.stdout.buffer.write(b'{"x":"' + b"x" * (131072 - 8) + b'"}')
elif mode in ("stdout", "stderr"):
    stream = getattr(sys, mode).buffer
    stream.write(b"x" * 131073)
    stream.flush()
    time.sleep(20)
elif mode == "failure":
    print("{}")
    print("private diagnostic", file=sys.stderr)
    sys.exit(2)
elif mode == "bytes":
    sys.stdout.buffer.write(b'{"text":"\xff"}')
else:
    sys.stdout.buffer.write(mode.encode("utf-8"))
"""


@pytest.fixture
def worker(tmp_path):
    script = tmp_path / "example worker.py"
    script.write_text(PROGRAM, encoding="utf-8")
    return [sys.executable, str(script)]


def test_round_trip_canonical_utf8_minimal_environment_and_fresh_cwd(worker, monkeypatch):
    monkeypatch.setenv("HOST_SETTING", "local-setting")
    argument = 'one; echo "$HOME"'
    command = [*worker, "ok", argument]
    pin = pin_worker(command)
    assert pin == pin_worker(command) and len(pin) == 64
    answers = [run_worker(command, pin, {"z": "é", "a": [1, True]}) for _ in range(2)]
    assert answers[0]["cwd"] != answers[1]["cwd"]
    for answer in answers:
        assert not Path(answer.pop("cwd")).exists()
        assert answer == {
            "arg": argument,
            "raw": '{"a":[1,true],"z":"é"}\n',
            "private": True,
            "inherited": False,
        }


def test_pin_binds_public_arguments_script_and_file_options(worker, tmp_path):
    config = tmp_path / "settings.json"
    config.write_text("{}")
    command = [*worker, "ok", f"--settings={config}"]
    pin = pin_worker(command)
    assert pin_worker([*command, "extra"]) != pin
    config.write_text('{"mode":"new"}')
    assert pin_worker(command) != pin
    with pytest.raises(NexusError, match="changed"):
        run_worker(command, pin, {})
    pin = pin_worker(command)
    script = Path(worker[1])
    script.write_text("raise RuntimeError('replacement must never run')")
    with pytest.raises(NexusError, match="changed"):
        run_worker(command, pin, {})
    script.unlink()
    with pytest.raises(NexusError, match="unavailable"):
        run_worker(command, pin, {})


def test_pin_binds_native_executable_bytes(worker, tmp_path):
    exe = tmp_path / "test.exe"
    shutil.copy2(sys.executable, exe)
    command = [str(exe), worker[1], "ok", "example"]
    pin = pin_worker(command)
    with exe.open("ab") as output:
        output.write(b"changed")
    with pytest.raises(NexusError, match="changed"):
        run_worker(command, pin, {})


@pytest.mark.parametrize(
    "command",
    [
        [],
        "python",
        ["python"],
        ["./python"],
        [None],
        ["--program=" + sys.executable],
        [sys.executable, "nul\x00byte"],
        [sys.executable, "--api-key=placeholder"],
        [sys.executable, "--password"],
        [sys.executable, "relative.cmd"],
        [sys.executable, "--auth-token"],
        [sys.executable, "https://example.invalid"],
        [sys.executable, "x" * 4097],
    ],
)
def test_rejects_unsafe_commands(command):
    with pytest.raises(NexusError):
        pin_worker(command)


def test_rejects_missing_or_unreadable_worker_files(worker, tmp_path, monkeypatch):
    with pytest.raises(NexusError, match="unavailable"):
        pin_worker([str(tmp_path / "missing.exe")])
    with pytest.raises(NexusError, match="regular file"):
        pin_worker([*worker, str(tmp_path)])

    def unreadable(*args, **kwargs):
        raise PermissionError("private file information")

    monkeypatch.setattr(Path, "open", unreadable)
    with pytest.raises(NexusError, match="unavailable") as error:
        pin_worker(worker)
    assert "private file" not in str(error.value)


@pytest.mark.parametrize("name", ["run.BAT", "job.CmD", "bash", "cmd.exe", "pwsh.exe"])
def test_rejects_batch_and_shell_entry_points(name, tmp_path):
    entry = tmp_path / name
    entry.write_bytes(b"not run")
    entry.chmod(0o700)
    with pytest.raises(NexusError):
        pin_worker([str(entry)])
    if name.lower().endswith((".cmd", ".bat")):
        with pytest.raises(NexusError, match="batch"):
            pin_worker([sys.executable, str(entry)])


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable permissions and shebangs")
def test_posix_script_must_be_an_argument(worker):
    script = Path(worker[1])
    script.write_text("#!/bin/sh\nexit 1\n")
    script.chmod(0o600)
    with pytest.raises(NexusError, match="native"):
        pin_worker([str(script)])
    script.chmod(0o700)
    with pytest.raises(NexusError, match="scripts"):
        pin_worker([str(script)])


@pytest.mark.parametrize("timeout", [True, 0, -1, 61, 1.1, "3"])
def test_requires_an_integer_timeout(worker, timeout):
    with pytest.raises(NexusError, match="timeout"):
        run_worker(worker, pin_worker(worker), {}, timeout=timeout)


@pytest.mark.parametrize("payload", [[], {"x": float("inf")}, {"x": "x" * (LIMIT - 8)}])
def test_rejects_invalid_or_oversized_input(worker, payload):
    with pytest.raises(NexusError):
        run_worker(worker, pin_worker(worker), payload)


def test_one_bounded_object_and_both_streams_at_limit(worker):
    command = [*worker, "boundary"]
    payload = {"x": "x" * (LIMIT - 9)}
    result = run_worker(command, pin_worker(command), payload)
    assert len(json.dumps(result, separators=(",", ":"))) == LIMIT


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_overflow_aborts_without_waiting_for_worker_exit(worker, stream):
    command = [*worker, stream]
    with pytest.raises(NexusError, match="exceeded"):
        run_worker(command, pin_worker(command), {}, timeout=3)


@pytest.mark.parametrize("mode", ["stuck", "closed"])
def test_timeout_covers_blocked_stdin_and_closed_streams(worker, mode):
    command = [*worker, mode]
    start = time.monotonic()
    with pytest.raises(NexusError, match="timed out"):
        run_worker(command, pin_worker(command), {"x": "x" * 100000}, timeout=1)
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    "mode",
    [
        "[]",
        "null",
        '{"nested":{"a":1,"a":2}}',
        '{"a":NaN}',
        "bad-json",
        "{}{}",
        "bytes",
        "failure",
    ],
)
def test_rejects_malformed_or_failed_workers_without_logging(worker, mode, capsys):
    command = [*worker, mode, "private argument"]
    with pytest.raises(NexusError) as error:
        run_worker(command, pin_worker(command), {"input": "private payload"})
    assert "private" not in str(error.value)
    assert capsys.readouterr() == ("", "")
