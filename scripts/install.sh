#!/bin/sh
# Run from an extracted source archive. Never reuse or clear an existing environment.
set -eu

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo 'Usage: sh scripts/install.sh /path/to/new-venv' >&2
    exit 2
fi

root=$(CDPATH= cd -P "$(dirname "$0")/.." && pwd)
if [ ! -f "$root/pyproject.toml" ] || [ ! -f "$root/src/nexus_packs/__init__.py" ]; then
    echo 'Extract the complete Nexus Packs source archive first.' >&2
    exit 1
fi

python=${PYTHON:-python3}
dir=$("$python" -I -c '
import os, pathlib, shlex, sys
if sys.version_info < (3, 11):
    sys.exit("Choose Python 3.11 or newer with PYTHON=/path/to/python.")
path = pathlib.Path(sys.argv[1]).expanduser().absolute()
name = str(path)
# pip uses a shell wrapper for paths with spaces or a long interpreter line.
# The wrapper surrounds paths with spaces in double quotes and leaves others bare.
if not name.isprintable() or os.pathsep in name or any(ch in name for ch in "$`\"\\"):
    sys.exit("Choose a simple installation path without shell variables, quotes or escapes.")
if " " not in name and len(os.fsencode(path / "bin/python")) + 3 > 127 and shlex.quote(name) != name:
    sys.exit("Choose a shorter installation path without shell punctuation.")
try:
    path.mkdir(mode=0o700)
except FileExistsError:
    sys.exit("Choose a new directory. The installation directory already exists.")
except OSError:
    sys.exit("Cannot create the installation directory. Check its parent and permissions.")
print(path)
' "$1")

export TMPDIR="$dir" TEMP="$dir" TMP="$dir" PIP_CONFIG_FILE=/dev/null
# pip can start another pip process to install build dependencies.
export PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
"$python" -I -m venv "$dir"
"$dir/bin/python" -I -m pip --isolated --require-virtualenv --no-cache-dir \
    --disable-pip-version-check install --no-input "$root"
"$dir/bin/python" -I -c '
import shlex, sys
from pathlib import Path
command = [sys.argv[1], "--home", str(Path.home() / ".nexus-packs")]
print("Next, run these commands to initialise a new home and preview the client settings.")
print(shlex.join([*command, "init"]))
print(shlex.join([*command, "connect", "generic"]))
' "$dir/bin/nexus-packs"
