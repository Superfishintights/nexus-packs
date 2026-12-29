# Turn an HTTP API into a tool pack

Give Nexus Packs a local OpenAPI file or a URL. Each operation becomes a tool.
You decide which tools a profile may use and which actions change the service.
The HTTP method alone cannot answer those questions.

## Try an update offline

The [workflow example](../examples/openapi/workflows.json) describes a fictional
service. Use a fresh test installation and run these commands from the repository
root. Inspect both local files before you pass `--trust`. Discovery needs no
API credentials and makes no network requests for these examples.

```sh
nexus-packs install examples/openapi/workflows.json --trust
nexus-packs list --all
nexus-packs inspect workflows.listWorkflows
nexus-packs update workflows --manifest examples/openapi/workflows-v2.json --trust
```

The last command previews the changes between [v1](../examples/openapi/v1.json)
and [v2](../examples/openapi/v2.json).

| Operation | Result |
| --- | --- |
| `getWorkflow` | Unchanged |
| `listWorkflows` | Adds an optional `active` filter and lowers the maximum `limit` from 100 to 50 |
| `deleteWorkflow` | Removed |
| `activateWorkflow` | Added |

Apply the change and check which revisions are available.

```sh
nexus-packs update workflows --manifest examples/openapi/workflows-v2.json --trust --apply
nexus-packs history workflows
```

New and changed operations need review and a grant. Unchanged operations retain
their grants. To roll back, use the revision number shown for version 1.0.0 with
`nexus-packs rollback workflows --revision NUMBER`. A rollback restores the local
tool definitions. It cannot undo calls that a service already processed.

## Connect your service

Copy the workflow example and change its pack name, version, description and
source. The pack name becomes the prefix of each tool name.

```json
{
  "format": 1,
  "name": "workflows",
  "version": "1.0.0",
  "description": "Illustrative workflow service",
  "source": {
    "kind": "openapi",
    "spec": "v1.json",
    "base_url_env": "DEMO_SERVICE_URL",
    "auth": {"header": "X-Workflow-Key", "env": "DEMO_WORKFLOW_KEY"}
  }
}
```

- `spec` is a JSON or YAML file relative to the pack file, an absolute
  path or an HTTPS URL. If a download requires authentication, save a local
  copy first. Discovery sends no API credentials.
- Choose `base_url_env` for an environment variable or `base_url` for a fixed
  HTTPS address. Include the API prefix, such as `/api/v1`. The adapter appends
  the operation path to that address. It ignores server URLs in the specification.
- Supply credentials through the gateway process environment. Omit `auth` for
  a public API. For bearer authentication use
  `{"header":"Authorization","env":"SERVICE_TOKEN","prefix":"Bearer "}`.
  The other supported prefixes are `"Token "` and the default empty string.
  The adapter accepts `Authorization` and custom `X-` credential headers.
  It blocks forwarding and method override headers.
- The configured header goes to every approved operation in this pack.
  OpenAPI security declarations do not configure authentication. Use separate
  packs for operations that require different credentials. Keep credentials out
  of URLs, examples, descriptions, schemas and command arguments.
- Restrict who can change the gateway environment. The pack records variable
  names. Changing a variable's value can change the destination or credentials
  without changing the pack.

After you check the service documentation and confirm that the operation only
reads data, mark it as a read and grant it to the local profile. The last command
makes a real HTTP request. It requires a service that implements the example API,
plus `DEMO_SERVICE_URL` and `DEMO_WORKFLOW_KEY` in the gateway environment.

```sh
nexus-packs review workflows.listWorkflows --effect read
nexus-packs grant local workflows.listWorkflows
nexus-packs call workflows.listWorkflows --args '{"limit":5}'
```

## Discover the public n8n API

The built-in [n8n source](../src/nexus_packs/library/n8n.json) points to the [published OpenAPI document](https://n8n-openapi-dfb.pages.dev/v1/openapi.yml). Inspect the URL and settings, then install it in a test registry.

```sh
nexus-packs catalog n8n
nexus-packs install n8n --trust
nexus-packs list --all --pack n8n
```

These commands download and inspect the specification without an n8n account.
They do not call a workflow or grant access. The reference check found 227
operations on 142 paths. The upstream document can change. Discovery fails if
it encounters an unsupported operation, so a partial list cannot replace a
working pack.

Before making a real call, set `N8N_API_URL` to the API base of your own
instance, including its API version prefix. Supply `N8N_API_KEY` through the
gateway environment. The adapter uses [n8n API key authentication](https://docs.n8n.io/api/authentication/) when a reviewed
operation runs. Confirm the operation exists on your version and review the
key's permissions before granting access. Discovery alone cannot confirm
either of these details.

## Add one operation from written documentation

If your service has no OpenAPI file, copy the [small YAML example](../examples/openapi/manual.yaml)
and its [pack file](../examples/openapi/items.json). Set the method, path, request
fields and success response to match your service. Include any overlapping paths
that could match an identifier, such as `/items/all` alongside `/items/{id}`.
The adapter can only detect conflicts between routes in the file.

```sh
nexus-packs install examples/openapi/items.json --trust
nexus-packs inspect items.renameItem
```

The example exposes `PATCH /items/{item-id}`. Keep path and query parameter
names exactly as written. Put the JSON request body under `body`.

```json
{"item-id":"A42","dry-run":true,"body":{"name":"Desk lamp"}}
```

## Supported subset

- The adapter reads OpenAPI 3.0 and 3.1. Use UTF-8, unique string keys and quoted
  YAML response codes. It expands local object references such as
  `#/components/schemas/Item`. A schema can refer to itself through a child
  value, such as a list of subfolders. The adapter rejects external references,
  cycles that repeat the same value and YAML aliases. Keep the specification
  under 4 MiB. Expansion and nesting have limits.
- Supported methods are GET, POST, PUT, PATCH and DELETE. A unique `operationId`
  gives a stable tool name. The adapter generates a name if the ID is missing
  and shortens or normalises IDs that do not fit the tool name format.
- Use simple scalar path parameters, one per segment. Values can contain ASCII
  letters, digits, internal spaces and `._~-`. Dot segments, slashes and
  percent escapes are rejected. Query parameters use form encoding. Use scalar
  values or nonempty arrays of scalars sent as repeated keys. Avoid duplicate
  names across locations and the reserved name `body`.
- `Idempotency-Key` is the only supported header parameter. Use the exact
  spelling from the operation and supply 1 to 255 printable ASCII characters
  without spaces. The adapter never generates a key or retries a request.
  Cookie parameters are unsupported.
- Use `application/json` for ordinary request and success response bodies.
  Empty 204 and 205 responses and other explicitly documented empty successes
  return JSON null. The tool advertises an output schema only when explicit
  success schemas agree and there is no default response.
- For `multipart/form-data`, use flat scalar fields and inline files. For
  example, a file field can take
  `{"filename":"row.csv","data":"YSwxCg==","content_type":"text/csv"}`.
  The filename is a label. The adapter never opens a local file. Encode the
  bytes as Base64. The optional content type defaults to
  `application/octet-stream`. Custom part encodings are unsupported.
- A documented binary `application/gzip` download returns a Base64 string.
  The adapter does not unpack it. Both upload and download limits include
  the Base64 encoding. Large transfers and streaming are unsupported.
- Each call uses the installed definition. It never downloads a new description
  during invocation. HTTP has a 20-second overall timeout and a 10-second
  inactivity timeout. Redirects, HTTP content compression, URL user information,
  query strings in configured URLs and fragments are rejected. For local tests
  you can use HTTP with a literal loopback address such as `127.0.0.1`.
  The URL can contain up to 16 KiB after encoding. Argument JSON is limited to
  256 KiB and response JSON to 1 MiB.

Run `python -m pytest -q tests/test_openapi.py` to exercise the examples against a
temporary loopback server. The tests need no external service.
