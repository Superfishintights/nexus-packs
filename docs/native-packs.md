# Add native Python packs

A native pack is a Python distribution that provides tools to the gateway.
Choose either pack or install both. Both work offline after installation and
accept data from the caller. Neither needs an account or a service key.

| Pack | Operation | Result |
| --- | --- | --- |
| [Tabular](../packs/tabular/README.md) | `tabular.project` | Selected columns from CSV text or flat JSON records |
| [Tabular](../packs/tabular/README.md) | `tabular.group_counts` | Count per distinct combination of columns |
| [Calendar](../packs/calendar/README.md) | `calendar.find_overlaps` | Shared free windows in the requested time zone |

## Install from the release with uv

If you used the main [quick start](../README.md#install-and-try-it), use [uv's additional dependencies](https://docs.astral.sh/uv/concepts/tools/) to install both packs into the same tool environment. The following command recreates that environment. Include any other packages you want to keep using with this gateway. Your installation home holds the registry separately.

```sh
uv tool install --reinstall --with https://github.com/Superfishintights/nexus-packs/releases/download/v1.1.0/nexus_pack_calendar-1.0.0-py3-none-any.whl --with https://github.com/Superfishintights/nexus-packs/releases/download/v1.1.0/nexus_pack_tabular-1.0.0-py3-none-any.whl https://github.com/Superfishintights/nexus-packs/releases/download/v1.1.0/nexus_packs-1.1.0-py3-none-any.whl
nexus-packs providers
nexus-packs install native:tabular native:calendar --trust
nexus-packs grant local tabular.group_counts calendar.find_overlaps --composable
```

Use `install` only for packages that are new to the registry. If you already have a pack, use the [update helper](updates.md#refresh-an-upstream) after changing its wheel. Restart the gateway process to load new Python code.

## Install from a source archive

Use the same Python environment that runs the [gateway](clients.md).
Start from the repository root with that environment active and the default
home initialised. If you use another home, pass `--home DIRECTORY` before
each Nexus Packs subcommand.

**Review the package and its dependencies before installing them.**
A native pack runs Python code with the gateway process's permissions.
The `--trust` flag allows the gateway to load the provider. A profile needs a
separate grant for each operation it can call.

For tabular data, run these commands.

```sh
python -m pip install ./packs/tabular
nexus-packs install native:tabular --trust
nexus-packs grant local tabular.project
nexus-packs grant local tabular.group_counts
```

For shared availability, run these commands.

```sh
python -m pip install ./packs/calendar
nexus-packs install native:calendar --trust
nexus-packs grant local calendar.find_overlaps
```

Add `--composable` to a grant if that profile can use the operation in read
recipes. Restart running clients so they can discover the installed providers.

## Check the result

In a client that uses the `local` profile, ask for `tabular.group_counts` with
these arguments.

```json
{"data": "team,state\nA,open\nA,closed\nB,open", "by": ["team"]}
```

Expect three rows in total, two for team A and one for team B.
For `calendar.find_overlaps`, try two free windows that share an hour.

```json
{
  "calendars": [
    [{"start": "2026-06-01T09:00Z", "end": "2026-06-01T11:00Z"}],
    [{"start": "2026-06-01T10:00Z", "end": "2026-06-01T12:00Z"}]
  ],
  "timezone": "Europe/London",
  "min_minutes": 30
}
```

Expect one window from 11:00 to 12:00 in London, lasting 3,600 seconds.
Each pack's README has a standalone Python example and the input limits.

## Build or extend a pack

Both directories are independent Python 3.11+ projects. From the repository
root, build and test one pack with the following commands. Substitute
`./packs/calendar` for `./packs/tabular` to test the calendar pack.

```sh
python -m pip install build "./packs/tabular[test]"
python -m build ./packs/tabular
python -m pytest ./packs/tabular/tests
```

To add a different pack, use the [tabular project](../packs/tabular/pyproject.toml)
as a template. Register the module under a unique entry point in the
`nexus_packs.providers` group. The entry point name, manifest name and
`source.provider` must match.

```toml
[project.entry-points."nexus_packs.providers"]
tabular = "nexus_pack_tabular"
```

The [provider module](../packs/tabular/src/nexus_pack_tabular/__init__.py)
exports two functions.

- `describe()` returns a format 1 manifest. It lists the pack name, version,
  description, native source and tools. Each tool declares a short name,
  description, input JSON Schema, effect and target. An output schema lets
  the gateway check the result.
- `async invoke(name, arguments)` accepts the short operation name and a
  dictionary. Validate the input, reject unknown names and return a JSON
  value. Check bounds before using data from the caller.

Keep the distribution and manifest versions in sync. When code changes,
publish a new version and review the gateway's proposed changes and grants.
