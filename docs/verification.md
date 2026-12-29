# Verification and measurements

The following checks were run for version 1.0.0. They separate a real upstream program from sample data and a measured process from a hosted deployment.

## Reproduce the checks

Start with the [development environment](../CONTRIBUTING.md). Ordinary tests use temporary homes, synthetic data, subprocesses and loopback servers. All optional third-party checks are separate.

```sh
python -m pytest -q tests packs
python scripts/benchmark.py --rounds 50
```

| Check | Observed result | Limit |
| --- | --- | --- |
| CPython on Linux | 330 offline tests passed on each of 3.11, 3.12, 3.13 and 3.14 | The separately downloaded servers are opt-in. |
| Git and Time MCP | [Four integration checks](standard-servers.md) including older and newer distributions, batch approval, live revocation and rollback | Servers ran with network isolation and a synthetic repository. |
| Playwright MCP 0.0.88 | [25 discovered tools](browser-tools.md), one snapshot grant, the expected heading and time, and a denied navigation | Offline Chromium fixture. No real accounts, sites or persistent sessions. |
| OpenAPI | The public n8n document imported 227 operations on 142 paths with no grants. The GitHub pack read the public `python/cpython` repository. | No n8n instance or credential was used. Schema changes and failures ran on local fixtures. |
| CLI | Two [Ruff versions](#test-a-real-cli-upgrade) exercised executable replacement and changed flags. | Option parsers support the documented subset. |
| Native packages | Independent calendar and tabular wheels installed in the gateway environment. Grouping and timezone-aware overlap calls returned the expected values. | Synthetic inputs. No calendar account. |
| Gateway | Local MCP subprocess, authenticated loopback HTTP, direct and compact discovery, concurrent profiles, a hybrid batch and a revoked upstream call | Configuration previews were checked. Each commercial client and hosted environment still needs its own smoke test. |
| Windows compatibility | Windows CPython 3.13 under isolated Wine. Wheel install, paths with Unicode and spaces, CLI, both stdio surfaces and local adapters | No native Windows desktop, Windows online package installation or live PowerShell installer test. macOS was not exercised. |
| Container | Non-root, read-only image with network disabled. An anonymous request failed and an authorised tool call returned the expected result. | The cloud startup contract was tested locally. No public service or Cloud Run account was deployed. |

## Find a tool from a natural request

The [32 independent requests](../tests/fixtures/search-requests.json) were written separately from the ranking implementation. They include 16 lookups and 16 changes. These are **search targets only**. The benchmark never calls the listed tools. It compares a simple SQLite FTS5 baseline with the gateway's in-memory keyword index on the same 232 definitions from n8n, the offline demo and GitHub.

| Search method | First | First three | First eight | Median query | Index build |
| --- | ---: | ---: | ---: | ---: | ---: |
| FTS5 with Porter stemming and weighted BM25 | 13/32 | 22/32 | 25/32 | 0.365 ms | 2.22 ms |
| Weighted keywords with identifier splitting | 19/32 | 30/32 | 31/32 | 0.044 ms | 11.71 ms |

The shipped index takes longer to build. The server reuses it while the profile's catalogue is unchanged. It weights names more than descriptions, splits identifiers such as `getWorkflowHistory` into words and handles common English inflections. It missed `getExecutions` for a question about failed runs. For ambiguous requests, search again with the service's terms, filter by pack or effect and inspect the schema. A ranking never grants access.

To repeat this check, download the [public n8n specification](https://n8n-openapi-dfb.pages.dev/v1/openapi.yml) to a local file outside the checkout and run the following command. The document can change. The benchmark refuses to score a missing target.

```sh
python scripts/benchmark-search.py --spec /path/to/openapi.yml
```

The separate scale check in `benchmark.py` found the intended tool first on 30 of 30 numbered lookups at both 500 and 20,000 synthetic definitions. The larger snapshot took about 176 ms to index. That test measures a precise numeric lookup on a pre-filtered catalogue. It does not predict natural-language accuracy or total request time at that size.

## Measure a reusable job

The [offline benchmark](../scripts/benchmark.py) runs two reads against the same in-process FastMCP server. It learns a recipe, warms each route, shuffles their order for each round and compares results with fixed expectations. A final revoked call must fail.

| Route | Correct rounds | MCP calls per job | Median | 95th percentile | Result JSON bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Separate calls | 50/50 | 2 | 4.02 ms | 4.80 ms | 74 |
| Batch | 50/50 | 1 | 2.69 ms | 3.29 ms | 165 |
| Learned recipe | 50/50 | 1 | 3.23 ms | 4.19 ms | 176 |

Use a batch for a one-off group of independent reads. A recipe gives a recurring group a reusable name and a checked input schema. Both reduced the number of MCP calls. Both returned more JSON in this small example. These numbers exclude model time, provider costs, network latency and transport headers. No model token savings are inferred. See [how promotion works](improvement.md#read-the-benchmark-and-outcomes).

## Test a real CLI upgrade

Use two trusted Ruff executables from separate environments. The script copies them into a disposable directory. Only version and help probes run.

```sh
python scripts/check-ruff-update.py /path/to/older/ruff /path/to/newer/ruff
```

The test from [0.15.10](https://pypi.org/project/ruff/0.15.10/) to [0.17.8](https://pypi.org/project/ruff/0.17.8/) detected eight changed contracts and the new `format --extend-exclude` option. A stale call failed before execution. Applying the pinned preview cleared the old grant. Restoring the older executable and rolling back the metadata required a fresh grant too.

## Test the image

Build the image from the checkout. The [container check](../scripts/smoke-container.py) starts a disposable container with no external network or published ports, runs the MCP client inside it and stops it.

```sh
docker build -t nexus-packs:1.0.0 .
python scripts/smoke-container.py nexus-packs:1.0.0
```

Use your own representative data and failure cases before trusting a new provider. Exact timings vary with the machine, package versions and system load.
