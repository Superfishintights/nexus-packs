# Nexus Packs

Give coding assistants and other MCP clients one place to find and run the tools you choose. Connect an API, a local program, a Python package or another MCP server. Use different profiles for different clients, and review what changed before you update a package.

**[Install](#install-and-try-it) · [Connect a client](docs/clients.md) · [Add tools](#choose-a-source) · [Automatic handoff](docs/worker.md) · [Share a server](docs/deployment.md) · [Releases](https://github.com/Superfishintights/nexus-packs/releases)**

## Install and try it

Use Python 3.11 or newer. With [uv](https://docs.astral.sh/uv/), install the versioned wheel in its own environment.

```sh
uv tool install https://github.com/Superfishintights/nexus-packs/releases/download/v1.1.0/nexus_packs-1.1.0-py3-none-any.whl
nexus-packs init
nexus-packs doctor
nexus-packs call demo.stats --args '{"text":"blue sky"}'
```

Expect `{"result":{"characters":8,"lines":1,"words":2}}`. The demo needs no account, model subscription or listening port. Run `init` once per installation. Use `init --empty` to start without the demo tools. If the command is missing after installation, see the [uv tool directory guide](https://docs.astral.sh/uv/concepts/tools/#the-tool-executable-directory).

Without uv, download the [source archive](https://github.com/Superfishintights/nexus-packs/releases/tag/v1.1.0) and use the guide for [Windows](docs/windows.md) or [Linux and macOS](docs/clients.md#install-and-initialise). On Windows PowerShell you can avoid command-line JSON quoting with `'{"text":"blue sky"}' | nexus-packs call demo.stats --args -`.

Already on 1.0.0? Stop the gateway first and follow [the upgrade steps](docs/updates.md#upgrade-the-gateway). Your current tools and permissions stay in the installation home. Workers are off until you enable one.

### Let an agent use the demo

```sh
nexus-packs connect codex
```

This prints a configuration fragment. Review it, add it to your client, then start a fresh session. Ask the agent to count the words in `blue sky` using the demo tool. Substitute `claude-code`, `claude-desktop`, `vscode`, `pi`, `t3` or `generic` for your [client](docs/clients.md). Nothing edits a client configuration automatically.

See the [agent guide](docs/agent-guide.md) for reusable client instructions and a worked example.

The default **compact** interface exposes four tools. Search with short keywords, inspect the chosen definition, then invoke it. A batch groups up to eight independent reads that the operator marked composable. For clients that work better with individual schemas, use `nexus-packs connect generic --surface direct`.

## Choose a source

| Source | First step |
| --- | --- |
| Built-in examples | Run `nexus-packs catalog` for the offline demo, GitHub, n8n and Ruff. Inspect one with `nexus-packs catalog n8n`. |
| OpenAPI or a documented HTTP API | [Import a local or hosted specification](docs/openapi.md), including an n8n example and a small hand-written API. |
| Local or remote MCP server | [Connect over stdio or Streamable HTTP](docs/upstream-mcp.md). [Try Git and Time](docs/standard-servers.md) in isolation. |
| Command-line program | [Select trusted commands and named flags](docs/cli-tools.md) from structured metadata or supported help tables. |
| Python package | [Install the separate calendar and table packs](docs/native-packs.md) or build your own provider. |
| A website without an API | [Try a browser MCP server](docs/browser-tools.md) against an offline example page. |

For example, to read public repository metadata, inspect the built-in source, review one operation and grant it to a new profile.

```sh
nexus-packs catalog github
nexus-packs install github --trust
nexus-packs inspect github.repository
nexus-packs review github.repository --effect read
nexus-packs profile create developer
nexus-packs grant developer github.repository
nexus-packs call github.repository --profile developer --args '{"owner":"python","repo":"cpython"}'
nexus-packs connect generic --profile developer
```

The read sends the public owner and repository names to the [GitHub REST API](https://docs.github.com/en/rest/repos/repos). Other profiles gain no access. A new profile starts empty. Use `nexus-packs list --all` to see the administrative inventory and `nexus-packs list --profile developer` to see what this client can use.

**Review a source before passing `--trust`.** Discovery may contact an endpoint, start a local program or import Python. A local provider runs with your operating system permissions. Keep secrets in environment variables or a secret manager. Profiles limit gateway calls. Use separate operating system accounts or containers when people must not share host access. See [security boundaries](SECURITY.md).

## Keep installed tools current

For an n8n installation, review [the source and credentials guide](docs/openapi.md#discover-the-public-n8n-api), then run `nexus-packs install n8n --trust` once. Installing a package grants no access. Each time you want to refresh the tool definitions, run the preview and inspect it before applying.

```sh
nexus-packs update n8n --trust
nexus-packs update n8n --trust --apply
nexus-packs history n8n
```

Preview lists added, changed and removed operations, including field-level differences. Apply replaces the catalogue atomically. New or changed tools need fresh review and grants. Unchanged tools keep their permissions. You can pin the preview digest and [roll back a revision](docs/updates.md). The helper updates gateway definitions. Manage upstream software separately.

## Let repeated work teach the gateway

Enable this per profile if you want the gateway to learn from usage.

```sh
nexus-packs improve configure local --mode auto --threshold 3
nexus-packs improve report local
```

After repeated successful sequences, Nexus Packs can build and benchmark a reusable **read recipe**, expose it to that profile and retire it after failures, slowdowns or a grant change. Each use supplies fresh inputs. Only approved composable reads qualify. The learner stores names, counts, timings and sizes, leaving arguments and results out of its history. It runs as work arrives and needs no background service.

[Try the recipe walkthrough](docs/improvement.md) for ordinary combinations of reads.

### Build a missing calculation automatically

An optional [local worker](docs/worker.md) picks up recurring scripts, expensive calls and failures as activity arrives. Start with `nexus-packs worker example ./example --family`. One reviewed rule can cover multiple calculations. For example, the worker can learn separate tools for open and closed work, check each against a trusted script on unseen examples, and publish each successful calculation only to that profile.

The included worker runs locally without a model account. You can plug in a coding agent through [a small JSON interface](docs/worker.md#connect-a-coding-agent). Only a bounded calculation on the caller's data can pass automatic promotion. The gateway cannot execute generated code or grant itself access to a new provider.

## Run it where the data belongs

* **Local** works over stdio. Keep the registry under a private home. Use `--home DIR` before any command to isolate installations.
* **Shared** uses authenticated Streamable HTTP. Separate bearer credentials select profiles. The gateway can run in a container behind a TLS proxy.
* **Hybrid** combines local tools with a remote profile. Keep credentials and local file access on the machine that needs them.

See [deployment and Cloud Run](docs/deployment.md), [moving an installation](docs/updates.md#move-an-installation), [tests and measurements](docs/verification.md), [contributing](CONTRIBUTING.md) and the [MIT licence](LICENSE).
