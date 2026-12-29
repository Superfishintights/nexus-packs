# Read a page with Playwright MCP

For a site without an API, Nexus Packs can call an external browser tool. Each
[stdio call](upstream-mcp.md) starts a fresh session. A second call cannot rely on
a tab opened by the first. For a multi-step task, expose one narrow tool that opens
an approved page and returns only the required fields.

A general browser can reach private network services, send data or act as a
signed-in user. Keep personal profiles and credentials separate. Enforce network
limits outside the browser and treat page content as untrusted. Review the
[Playwright MCP security model](https://github.com/microsoft/playwright-mcp/blob/main/SECURITY_MODEL.md)
before enabling access.

## Try an offline page

This Linux example needs Node.js 20 or later, npm, Chromium at
`/usr/lib/chromium/chromium`, and Bubblewrap with user and network namespaces.
Review the [launcher](../examples/browser/launch.sh) and
[fixture](../examples/browser/fixture.ts) first. npm downloads the pinned
[Playwright MCP](https://github.com/microsoft/playwright-mcp) package. The launcher
runs the server and a headless browser without network access or a personal profile.
It loads a sample timetable into a blank page.

From the checkout root, activate the Python environment with Nexus Packs installed.

```sh
lab=$(mktemp -d)
env -i HOME="$lab" PATH=/usr/bin:/bin npm install --prefix "$lab" \
  --ignore-scripts --no-audit --no-fund --no-save --package-lock=false @playwright/mcp@0.0.88
python -m nexus_packs --home "$lab/registry" init --empty
python -m nexus_packs --home "$lab/registry" new browser \
  --mcp-command "$PWD/examples/browser/launch.sh" --arg "$lab/node_modules" > "$lab/browser.json"
python -m nexus_packs --home "$lab/registry" install "$lab/browser.json" --trust
python -m nexus_packs --home "$lab/registry" inspect browser.browser_snapshot
```

Check the input schema before granting access. The optional `filename` can write
a file, so classify this tool as `write`. The example omits that argument.

```sh
python -m nexus_packs --home "$lab/registry" review browser.browser_snapshot --effect write
python -m nexus_packs --home "$lab/registry" grant local browser.browser_snapshot
python -m nexus_packs --home "$lab/registry" list
python -m nexus_packs --home "$lab/registry" call browser.browser_snapshot --args '{}'
```

The profile should list only `browser.browser_snapshot`. The result should contain
`Workshop times` and `Doors open at 09:30`. Navigation, clicks and code execution
remain ungranted. Remove the temporary example with `rm -rf -- "$lab"`.
