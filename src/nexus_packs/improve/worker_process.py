"""One bounded JSON exchange with an operator-trusted program. This is not a sandbox."""

from __future__ import annotations

import hashlib
import os
import queue
import re
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path

from nexus_packs.errors import NexusError
from nexus_packs.validation import decode, digest, encode

_LIMIT = 128 * 1024
_SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "tcsh", "cmd", "powershell", "pwsh"}
_CREDENTIAL = re.compile(
    r"(?:^|[-_.])(?:pass(?:word|wd|phrase)?|token|secret|credentials?|bearer|cookie|"
    r"auth(?:entication|orization)?|(?:api|private|access)[-_]?key)(?:$|[-_.=:\s])",
    re.IGNORECASE,
)


def pin_worker(command: list[str]) -> str:
    """Bind the fixed command, native executable and absolute file arguments to one digest."""
    if not isinstance(command, list) or not 1 <= len(command) <= 32:
        raise NexusError("Expected a worker executable and up to 31 fixed arguments.")
    files = []
    for index, arg in enumerate(command):
        if not isinstance(arg, str) or not 1 <= len(arg) <= 4096 or not arg.isprintable():
            raise NexusError("Expected short, printable worker arguments.")
        if index and not Path(arg).is_absolute() and ("://" in arg or _CREDENTIAL.search(arg)):
            raise NexusError("Worker arguments must be public and contain no credentials.")
        path = Path(arg.split("=", 1)[-1] if index and arg.startswith("-") else arg)
        if path.suffix.lower() in {".cmd", ".bat"}:
            raise NexusError("Worker batch files are unsupported.")
        if not path.is_absolute():
            if index == 0:
                raise NexusError("Use an absolute worker executable path.")
            continue
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_file():
                raise NexusError("Worker paths must identify readable regular files.")
            if resolved.suffix.lower() in {".cmd", ".bat"}:
                raise NexusError("Worker batch files are unsupported.")
            if index == 0 and (
                not os.access(path, os.X_OK)
                or any(p.stem.lower() in _SHELLS for p in (path, resolved))
                or (os.name == "nt" and path.suffix.lower() != ".exe")
            ):
                raise NexusError("Use a native worker executable without a shell.")
            with resolved.open("rb") as source:
                if index == 0 and source.peek(2).startswith(b"#!"):
                    raise NexusError("Pass scripts as file arguments to a native executable.")
                files.append(hashlib.file_digest(source, "sha256").hexdigest())
        except (OSError, RuntimeError):
            raise NexusError("Worker executable or file argument is unavailable.") from None
    return digest([command, files])


def _environment(directory):
    env = {"HOME": directory, "TMPDIR": directory, "LANG": "C.UTF-8"}
    if os.name == "nt":
        root = os.environ.get("SYSTEMROOT")
        if not root or not os.path.isabs(root):
            raise NexusError("Windows system directory unavailable.")
        env.update(
            SYSTEMROOT=root, WINDIR=root, TEMP=directory, TMP=directory, USERPROFILE=directory
        )
    return env


def _exchange(proc, data, timeout):
    # Blocking pipe I/O needs independent readers and a writer on both Windows and POSIX.
    done = queue.Queue()
    deadline = time.monotonic() + timeout

    def transfer(pipe):
        try:
            with pipe:
                if pipe is proc.stdin:
                    pipe.write(data)
                    result = b""
                else:
                    result = pipe.read(_LIMIT + 1)
        except OSError:
            result = None
        done.put((pipe, result))

    threads = [
        threading.Thread(target=transfer, args=(pipe,), daemon=True)
        for pipe in (proc.stdin, proc.stdout, proc.stderr)
    ]
    try:
        for thread in threads:
            thread.start()
        output = b""
        for _ in threads:
            pipe, result = done.get(timeout=max(0, deadline - time.monotonic()))
            if result is None:
                raise NexusError("Worker stream failed.")
            if len(result) > _LIMIT:
                raise NexusError("Worker stream exceeded 128 KiB.")
            if pipe is proc.stdout:
                output = result
        if proc.wait(timeout=max(0, deadline - time.monotonic())):
            raise NexusError("Worker exited unsuccessfully.")
        return output
    except (queue.Empty, subprocess.TimeoutExpired):
        raise NexusError("Worker timed out.") from None
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=1)
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=0.1)


def run_worker(command: list[str], pin: str, payload: dict, *, timeout: int = 15) -> dict:
    """Verify the current worker and exchange one UTF-8 JSON object over standard I/O."""
    if type(timeout) is not int or not 1 <= timeout <= 60:
        raise NexusError("Worker timeout must be an integer from 1 to 60 seconds.")
    if not isinstance(payload, dict):
        raise NexusError("Expected a worker input object.")
    try:
        data = encode(payload).encode() + b"\n"
    except UnicodeError:
        raise NexusError("Invalid Unicode in worker input.") from None
    if len(data) > _LIMIT:
        raise NexusError("Worker input exceeded 128 KiB.")
    if not isinstance(command, list):
        raise NexusError("Expected a worker command list.")
    command = command.copy()
    if pin_worker(command) != pin:
        raise NexusError("The worker command or file changed. Review it before use.")
    try:
        with tempfile.TemporaryDirectory(prefix="nexus-worker-") as directory:
            proc = subprocess.Popen(
                command,
                cwd=directory,
                env=_environment(directory),
                start_new_session=os.name == "posix",
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            output = _exchange(proc, data, timeout)
    except (OSError, RuntimeError):
        raise NexusError("Could not run the worker.") from None
    try:
        result = decode(output.decode("utf-8"), _LIMIT)
    except (NexusError, UnicodeError):
        raise NexusError("Invalid worker JSON output.") from None
    if not isinstance(result, dict):
        raise NexusError("Expected one worker JSON object.")
    return result
