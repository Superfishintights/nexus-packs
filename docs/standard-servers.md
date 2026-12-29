# Test the Git and Time reference servers

This optional check runs two [Model Context Protocol reference servers](https://github.com/modelcontextprotocol/servers)
through one Nexus Packs gateway. It uses standard input and output (stdio). You do not need an account or an API key.

## Run the check

Use Linux with Python 3.11 or later, pip, Git at `/usr/bin/git` and Bubblewrap (`bwrap`).
Your user must be able to create network and user namespaces. From the repository root,
activate a virtual environment and run these commands as a regular user.

```sh
python -m pip install -e '.[test]'
./scripts/test-standard-servers.sh
```

The script downloads the [pinned wheels](../tests/integration/requirements-standard-servers.txt)
into a temporary directory. It skips source builds. Each server runs with an empty
starting environment, no external network access, and read-only access to its dependencies
and an example repository. The test uses a temporary Nexus Packs home. The script removes
the temporary files when it exits.

If Bubblewrap cannot create the namespaces, the script stops before the download.
Use a Linux host that permits these namespaces. A regular `pytest` run skips these tests.

## What passes

| Server | Tools found | Granted call | Expected result | Blocked call |
| --- | ---: | --- | --- | --- |
| [Time 2026.12.25](https://pypi.org/project/mcp-server-time/2026.12.25/) | 3 | `time.convert_time` | 16:15 UTC on 2 January 2024 becomes 01:15 in Tokyo the next day | `time.get_current_time` |
| [Git 2026.12.25](https://pypi.org/project/mcp-server-git/2026.12.25/) | 15 | `git.git_status` | The status text lists `example.txt` | `git.git_add` |

The tests check that installation requires trust and that each tool needs a review
before a profile can use it. They mark the two granted calls as reads and grant them
to the `local` profile. The gateway must list its four tools, show only the granted calls
in search results and return their input schemas. It must reject both lookup and
invocation of each blocked call.

The same session requests both reads in a batch. The gateway must refuse until the test
grants `--composable` access. The batch must then return the same results as the
individual calls. Revoking Git access must immediately hide Git status and block
both the Git call and the batch. The example repository must have no Git index
after the test.

## Exercise a real server upgrade

The fourth check also downloads a [second wheel set](../tests/integration/requirements-older-servers.txt) with [Git 2026.1.14](https://pypi.org/project/mcp-server-git/2026.1.14/) and [Time 2026.1.26](https://pypi.org/project/mcp-server-time/2026.1.26/). Only the wheel directory changes. The manifest, executable path and source arguments stay fixed.

The older servers list 12 Git tools and two Time tools. The newer ones add `git_diff_summary`, `git_merge`, `git_remote` and `get_time_ago`. All 14 earlier contracts also change. The test calls only Git status and the current UTC time, and verifies that stale definitions fail before dispatch. It applies the combined refresh, requires new approvals and verifies that the local status description survives. Swapping back must show the four removals. Restoring the previous metadata still requires a fresh grant.
