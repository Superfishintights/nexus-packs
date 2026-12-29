# Connect an MCP server

Nexus Packs can start a local server over standard input and output (stdio) or connect to a Streamable HTTP endpoint. Each pack exposes the server's tools. Resources, prompts and interactive authorization are outside this adapter's scope.

## Try a local server

Activate the environment where you installed Nexus Packs. From the repository root, run `nexus-packs init` once if you have no registry. Inspect the [example server](../examples/mcp/server.py) and [stdio definition](../examples/mcp/stdio.json) before you use `--trust`. Discovery starts the configured program with your operating system permissions.

```sh
nexus-packs install examples/mcp/stdio.json --trust
nexus-packs inspect counter.count_words
nexus-packs review counter.count_words --effect read
nexus-packs grant local counter.count_words
nexus-packs call counter.count_words --args '{"text":"three short words"}'
```

The result contains `{"words":3}`. The example resolves `python` from your path and the script from the gateway's working directory. Keep the repository root as the working directory for this example. In a service, use absolute paths to a trusted executable and script. On Windows, specify the native `.exe` filename.

To test the same tool over HTTP, run `python examples/mcp/server.py --http` in another terminal. Wait for the server to listen on `127.0.0.1:18765`. Run the commands above with [`examples/mcp/http.json`](../examples/mcp/http.json) and `counter-http.count_words`. Stop the server with Ctrl+C.

## Configure a source

Copy either definition and edit its `name`, `version`, `description` and `source`. Give each integration its own pack name. Both source types accept an optional integer `timeout_seconds` from 1 to 300. The default is 30 seconds.

### Stdio

```json
{
  "kind": "mcp",
  "transport": "stdio",
  "command": "/opt/tools/bin/python",
  "args": ["/opt/tools/inventory.py"],
  "env": {"INVENTORY_TOKEN": "WAREHOUSE_READ_TOKEN"}
}
```

The adapter passes the fixed argument list directly to the executable. Tool input travels in MCP messages. There is no shell expansion or argument substitution. The child gets the system path, the Windows system root where available, and only the additional variables you map in `env`. In this example the gateway reads `WAREHOUSE_READ_TOKEN` and gives its value to the child as `INVENTORY_TOKEN`. Both `args` and `env` can be omitted.

A local process can still read files and use the network under its own account. Use a restricted account or isolate the server if it needs fewer permissions. See the [Git and Time examples](standard-servers.md) for an isolated test.

### Streamable HTTP

```json
{
  "kind": "mcp",
  "transport": "streamable_http",
  "url": "https://tools.example.org/mcp",
  "bearer_token_env": "WAREHOUSE_READ_TOKEN"
}
```

Use the final endpoint URL, including any required trailing slash. The adapter refuses redirects, URL credentials, query strings, fragments and compressed responses. It ignores proxy settings from the environment. HTTPS is required except for `localhost` and literal loopback addresses. Omit `bearer_token_env` when the server needs no bearer token.

Keep credentials out of definitions, URLs and arguments. The registry stores definitions. Configure referenced environment variables for discovery and for the running gateway. The adapter resolves them at connection time and rejects missing or empty values.

## Review updates and failures

Discovered tools start with an unknown effect, even when a server advertises a read-only hint. Review the actual behavior before granting access. Long or incompatible names get a stable suffix derived from the original name. Use `nexus-packs list --all` to see the resulting names.

Every call opens a fresh session, reads all pages and checks the selected tool's name, descriptions, schemas, annotations and execution hints against the reviewed contract. A changed or missing tool blocks the call. This check cannot detect behavior changes behind identical metadata. Pin the upstream software and control who can change its endpoint or executable.

```sh
nexus-packs update counter --trust
nexus-packs update counter --trust --apply
```

Inspect the proposed changes before running the second command. Review and grant any changed tools again. A registry rollback restores the recorded definition and tool metadata. It cannot restore a remote server or an executable.

The adapter returns structured output directly and validates it against any declared output schema. For a tool with no structured output or output schema it returns `{"content":[...]}` with the MCP content blocks. It never follows links in tool results. Treat tool descriptions and results as untrusted data.

The adapter limits each session to 100 listing pages, 4,096 tools and 8 MiB of incoming message data. Tool arguments are limited to 256 KiB and returned data to 1 MiB. The timeout covers startup, discovery and the call. Cleanup can take extra time. If a reply is lost, a timeout occurs or the result fails validation, the server may already have acted. The adapter sends a tool call once. Check the upstream state before you retry.
