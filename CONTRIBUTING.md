# Contributing

Use a clean virtual environment with Python 3.11 or later. From the project root, install the core test dependencies and the two independent example packages.

```sh
python -m pip install -e '.[test]' ./packs/tabular ./packs/calendar
python -m pytest tests packs
ruff check .
ruff format --check .
```

The normal suite uses temporary directories, in-memory clients and loopback fixtures. The optional [reference server check](docs/standard-servers.md) requires Linux and downloads pinned server wheels. See [verification](docs/verification.md) for the remaining checks.

Keep provider-specific code in a pack when possible. Supply an explicit version, a short description, input schemas and the narrowest useful operations. See the [provider interface](docs/native-packs.md). Explain the effect of optional inputs. Add examples for successful use, denied access, a failed provider, a changed contract and rollback.

Before submitting a change, review every staged file, including fixtures. Do not include personal data, API responses, credentials, private configuration, build environments or runtime databases. Use synthetic examples. Include provenance and redistribution rights for any third-party material.

Describe the user-visible result and the checks you ran. Identify untested platforms. For changes to discovery or execution, compare the same workloads before and after and include regressions. For sensitive findings follow [the private reporting policy](SECURITY.md).

## Build release assets

Use a clean, reviewed source snapshot. The build runs the project's packaging code locally. A release directory must be new and outside the source directory.

```sh
python -m pip install build 'hatchling>=1.27' twine
python scripts/build-release.py ../release-assets
```

The script builds the gateway and every package under `packs/` with its own version, checks the archives and metadata, and writes `catalog.json` and `SHA256SUMS`. It does not publish or upload files. Inspect the contents, scan for secrets, install into an empty environment and test the exact artifacts before attaching them to the matching tag.
