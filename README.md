# Nexus Packs

Connect APIs, command-line tools, Python packages and MCP servers to one gateway. Review each operation, then choose which clients can use it.

Looking for `nexus install sonarr`? The [Nexus Docker gateway](https://github.com/Superfishintights/nexus#start-with-docker) ships those integrations. This project uses the separate `nexus-packs` command and registry.

## Install and try it

Use Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). This demo runs locally without an account or API key.

```sh
uv tool install https://github.com/Superfishintights/nexus-packs/releases/download/v1.1.0/nexus_packs-1.1.0-py3-none-any.whl
nexus-packs init
nexus-packs doctor
nexus-packs call demo.stats --args '{"text":"blue sky"}'
```

The last command should return the following result.

```json
{"result":{"characters":8,"lines":1,"words":2}}
```

Run `init` once. Use `init --empty` for a registry without demo tools. If your shell cannot find the command, check [uv's executable directory](https://docs.astral.sh/uv/concepts/tools/#the-tool-executable-directory).

For other installation options, see [Windows](docs/windows.md), [Linux and macOS](docs/clients.md#install-and-initialise) or [upgrading an existing installation](docs/updates.md#upgrade-the-gateway).

## Connect a client

```sh
nexus-packs connect codex
```

This prints a configuration snippet. Review it, add it to your client and start a fresh session. Ask it to use `demo.stats` to count the words in "blue sky". It should return two words.

See [client setup](docs/clients.md) for Claude Code, Claude Desktop, VS Code, Pi, T3 and other MCP clients. The [agent guide](docs/agent-guide.md) covers search, inspection, calls and batches.

## Choose a source

```sh
nexus-packs catalog
nexus-packs catalog github
```

These commands list the built-in options and show the GitHub definition. Review the source before using `--trust`. Discovery can contact a server, import code or launch a local process with your operating system permissions.

| What you have | Guide |
| --- | --- |
| OpenAPI definition or HTTP API | [Import an API](docs/openapi.md) |
| Another MCP server | [Connect a server](docs/upstream-mcp.md) or [try Git and Time](docs/standard-servers.md) |
| Command-line program | [Select commands and flags](docs/cli-tools.md) |
| Python library | [Install or build a native pack](docs/native-packs.md) |
| Website without an API | [Try a browser server](docs/browser-tools.md) |

### Grant access to a single operation

After reviewing the GitHub source, install it and inspect the operation that reads public repository metadata.

```sh
nexus-packs install github --trust
nexus-packs inspect github.repository
```

Installing a pack grants no permissions. If the definition matches your intended use, classify the read, create a profile and grant that operation only.

```sh
nexus-packs review github.repository --effect read
nexus-packs profile create developer
nexus-packs grant developer github.repository
nexus-packs connect generic --profile developer
```

## Keep installed tools current

Preview updates before applying them. For the example above, run the following.

```sh
nexus-packs update github --trust
```

Inspect added, changed and removed operations. After review, use `nexus-packs update github --trust --apply` to apply the update. New and changed operations require a fresh review and grants. See [updates, history and rollback](docs/updates.md).

## More options

- [Reuse repeated reads](docs/improvement.md) and [test a local improvement worker](docs/worker.md). These features are opt-in.
- [Host a shared gateway](docs/deployment.md) with separate credentials and profiles.
- Read the [security boundaries](SECURITY.md), [verification guide](docs/verification.md), [release notes](CHANGELOG.md) and [contributing guide](CONTRIBUTING.md).

[Releases](https://github.com/Superfishintights/nexus-packs/releases) · [MIT licence](LICENSE)
