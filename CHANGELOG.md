# Changelog

## 1.1.0

- Added opt-in, profile-specific worker handoff for recurring gaps, failures and expensive work. The queue deduplicates deliveries, invalidates changed inputs and blocks blind retries.
- Added a local example that infers new calculations from synthetic examples and checks them against an independently approved previous method. A single scoped rule can handle several labels.
- Added operator-controlled promotion, use measurements and withdrawal. Worker approvals and job history stay outside exported locks.
- Kept the demo provider version independent of the gateway, preserving 1.0.0 contracts through this upgrade.
- Added [worker setup](docs/worker.md) and a [matched comparison](scripts/benchmark-worker.py). Existing installations need no worker.

## 1.0.0

First public release.

- Local stdio and authenticated Streamable HTTP with compact discovery or individual MCP tools.
- Independently installable Python providers, third-party MCP servers, OpenAPI imports and selected CLI commands.
- Profile grants, reviewed effects, package history, update previews, rollback and portable configuration locks.
- Optional local recipe learning, synthetic benchmarks, per-profile promotion, retirement and external job metrics.
- Offline demo, GitHub, n8n and Ruff source definitions. Separate table and calendar packages.
- Windows and POSIX setup guides, container support and examples for hybrid and restricted environments.
