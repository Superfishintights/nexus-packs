"""Use two trusted installed Ruff executables to exercise an actual CLI version change."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def check(first: Path, second: Path) -> None:
    with TemporaryDirectory() as temp:
        root = Path(temp)
        program = root / ("ruff.exe" if os.name == "nt" else "ruff")
        manifest = root / "ruff.json"
        manifest.write_text(
            json.dumps(
                {
                    "format": 1,
                    "name": "ruff",
                    "version": "1.0.0",
                    "description": "Ruff fixture",
                    "source": {"kind": "cli", "executable": str(program)},
                }
            ),
            encoding="utf-8",
        )

        def run(*args, denied=False):
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "nexus_packs",
                    "--home",
                    str(root / "registry"),
                    *args,
                ],
                capture_output=True,
                timeout=60,
                check=False,
            )
            assert result.returncode == (1 if denied else 0), args[:2]
            return json.loads(result.stderr if denied else result.stdout)

        def approve():
            run("review", "ruff.version", "--effect", "read")
            run("grant", "local", "ruff.version")
            result = run("call", "ruff.version", "--args", '{"output-format":"json"}')
            return json.loads(result["result"])["version"]

        run("init", "--empty")
        shutil.copy2(first, program)
        initial = run("install", str(manifest), "--trust")
        a = approve()
        before = run("inspect", "ruff.format")["input_schema"]["properties"]
        shutil.copy2(second, program)
        run("call", "ruff.version", "--args", '{"output-format":"json"}', denied=True)
        preview = run("update", "ruff", "--trust")["packages"][0]
        assert "version" in preview["changed"]
        run("update", "ruff", "--trust", "--apply", "--expect", preview["candidate"])
        assert not run("list")
        run("grant", "local", "ruff.version", denied=True)
        b = approve()
        assert a != b
        after = run("inspect", "ruff.format")["input_schema"]["properties"]
        shutil.copy2(first, program)
        run("rollback", "ruff", "--revision", str(initial["revision"]))
        assert not run("list")
        assert approve() == a
        print(
            json.dumps(
                {
                    "from": a,
                    "to": b,
                    "changed": preview["changed"],
                    "added_format_options": sorted(after.keys() - before.keys()),
                    "stale_call_denied": True,
                    "fresh_grants_required": True,
                    "restored": a,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Use normal Python assertion checks.")
    check(args.first, args.second)
