"""Build one reviewed source snapshot into three versioned distributions. No uploads."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]


def checksum(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def check_name(name):
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or "\\" in name
        or set(path.parts) & {"..", ".git", ".venv", "__pycache__"}
        or any(part.startswith(".env") for part in path.parts)
        or path.suffix in {".pyc", ".pyo", ".key", ".db", ".pem", ".log", ".sqlite3"}
    ):
        raise ValueError(f"Unexpected distribution member {name!r}")


def check_archive(path):
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as wheel:
            for entry in wheel.infolist():
                check_name(entry.filename)
                if (entry.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError("Unexpected symbolic link in wheel.")
            required = ("METADATA", "RECORD", "entry_points.txt", "licenses/LICENSE")
            for member in required:
                if not any(name.endswith(".dist-info/" + member) for name in wheel.namelist()):
                    raise ValueError(f"Missing {member} in {path.name}")
            if wheel.testzip() is not None:
                raise ValueError("Incomplete wheel.")
    else:
        with tarfile.open(path, "r:gz") as source:
            for member in source:
                check_name(member.name)
                if not (member.isdir() or member.isfile()):
                    raise ValueError("Unexpected archive member type.")


def build(output):
    if output.is_relative_to(ROOT):
        raise ValueError("Choose a new release directory outside the checkout.")
    output.mkdir(mode=0o700)
    projects = [ROOT, *(p.parent for p in sorted((ROOT / "packs").glob("*/pyproject.toml")))]
    catalog = {"format": 1, "packages": []}
    for directory in projects:
        info = tomllib.loads((directory / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        base = info["name"].replace("-", "_") + "-" + info["version"]
        subprocess.run(
            [
                sys.executable,
                "-m",
                "build",
                "--no-isolation",
                "--outdir",
                str(output),
                str(directory),
            ],
            check=True,
        )
        wheel = output / (base + "-py3-none-any.whl")
        source = output / (base + ".tar.gz")
        for path in (wheel, source):
            check_archive(path)
        catalog["packages"].append(
            {
                "name": info["name"],
                "version": info["version"],
                "description": info["description"],
                "requires_python": info["requires-python"],
                "providers": sorted(info.get("entry-points", {}).get("nexus_packs.providers", {})),
                "wheel": {"filename": wheel.name, "sha256": checksum(wheel)},
                "source": {"filename": source.name, "sha256": checksum(source)},
            }
        )
    subprocess.run(
        [sys.executable, "-m", "twine", "check", "--strict", *sorted(map(str, output.iterdir()))],
        check=True,
    )
    (output / "catalog.json").write_bytes((json.dumps(catalog, indent=2) + "\n").encode())
    hashes = "".join(f"{checksum(path)}  {path.name}\n" for path in sorted(output.iterdir()))
    (output / "SHA256SUMS").write_bytes(hashes.encode("ascii"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("outdir", type=Path, help="A new output directory outside the checkout")
    build(cli.parse_args().outdir.expanduser().resolve())
