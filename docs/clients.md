# Connect a local client

Your client starts Nexus Packs as a child process and exchanges Model Context
Protocol (MCP) messages over standard input and output (stdio). You do not need
to start a separate server, open a port or supply a key for the demo.

## Install and initialise

On Windows, follow the [PowerShell guide](windows.md). On Linux or macOS,
extract the [source archive](https://github.com/Superfishintights/nexus-packs/releases)
and open a terminal in the directory that contains `pyproject.toml`. Use Python
3.11 or later with `venv` and an internet connection for the dependencies.

```sh
sh scripts/install.sh "$HOME/nexus-packs-venv"
np="$HOME/nexus-packs-venv/bin/nexus-packs"
"$np" init
"$np" connect generic
```

The installer creates a new Python environment. Its parent directory must
exist. Use a simple installation path. Some Python launchers interpret dollar
signs, backticks, double quotes and backslashes in the environment path. The
installer rejects those characters before it creates the directory.
To pick a different Python, set `PYTHON=/path/to/python3` before the
install command. The installer leaves your shell profile and client settings
alone. You can run the executable by its full path in any new terminal.

`init` creates the default home at `~/.nexus-packs`. This directory holds the
gateway's data and settings. `connect` **only prints** the settings for your
client. It defaults to the `local` profile, the server name `nexus-packs` and the
`compact` surface. Compact mode groups operations behind a few discovery and
invocation tools. Use `--surface direct` to list individual tools instead.

## Choose your client

Run the matching command below. Review the executable and home paths in the
output. Both must be accessible on the machine where the client starts the
server. A remote development environment may use a different machine.

For JSON, merge the single named entry into the existing `mcpServers` or
`servers` object. For TOML, add the table once. If the name is already in use,
choose another with `--name`. Keep other entries intact. Leave credentials
out of the fragment and keep machine-specific settings out of shared projects.

### Codex

```sh
"$np" connect codex
```

Add the printed `[mcp_servers.nexus-packs]` table to `~/.codex/config.toml`.
For a trusted project you can use its `.codex/config.toml`. Start a new session.
Check `codex mcp list` and inspect the tools with `/mcp`.
See [Codex MCP configuration](https://developers.openai.com/codex/mcp/).

### Claude Code

```sh
"$np" connect claude-code
```

`claude` is an alias. Review the printed `claude mcp add` command, then run it
in the project where you want the server. It uses local scope for your account
in that project. Use a POSIX shell on Linux or macOS and PowerShell on Windows.
Start Claude Code and check `/mcp`.
See [Claude Code MCP scopes and commands](https://code.claude.com/docs/en/mcp).

### Claude Desktop

```sh
"$np" connect claude-desktop
```

Open **Settings > Developer > Edit Config**. Merge the entry into
`claude_desktop_config.json`. Quit the application completely and reopen it.
Check the available tools in a new conversation.
See the [local server guide](https://modelcontextprotocol.io/docs/develop/connect-local-servers).

### Visual Studio Code

```sh
"$np" connect vscode
```

Use **MCP: Open User Configuration** from the command palette. Merge the
`servers` entry into the editor's `mcp.json`. Use **MCP: List Servers** to
inspect and start the server. Review the command before trusting it.
See [VS Code MCP configuration](https://code.visualstudio.com/docs/agents/reference/mcp-configuration).

### Pi

```sh
"$np" connect pi
```

In a version with [built-in MCP support](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/mcp.md),
merge the entry into `~/.pi/agent/mcp.json`. Run `/reload` and then `/mcp` in Pi.
A trusted project's `.pi/mcp.json` can override a user entry with the same name.

If your version lacks `pi mcp`, upgrade or use a compatible bridge. For example,
the third-party [Pi MCP Adapter](https://pi.dev/packages/pi-mcp-adapter) can
read the same fragment in `~/.config/mcp/mcp.json`. Review the extension and its
version requirements first. It can replace Pi's built-in MCP support. Nexus
Packs does not install an extension.

### T3 Code

```sh
"$np" connect t3
```

On the intended T3 Code environment, open **Settings > Tools** and enter the
command and each argument separately. Use the server settings for your target environment.
A shared entry can reach multiple agents. For narrower access, select a
project first or configure just the underlying client. Avoid registering the
same server twice. Start a new agent session.

T3 Code reserves `t3-code` and `t3-code-direct`. Its
[server guide](https://github.com/pingdotgg/t3code/blob/main/docs/user/tools.md)
lists which agents receive shared entries. Configure Pi separately.

### Other local clients

```sh
"$np" connect generic
```

`stdio` is an alias. Use the JSON directly for clients that accept
`mcpServers`. Otherwise select stdio, set the executable to the value of
`command` and copy each member of `args` as one argument, in order.
A client that only accepts a remote URL cannot use this launch configuration.

## Check the connection

With a new default home, ask the client to **use the Nexus Packs demo stats
tool on the exact text `blue sky`**. Inspect the tool call and result. Expect
one line, two words and eight characters. If the client only reports that it
saved the server, check that the executable exists and that the server process
can read the selected home. Desktop clients may have a different `PATH` from
your terminal. Use the full path to the executable.

## Keep two setups separate

Give each home a different directory and each client entry a different name.
The profile selects permissions within that home. Create the home before
trying to use it.

```sh
"$np" --home "$HOME/nexus-sandbox" init
"$np" --home "$HOME/nexus-sandbox" connect codex --name sandbox --profile local
```

A separate home keeps settings apart. A process that can read both directories
can still access both. Use separate operating system accounts when clients need
different file access.

To disconnect, remove only the named entry in your client and restart its
session. Keep your home directory if you plan to reconnect. If you move to a
new Python environment, regenerate the settings with its executable.
