# Install, compare and restore tool packs

An operator controls packages and access from the local CLI. A connected client cannot install a package, import a lock or grant itself an operation. Keep the installation home private, including backups.

## Upgrade the gateway

Back up the private installation home and stop its clients and any worker process before changing the environment. For an existing uv installation of the core package, run the following commands.

```sh
uv tool install --reinstall https://github.com/Superfishintights/nexus-packs/releases/download/v1.1.0/nexus_packs-1.1.0-py3-none-any.whl
nexus-packs doctor
nexus-packs update --all --trust
```

Include any optional packs that you previously installed with `--with`. The [two-pack example](native-packs.md#install-from-the-release-with-uv) installs the core and both providers together. If you used a dedicated Python environment, activate it and run `python -m pip install --upgrade` with the same gateway wheel URL. Keep the same installation home. Do not run `init` again.

The gateway 1.1.0 release keeps the demo, calendar and table provider versions at 1.0.0. Existing approvals for unchanged contracts survive the upgrade. Run the last preview only if the installed discovery sources are still trusted. New [worker bindings](worker.md) require separate local approval.

To go back, disable each worker with `nexus-packs worker disable PROFILE`, stop the processes, reinstall the [previous wheel](https://github.com/Superfishintights/nexus-packs/releases/tag/v1.0.0) and verify the original profile with `doctor`. This changes the gateway executable. To revert an individual provider, use [package rollback](#roll-back).

## Start a new pack

`new` prints a versioned JSON definition. It does not start a process or fetch a specification. Inspect the result, edit it as needed and install it from a file. Use a new output filename.

```sh
nexus-packs new inventory --openapi ./inventory.json --base-url-env INVENTORY_URL --api-key-env INVENTORY_KEY --auth-header X-API-Key > inventory-pack.json
nexus-packs new shared --mcp-url https://tools.example.org/mcp --token-env SHARED_TOKEN > team-pack.json
nexus-packs new local-time --mcp-command mcp-server-time --arg=--local-timezone --arg=UTC > time-pack.json
nexus-packs new lint --cli ruff > lint-pack.json
```

Local OpenAPI paths are relative to the source manifest. For executables and scripts prefer absolute paths controlled by the operator. Use environment **names** for credentials, never literal keys. Review what commands can do, including optional switches. Run the next steps only for sources you trust.

```sh
nexus-packs install inventory-pack.json --trust
nexus-packs packages
nexus-packs list --all --pack inventory
```

You can install several packages in one transaction, for example `nexus-packs install github n8n --trust`. If any package fails, the registry keeps its earlier state. Any discovery requests or local program starts that already happened cannot be undone.

Read the specification for each operation. Check its inputs, target and possible effects with `inspect`. When a description alone does not explain side effects, check the upstream service before granting access. Supported effects are `read`, `write`, `destructive`, `admin` and `utility`. Discovered operations start as `unknown`. A packaged native provider can declare an effect. Every non-demo operation still requires an explicit grant.

Use the actual operation and profile names in the following example.

```sh
nexus-packs inspect inventory.list_items
nexus-packs review inventory.list_items --effect read
nexus-packs customize inventory.list_items --description "List item codes and stock counts."
nexus-packs profile create stock
nexus-packs grant stock inventory.list_items --composable
nexus-packs revoke stock inventory.list_items
```

Only mark independent, safe reads `--composable`. This also makes them eligible for opt-in recipes. A changed review classification cancels prior grants. Re-grant without `--composable` to allow ordinary calls only. `review --expect FINGERPRINT` refuses a tool that no longer matches the admin fingerprint printed by `inspect`.

## Refresh an upstream

| Source | What the helper checks |
| --- | --- |
| OpenAPI | Reads the configured file or URL, resolves local references and rebuilds operation contracts. |
| MCP | Opens a new session, checks the whole paged tool listing, schemas and annotations. |
| CLI | Checks the executable path, binary digest, version and supported command metadata. |
| Python | Reads the installed provider's version and current manifest in a new CLI process. |

```sh
nexus-packs update inventory --trust
nexus-packs update inventory --trust --apply --expect CANDIDATE_DIGEST
nexus-packs history inventory
nexus-packs diff inventory --revision PREVIOUS_NUMBER
nexus-packs inspect inventory.list_items --revision PREVIOUS_NUMBER
```

Use the preview's `candidate` value in place of `CANDIDATE_DIGEST`. To move to a different specification or endpoint, include `--manifest replacement.json` on both commands. The package name must match. The diff lists field paths and selected constraints. At most 100 field changes are shown per package. Use the saved contracts to inspect details. The upstream version and the local revision number are different. Revision numbers are shared across packages.

For a set of trusted sources, `nexus-packs update --all --trust` previews every installed package and `nexus-packs update --all --trust --apply` refreshes them in one transaction. A failed discovery, empty catalogue, invalid input or concurrent replacement aborts that set. An identical refresh creates no revision. Run the helper when you choose. There is no installed timer.

Grants are tied to operation fingerprints. New or changed operations remain unavailable until reviewed and granted. Retained local descriptions never grant permission. Removing a tool cancels access, even if a later revision restores it. Inspect the upstream description alongside any custom text. A contract check cannot catch a behavioural change that left metadata and pinned identifiers unchanged.

## Roll back

Use `nexus-packs history NAME` to find the previous revision. Restore any matching upstream executable or native wheel, then run `nexus-packs rollback NAME --revision NUMBER`. For a remote provider confirm the old contract still exists. Review and grant changed operations again. The registry can restore a previous description of a remote service. It cannot change that service, recall a message or undo a write.

`nexus-packs remove NAME` deactivates a pack and clears affected grants. Revisions remain available for rollback. If a call times out or the result is uncertain, check the provider before retrying.

## Move an installation

To make a private copy with the local OpenAPI files included, use a new directory.

```sh
nexus-packs export --bundle ./team-bundle
nexus-packs --home ./other-home init --empty
nexus-packs --home ./other-home apply ./team-bundle/nexus-lock.json --trust
```

The destination starts with **no grants**. To reproduce reviewed permissions and improvement settings on an equivalent, trusted installation, inspect the lock first and add `--accept-grants` to the first apply command. Applying requires a fresh empty registry. A mismatched contract aborts the entire import. No usage records, client identities, generated jobs or environment variable values are exported.

`nexus-packs export` alone prints the configuration and may contain absolute paths. The bundle copies local specifications as supplied. Both forms can contain sensitive paths, arguments, internal API descriptions or operator notes. **Inspect and protect them.** Do not put them in a public repository. Install necessary programs and native packages independently. Provision fresh credentials at the destination. For a different host, OS, provider version or binary path, install from a locally adapted source manifest and review it again if its fingerprint changes.
