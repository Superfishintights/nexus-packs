#!/bin/sh
# Use the active project environment for the gateway, never for upstream installs.
set -eu
cd "$(dirname "$0")/.."
umask 077
for command in python bwrap; do
    command -v "$command" >/dev/null || { echo "Missing $command" >&2; exit 1; }
done
bwrap --clearenv --unshare-all --ro-bind /usr /usr --ro-bind /lib /lib \
    --ro-bind-try /lib64 /lib64 --dev /dev -- /usr/bin/git --version
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
HOME="$work" PIP_CONFIG_FILE=/dev/null python -I -m pip --isolated --disable-pip-version-check \
    install --no-input --no-cache-dir --only-binary=:all: --no-compile --no-deps --target "$work/servers" \
    -r tests/integration/requirements-standard-servers.txt
HOME="$work" PIP_CONFIG_FILE=/dev/null python -I -m pip --isolated --disable-pip-version-check \
    install --no-input --no-cache-dir --only-binary=:all: --no-compile --no-deps --target "$work/older" \
    -r tests/integration/requirements-older-servers.txt
NEXUS_PACKS_TEST_SERVERS="$work/servers" NEXUS_PACKS_OLDER_SERVERS="$work/older" \
    PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 \
    python -m pytest -q --basetemp="$work/pytest" -p no:cacheprovider tests/integration/test_standard_servers.py
