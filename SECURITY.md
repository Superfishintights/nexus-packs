# Security and trust

Use the [private reporting form](https://github.com/Superfishintights/nexus-packs/security/advisories/new) for a suspected security issue. Include the release, platform and smallest synthetic reproduction. Leave out credentials, private endpoints, logs and real provider data. Do not post sensitive reports in public issues.

## What the gateway checks

- An installation has a local registry. A profile starts with no privileges, except the default demo grants in a fresh standard home. A changed operation loses its prior grants. The gateway rechecks after queueing work.
- Compact and direct MCP clients receive only their profile's tools. Local administrative commands, readers of the registry and native provider code are trusted. Anyone who can launch arbitrary processes under the gateway account can work outside its controls.
- Only explicitly composable reads can participate in a batch or a generated recipe. Declaring an effect is an operator decision. Reads can disclose data, incur costs or have hidden side effects. Review optional parameters and the destination as well as the operation name.
- Learning is optional. It uses metadata and synthetic inputs. External job labels and tool names can themselves be sensitive. Protect the entire installation directory, configuration exports, backup copies and client settings. A recipe does not carry the caller's original data.
- The public service returns a generic failure on a provider exception. It never automatically resends a failed operation. Verify the outcome of a timeout before retrying a change. Do not assume an HTTP error proves an upstream change did not happen.

## What requires isolation

- Inspect every package and endpoint before using `--trust`. Native Python providers run in the gateway process. Local CLI and MCP programs run with the host account's access. A temporary working directory and a minimal environment do not sandbox a program. Pin trusted releases and use separate OS accounts, containers and network policy as required.
- Keep secrets in referenced environment variables. Do not put sensitive values in URLs, arguments, descriptions, examples or specifications. The gateway cannot reliably recognise secrets embedded in arbitrary text. Native code can read the process environment. Credentials for untrusted providers belong in separate processes with independent identities.
- Treat upstream descriptions, schemas and results as untrusted data. An endpoint or executable can change behaviour without changing a visible contract. This includes API specification URLs. Use reviewed hosts, network egress controls and explicit updates.
- A credential grants the full set of operations in its bound profile. The HTTP service requires bearer credentials. Use TLS outside loopback, protect the proxy and control who can issue requests. Rotate secrets and restart the service after exposure. For private environments use [the deployment guide](docs/deployment.md).
- Pin your interpreter, wheels and dependencies where repeatable deployments matter. Verify the published checksums against the intended release. Checksums detect changes to files. They do not establish who published them.

## Local coding workers

An operator can explicitly enable [worker handoff](docs/worker.md). A worker, reference command and any coding service they contact are trusted by that operator. The gateway pins file contents, sets a temporary working directory, restricts inherited environment variables and limits time and output. An executable still has the host account's access, including files and network. Use a restricted account or isolated runtime. Protect the executable, its libraries, absolute file arguments and policy against replacement. The pin cannot cover imported dependencies, scripts inside argument strings or behaviour behind a network service.

Scope rules to the smallest useful set of public-safe labels. They can trigger a job after repeated observations. Do not route a label into a shell, filesystem path or code evaluator. Only a closed calculation can be promoted, after checks on synthetic data. A different program, API, browser action or permission requires a separate decision. Treat private examples as sensitive even when the task name looks harmless. The worker and reference protocol receive only operator-approved fixtures and selected metadata. The included example bridge contacts no external services.

Disable the binding to withdraw its active tools. A process already running might finish. Reconcile interrupted work using the job identifier before allowing a retry.
