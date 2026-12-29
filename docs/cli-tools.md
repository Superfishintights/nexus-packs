# Wrap a command line program

A CLI pack turns selected commands on the gateway machine into tools with named
inputs. A client can supply those inputs only. The pack author chooses the
executable, fixed arguments and commands.

## Try Ruff

Use an initialised registry. For a new installation, run `nexus-packs init` once.
Install Ruff in the gateway environment. Check which executable the gateway will
use. Read the [example pack](../examples/cli/ruff.json) before you run it.
It selects only the version command and the list of linters. It excludes commands that edit
files or clear caches.

```sh
command -v ruff
ruff --version
nexus-packs install examples/cli/ruff.json --trust
nexus-packs list --all
nexus-packs inspect ruff.version
```

Discovery **runs local code** before a profile can call any tool. Use `--trust`
only if you trust the executable and have checked that its version and help
probes are safe. For example, some programs ignore `--help` and perform their
usual action.

Each discovered tool starts with an unknown effect. Check that the version
command only reads information. Grant just that command to the local profile.

```sh
nexus-packs review ruff.version --effect read
nexus-packs grant local ruff.version
nexus-packs call ruff.version --args '{"output-format":"json"}'
```

The tool passes `version --output-format json` to Ruff. It returns standard
output as text. The other tool, `ruff.linter`, still needs its own review and
grant. The example works with Ruff 0.15.10 and 0.17.8.

## Choose a source

Use these fields in the pack's `source` object.

| Field | Meaning |
| --- | --- |
| `kind` | Set to `"cli"`. |
| `executable` | Absolute path or bare name. A bare name uses absolute directories from the gateway's search path. Use an absolute path when more than one copy exists. |
| `args` | Fixed list of public arguments placed before every probe and command. Defaults to `[]`. |
| `version_args` | A probe that prints one version line. Defaults to `["--version"]`. |
| `include` | Map command paths to the parameters you want. Omit it to inspect all supported commands and options. |
| `spec_args` | A probe for a structured specification. Omit it to use `--help`. |
| `env` | Map child variable names to host variable names. Only the final command gets these values. |
| `timeout` | Seconds per process, from 0.1 to 60. Defaults to 10. |

For example, `"include": {"data list": ["--limit"], "status": []}`
selects `data.list` with one input named `limit` and `status` without inputs.
Use an empty key for the top-level command, which becomes `run`. Keep the two
leading hyphens in the selection. Omit them in tool calls. An empty input
list still lets the command run with its defaults.

An explicit selection must match the program exactly. If any selected command
or input disappears or uses unsupported syntax, discovery and calls fail.
Check the spelling and the current help or specification. Without `include`,
an update lists removed commands and marks commands with removed options as
changed.

### Read help tables

The adapter runs the version probe and reads `--help` at the root and along
selected command paths. It recognises English `Usage:` lines and indented
tables such as `Commands:`, `Subcommands:`, `Options:` and `Flags:`.
It wraps leaf commands, including nested commands up to four words deep.
One scan allows 64 help probes. Narrow `include` for large programs.

Simple flags become booleans. True adds the flag and false omits it.
Options with one clear placeholder, such as `--name TEXT` or `--name <TEXT>`,
take a string. An option shown as `--size=NUMBER` keeps its equals sign.
The parser skips short-only flags, ambiguous forms such as
`--reason[=<TEXT>]`, and common credential flags. It records recognised
unsupported long flags under `target.skipped_flags`. Unrecognised layouts
can hide commands or options. Review the resulting input schema.

Help tables cannot reliably describe required arguments, default actions,
conflicting flags or repeated options. The adapter skips recognised required
positional forms and exposes no free-form argument list. Use a small trusted
wrapper for programs that need more precise contracts.

### Supply a structured specification

The [catalog example](../examples/cli/catalog.py) implements a version probe,
a JSON specification and a lookup. Run it on a system with Python 3 and
inspect its output.

```sh
python examples/cli/catalog.py --version
python examples/cli/catalog.py --spec
python examples/cli/catalog.py lookup --units imperial ruler
```

To wrap this program, make a copy of the Ruff pack with a new name and
description. Replace its source with the following object. Set `executable`
to the absolute path of your executable copy of `catalog.py`. On Windows,
set `executable` to the absolute path of `python.exe` and add
`"args": ["C:/tools/catalog.py"]` with your script's actual path.
Keep that script fixed and trusted.

```json
{
  "kind": "cli",
  "executable": "/opt/tools/catalog.py",
  "spec_args": ["--spec"],
  "include": {"lookup": ["item", "--units"]}
}
```

The probe must print one JSON object in this format.

```json
{
  "schema": 1,
  "commands": [{
    "path": ["lookup"],
    "description": "Find an item and show its length.",
    "positionals": ["item"],
    "options": {"--units": {"type": "string", "enum": ["metric", "imperial"]}},
    "output": "json"
  }]
}
```

Each command needs a path and description. Use `[]` for the root path.
Options support `boolean`, `integer` from 0 to 2147483647, or `string`.
An option can include a description. An integer or string option can set
`"required": true`. A string can list allowed values in `enum`. Each positional
is a required string. Options precede positionals, which follow the declared
order. With `"output": "json"`, Nexus Packs parses the result as JSON. Otherwise
it returns text. The specification supports up to 64 commands.

## Check an upgrade

After replacing the program, preview the difference. Apply it only after you
review the affected commands.

```sh
nexus-packs update ruff --trust
nexus-packs update ruff --trust --apply
nexus-packs history ruff
```

Each tool records the resolved path, executable digest, version, source settings
and command interface. Before a call the adapter checks the current program and
probes the selected interface again. An executable or version change affects
every tool in the pack. A help change can also trigger review even when the
version stays the same. Review changed tools and grant access again.

A rollback restores pack metadata only. **Restore the matching program at
the same path first.** Then select the matching revision, for example
`nexus-packs rollback ruff --revision 1`. Review its access before calling it.
The checks cannot detect every change to imported libraries, external
configuration, interpreter scripts or remote services.

## Limit access

* Run the gateway with only the permissions the program needs. Each invocation
  has a temporary working directory and home, closed standard input and a small
  environment. Windows retains its system directory and uses a temporary profile
  and temporary folders. A program can still access files and networks as the
  gateway user.
* Never expose a shell, interpreter or option that executes caller-supplied code.
  The adapter passes literal arguments. It rejects inputs starting with a dash,
  whitespace or `@`, and limits strings to 4096 characters. A program can still
  interpret a value as a path, URL or query.
* Keep credentials out of arguments and pack files. Use variable names such as
  `"env": {"SERVICE_TOKEN": "CATALOG_TOKEN"}`. A missing variable blocks the call.
  The adapter rejects literal echoes of configured values. Only use programs
  that keep credentials out of their output, including encoded forms.
* Each process must exit successfully and return UTF-8 text. Standard output
  and error share a 1 MiB limit. The caller receives no standard error. On a
  timeout or output overflow the adapter stops the process and, on POSIX, its
  process group. Use operating system isolation for untrusted dependencies.
