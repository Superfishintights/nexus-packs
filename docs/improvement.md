# Turn repeated reads into reusable tools

For gaps that need a new calculation, an optional [worker](worker.md) can automatically receive a job and build a tool.

A recipe gives a group of independent reads one name. Each call supplies fresh
arguments for every step. The gateway can run the reads concurrently and returns
the results in step order. A recipe cannot pass one step's output to another.

Learning is **off by default**. It runs locally when calls finish. It needs no
scheduler, coding service or model account.

## Try it with the offline demo

Start with the [default installation](clients.md). These POSIX shell commands
enable suggestions for the `local` profile and perform the same pair of reads
three times. The demo tools already have permission to run together.

```sh
nexus-packs improve configure local --mode suggest --threshold 3
for trace in first second third
do
  nexus-packs call demo.stats --args '{"text":"hello"}' --trace "$trace"
  nexus-packs call demo.upper --args '{"text":"hello"}' --trace "$trace"
done
nexus-packs improve report local
```

Look in `recipes` for a candidate with steps `demo.stats` and `demo.upper`.
Check its benchmark before promoting it. Replace `recipes.NAME` below with
the full name in your report. Names depend on your profile and grants.

```sh
nexus-packs improve promote local recipes.NAME
nexus-packs call recipes.NAME --args '{"step_1":{"text":"blue sky"},"step_2":{"text":"hello"}}'
```

Expect a word count of 2 for the first step and `HELLO` for the second.
Check `complete` and every row in `results`. A failed read can leave useful
results from the other steps.

## Choose who can use a recipe

| Mode | What happens in this profile |
| --- | --- |
| `off` | Stops learning and hides recipes. Existing records stay on disk. |
| `suggest` | Records patterns, tests candidates and lets an operator promote them. Active recipes remain available. |
| `auto` | Also activates qualifying candidates as calls arrive. |

```sh
nexus-packs improve configure local --mode auto --threshold 3
nexus-packs improve retire local recipes.NAME
nexus-packs improve configure local --mode off
```

The threshold can be 2 to 10,000 successful repetitions. For other tools,
review each operation before granting it with `--composable`. Only grant this
flag to reads that are safe to run independently. The learner cannot change
a grant, add a provider or execute generated code.

All clients in one profile can contribute repetitions. For separate calls,
only reads with the same client and trace count towards a single sequence.
The local MCP server uses a trace per stdio session. In stateless HTTP mode,
supply a distinct `X-Nexus-Trace` value per job. At the command line use
`--trace`. Without a trace, an explicit `batch_read` can still teach a recipe.

- A sequence contains 2 to 8 successful reads. A gap over 120 seconds, a
  recorded failure, an ineligible tool or a batch ends the current sequence.
  A repeated tool starts a new sequence. Use an explicit batch for two
  independent calls to the same tool.
- When several sequences qualify together, the learner prefers the longest.
  Each successful batch counts once. Calls to a recipe do not train another.
- The gateway checks the profile's current grants and schemas again on use.
  A changed grant, implementation fingerprint or input schema retires the old
  recipe. Its replacement needs fresh observations and a new benchmark.

## Read the benchmark and outcomes

The local test builds disposable inputs from the current schemas. It checks
the actual expansion, ordered results, a failed second step, rejected input
and a missing grant. It never calls a provider or replays real requests.
A schema that cannot produce a valid example yields a blocked candidate.

The report compares compact JSON-RPC requests and synthetic replies for
ordinary calls, one batch and one recipe. `saved_vs_ordinary` and
`saved_vs_batch` are byte differences. Negative values mean the recipe used
more bytes. A batch already takes one round trip. A recipe can still give that
job a reusable name. These figures exclude transport headers and SDK content
blocks. They cannot predict endpoint latency or guarantee lower costs.

The two-read example above used 430 bytes in two ordinary round trips,
408 bytes in a batch and 421 bytes in the recipe. The recipe saved one round
trip over separate calls. It added 13 bytes compared with the batch.

The learner compares elapsed time on real recipe calls with the mean sum of
step times during training. Concurrent step times can overlap, so this is a
rough baseline. A failed result retires the recipe immediately. Three
consecutive calls each taking more than twice the baseline **and** more than
100 ms above it also retire it. Retirement preserves the reason and prevents
automatic reactivation of the same version.

## Report work outside the gateway

Use `suggest` or `auto` for both recording methods. A local operator can
time an existing command by running it once through `improve track`.
This example requires Ruff on your executable search path.

```sh
nexus-packs improve configure local --mode suggest --threshold 3
nexus-packs improve track local --kind command --label check-source -- ruff check .
```

Review the command first. It runs with your operating system permissions,
independently of gateway grants. The wrapper starts the program after `--`
directly, without a shell. On Windows, choose a native executable. The wrapper
rejects `.cmd` and `.bat` files. It preserves the program's input, output and
exit code. It records duration and outcome. No MCP client can run this wrapper
through a gateway tool. With learning off, the wrapper refuses to start the
program.

The default kind is `command`. For a script use `--kind script`. Give related
runs the same non-sensitive label. Labels are stored as supplied. If you omit
`--label`, the wrapper groups identical executable names and argument lists
using a salted hash for that profile. Changing a file argument changes that
identifier. Keep credentials out of command lines and labels.

To submit metrics for work that already happened, send one JSON object on
standard input. This command records an observation without running a program.

```sh
printf '%s\n' '{"kind":"script","label":"daily-count","ok":true,"elapsed_ms":1800}' |
  nexus-packs improve record local
nexus-packs improve report local
```

Use `script`, `command` or `task` for `kind`. The label starts with a lowercase
letter and can contain up to 48 lowercase letters, digits or hyphens. Optional
fields are `request_bytes`, `response_bytes` and `tool` (a visible tool name).
Use the optional `event_id` to deduplicate a delivery. Use `revision` to distinguish changed script interfaces. The importer rejects unknown fields. Imported events cannot train a grouped read recipe. If an operator separately enables [worker handoff](worker.md), qualifying observations can enqueue a job under that profile's approved rules.

A local coding agent can read `gaps` and `suggestions` from the JSON report.
Repeated external work can point to an existing tool by an explicit name or
an exact label match to one visible read operation's short name. Check
that its behaviour fits the job. An unmatched recurring job becomes a gap. For a descriptive label such as `count-words`, `reads_to_check` can contain up to three possible matches from that profile. The gateway checks current read permissions and skips anonymous job labels. It never runs a suggested match on its own.
The report also flags repeated failures and calls taking at least one second
or moving at least 64 KiB.
Treat reports as observations. Review and test any proposed pack separately.

The installation stores metadata in `outcomes.sqlite3`. This includes profile
and tool names, labels, counts, durations, byte counts, benchmark results and
recent sequence context keyed by a hash of client and trace. The database
also holds the random key used for anonymous job labels. Stale sequence
context expires on the next gateway observation for that profile.
Aggregate history and retirements persist. Keep the installation directory
private. The learner does not store call arguments, replies, error text,
command lines or source.

## Propose a new job or share a tested one

A coding agent or operator can turn an idea into a bounded proposal without preparing fake observations. A proposal can name only existing composable reads. It has no field for executable code or stored inputs.

```sh
nexus-packs improve configure local --mode suggest
nexus-packs improve propose local --steps demo.stats demo.upper
nexus-packs improve promote local recipes.NAME
nexus-packs improve share local recipes.NAME > text-job.json
```

Use the name printed by `propose`. An already active job keeps its state. A previously retired version stays retired. In a second installation, enable learning and make sure the intended profile already has the matching composable grants.

```sh
nexus-packs improve configure local --mode suggest
nexus-packs improve propose local --file text-job.json
```

The file contains the step names and contract digests only. Check these names before sharing. The receiver validates each permission and fingerprint, builds a fresh input schema and runs the benchmark locally. A new job starts as a candidate. Review the report and promote the new local name. With no local timing history, its first successful use establishes the timing baseline.

To send recurring gaps to a trusted coding agent without a manual prompt, [configure a worker](worker.md#connect-a-coding-agent). `improve report` includes worker status and suggests the resulting tool when a calculation covers a previously missing job. A new provider still needs an operator-reviewed [source definition](updates.md) or [native package](native-packs.md).
