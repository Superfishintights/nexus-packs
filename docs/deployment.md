# Choose a deployment

| Setup | Where tools run | Listener | Where state lives |
| --- | --- | --- | --- |
| Local stdio | Under the client account | None | A private directory on that machine |
| Shared HTTP | On a server or in a container | Private HTTPS endpoint | One registry on a persistent local disk |
| Hybrid | Some on the client, others behind a remote profile | Only the remote server | Independent installations with separate credentials |
| Stateless cloud | In each service instance | Managed HTTPS ingress | Rebuilt from the same reviewed configuration at startup |

## Local and restricted computers

A local client can run `nexus-packs serve --profile local` as its child process. The process reads and writes MCP messages over [stdio](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports). An API provider may still need outbound network access. Check your organisation's policies for installing software, running subprocesses, processing data and using models. A local transport does not keep results away from the client's model provider.

Use [client setup](clients.md) for an ordinary laptop. If public downloads are restricted, use an approved package mirror or prepare a wheel directory on a connected machine with the **same platform, Python and CPU architecture**. Download the release wheels first and verify their checksums. For a Python virtual environment, the following example prepares a directory on one system and installs it on another.

```sh
python -m pip download --only-binary=:all: --dest wheelhouse ./nexus_packs-1.1.0-py3-none-any.whl
# Transfer the reviewed wheelhouse through your approved process.
python -m pip install --no-index --find-links=wheelhouse nexus-packs==1.1.0
```

Keep testing and production separate with `nexus-packs --home DIRECTORY ...`. Run the gateway as an account with only the necessary file and network access. Profiles enforce gateway access, but anyone with access to the registry can administer it. Do not give untrusted clients a shell on the gateway host.

## Shared Streamable HTTP

Use a private host with Python and the gateway installed. The server listens at `/mcp`. Start with the offline demo on loopback. The sample generates a temporary credential without printing it. For a real service supply a different random secret for each profile through your secret manager.

```sh
nexus-packs --home ./shared init
nexus-packs --home ./shared profile create reports
nexus-packs --home ./shared grant reports demo.stats --composable
export REPORTS_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
nexus-packs --home ./shared serve --transport http --surface direct \
  --credential reports=REPORTS_TOKEN --host 127.0.0.1 --port 8080
```

Pass another `--credential PROFILE=ENV_NAME` for each additional profile. Credentials must be distinct, at least 32 printable ASCII characters and contain no spaces. The incoming bearer credential selects the profile. Clients cannot submit another profile in tool arguments. Give each client the **value** through a secure channel and use its supported bearer header configuration. Do not put that value in shell history, JSON source definitions or a public URL.

Keep cleartext HTTP on loopback or inside a protected network segment behind a TLS terminator. For a private proxy that forwards the public host, append `--allowed-host tools.example.org` with the exact incoming Host value. A non-loopback bind requires an explicit allowed host. The service checks Host and Origin. Do not expose its raw port to the internet. For internet-facing use, add authenticated ingress, request limits, monitoring and transport security. This service uses operator-managed bearer secrets. It does not issue OAuth tokens or offer an interactive login.

Each MCP request is stateless. A client that wants opt-in learning across multiple HTTP calls can send a non-sensitive, per-job `X-Nexus-Trace` header. The server hashes it for short-lived sequence grouping. It never selects access rights.

To revoke one operation, use `revoke` in the same installation. The next request rechecks current grants. Calls already sent to a provider may finish. To rotate a bearer secret, update the environment and restart the relevant process. Remove the binding to disconnect that profile.

## Hybrid

Configure a **direct** surface on the shared gateway so the local gateway can discover each remote operation independently. The following runs on the client machine. Replace the example URL, and set `REPORTS_TOKEN` locally via a secret manager. Inspect the source definition before installing it.

```sh
nexus-packs new team --mcp-url https://tools.example.org/mcp --token-env REPORTS_TOKEN > team.json
nexus-packs install team.json --trust
nexus-packs inspect team.demo.stats
nexus-packs review team.demo.stats --effect read
nexus-packs grant local team.demo.stats --composable
nexus-packs batch --args '[{"name":"demo.upper","arguments":{"text":"here"}},{"name":"team.demo.stats","arguments":{"text":"over there"}}]'
```

The remote gateway sees the arguments to `team.demo.stats`. It does not receive the local operation's arguments. Remote consent and local grants are independent. Each gateway wraps the response in a `result` field. A removed upstream tool fails its next call. Refresh the local pack to remove the outdated listing. Avoid routing a gateway back into itself.

## Worker placement

An [optional worker](worker.md) runs as a separate operator process beside the installation that owns the registry. Use the same private home for both processes. Store trusted commands and synthetic cases on that host. The HTTP service has no worker management or arbitrary command endpoint. Shared deployments should use a single persistent local disk for the worker queue. A portable lock never enables a worker. Use the default worker-free configuration for ephemeral instances.

## Container

Build from the source archive. The image runs as UID 10001. The demo needs no upstream credentials.

```sh
docker build -t nexus-packs:1.1.0 .
export NEXUS_PACKS_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker run --rm -p 127.0.0.1:8080:8080 -e NEXUS_PACKS_TOKEN \
  -v nexus-data:/data nexus-packs:1.1.0
```

The default host allowlist accepts `localhost:8080` and `127.0.0.1:8080`. The default binding is `local=NEXUS_PACKS_TOKEN`. Configure `NEXUS_PACKS_ALLOWED_HOSTS` and `NEXUS_PACKS_BINDINGS` as comma-separated lists with no spaces. Set `NEXUS_PACKS_SURFACE=direct` for individual tools. The process reads `PORT` and defaults to 8080.

With no lock, an empty writable `/data` starts with the demo once. Keep one writer per volume and protect backups. Use the CLI inside the same container with the same `NEXUS_PACKS_HOME` to administer its registry. Install additional trusted programs and Python packs when building your own image. The default image contains only the gateway and its dependencies.

## Cloud Run and immutable replicas

[Cloud Run supports Streamable HTTP](https://docs.cloud.google.com/run/docs/host-mcp-servers). The container listens on `0.0.0.0:$PORT`. Its [writable filesystem is ephemeral](https://docs.cloud.google.com/run/docs/container-contract). Do not share a SQLite database over a network drive or rely on session affinity.

1. Prepare the tools and explicitly grant the required profiles in an isolated installation. Set learning to `off` for replica deployments. [Export a bundle](updates.md#move-an-installation), inspect it and test it against the image. Keep it private.
2. Provide the lock and any referenced specifications using a protected read-only mount or a private derived image. Supply credentials separately through [Secret Manager](https://docs.cloud.google.com/run/docs/configuring/services/secrets). The upstream programs or libraries must already exist in that image.
3. Set `NEXUS_PACKS_LOCK=/config/nexus-lock.json` and `NEXUS_PACKS_TRUST_LOCK=yes`. Use `NEXUS_PACKS_BINDINGS=reports=REPORTS_TOKEN` and the exact service hostname in `NEXUS_PACKS_ALLOWED_HOSTS`. At startup each process builds a fresh registry in a temporary directory, checks every contract and restores the lock's explicit grants. A mismatched tool prevents startup.
4. Require authenticated ingress, grant only the intended callers the Cloud Run Invoker role and use a service identity with only the permissions needed. Configure timeouts and concurrency for the upstream providers. Check applicable cloud charges before deployment.
5. Google [supports a separate identity header](https://docs.cloud.google.com/run/docs/authenticating/service-to-service) when an application uses `Authorization`. For a hybrid client, set both `bearer_token_env` for the profile secret and `cloud_run_id_token_env` for the service-audience ID token in the HTTP source. Supply the current ID token with an approved credential helper. The adapter sends it as `X-Serverless-Authorization`. It does not mint or refresh Google tokens. Restart the client process with a fresh value when needed.
6. Test an unauthenticated denial, a permitted call and a denied operation. Roll out package and grant changes as new revisions. Retain the previous image and reviewed lock for rollback.

The lock mode never writes back to the source bundle. Learning data would be local to one short-lived process. Use a single persistent installation for shared learning. Cloud account deployment and corporate policy approval remain operator responsibilities.
