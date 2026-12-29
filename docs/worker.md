# Let a worker build tools from recurring work

A local worker can pick up a recurring problem, create a new calculation, test it against the previous method and make it available to just one profile. The included worker needs no API key, network, model or subscription. It learns a rule from examples. You can replace it with your own trusted coding agent.

The gateway has two separate paths for repeated tasks.

| Activity | What can happen automatically |
| --- | --- |
| An existing read already matches a named task | The report points to the existing tool. |
| Several approved reads recur together | [Recipe learning](improvement.md) can group them into a named read. |
| An unfamiliar script recurs, or a tool repeatedly fails or runs slowly | A configured worker receives one job. For an authorised task, it can build a new local calculation and test it before promotion. |
| The task needs a new service, credential, command or side effect | A trusted worker can investigate. The gateway has no automatic route to execute generated code or approve new provider access. |

## Try it with no live services

Use a new working directory. Start with the [installation guide](../README.md#install-and-try-it). In these examples `--home ./trial` isolates the test from any existing configuration. The empty profile has no tools.

```sh
nexus-packs --home ./trial init --empty
nexus-packs worker example ./example
nexus-packs --home ./trial improve configure local --mode auto --threshold 3
```

Review `example/policy.json`, [the worker](../src/nexus_packs/improve/infer.py) and [the previous calculation](../src/nexus_packs/improve/previous.py). The worker receives synthetic examples. The reference script sums minutes for open items. The policy uses absolute paths to the installed Python interpreter and the two local files.

### Start the worker once

```sh
nexus-packs --home ./trial worker enable local --config ./example/policy.json --trust --allow-auto
nexus-packs --home ./trial worker run local --config ./example/policy.json
```

Leave the second command open. It waits for work and consumes saved jobs on startup. It does not install a service or a timer. The setting `--allow-auto` authorises only the local, tested calculations marked `auto` in the reviewed policy. Omit this flag to require manual promotion.

### Repeat the old job

In a second terminal in the same directory, run the script through the tracker. On Linux and macOS use the following loop.

```sh
for run in 1 2 3
do
  nexus-packs --home ./trial improve track local --kind script --label open-minutes -- python3 -I -S ./example/previous.py < ./example/input.json
done
nexus-packs --home ./trial worker status local
nexus-packs --home ./trial search "open minutes"
```

In PowerShell use the following commands. Substitute `python` for `py -3` if your environment uses that launcher.

```powershell
1..3 | ForEach-Object {
    Get-Content -Raw .\example\input.json |
        nexus-packs --home .\trial improve track local --kind script --label open-minutes -- py -3 -I -S .\example\previous.py
}
nexus-packs --home .\trial worker status local
nexus-packs --home .\trial search "open minutes"
```

Each script run should return 29. The worker picks up one job when the third observation arrives. Check for `active` in the first terminal. A status request may briefly show `pending` or `running`. Look for the generated name starting with `recipes.calc_open_minutes_`. If you prefer a one-time check, stop the listener and use `worker run local --config ./example/policy.json --once` after recording activity.

### Use the new tool and roll it back

Replace `TOOL_NAME` and `JOB_ID` with the values in `worker status`. The following read has new input and should return 17.

```sh
nexus-packs --home ./trial worker inspect local JOB_ID
nexus-packs --home ./trial call TOOL_NAME --args '{"rows":[{"state":"open","minutes":17},{"state":"closed","minutes":99}]}'
nexus-packs --home ./trial worker retire local JOB_ID
nexus-packs --home ./trial worker disable local
```

In PowerShell, pipe a JSON string to `call TOOL_NAME --args -` to avoid quoting issues. While active, the calculation is also available to this profile over both MCP interfaces. Each call uses the gateway's built-in evaluator on data supplied for that call. It runs no worker or reference process. Check `uses`, `rejected` and `mean_use_ms` in the status response.

Retirement removes the tool immediately from the gateway and keeps the original script untouched. Further observations of the same job cannot revive it. Disabling the binding stops the listener after its current process returns and withdraws all tools it promoted. Use Ctrl+C to stop only the listener. Pending work stays queued.

## Cover more than one task with one approval

For a fresh trial, use `nexus-packs worker example ./family --family` in the setup above and replace the example directory with `./family` in the enable and run commands. The policy contains one `minutes-*` rule. Its reference accepts a label and public rows on standard input. The label is data. It never becomes a file path, program or command argument.

For this synthetic example, the operator can also report work that already happened. The following input simulates two recurring scripts. For real use, report actual observations or run the scripts through `improve track`.

```sh
for label in minutes-open minutes-closed
do
  for run in 1 2 3
  do
    printf '{"kind":"script","label":"%s","ok":true,"elapsed_ms":20,"event_id":"%s-%s"}\n' "$label" "$label" "$run" |
      nexus-packs --home ./trial improve record local
  done
done
nexus-packs --home ./trial worker status local
```

The worker can infer two different filters without another approval. The same rows in `./family/input.json` give 29 for open items and 60 for closed items. The gateway checks each new task against the approved reference on separate synthetic cases. It refuses to learn from indistinguishable outputs. A label outside this prefix is ignored unless another rule matches or you explicitly enable unlisted jobs.

## Connect a coding agent

Start with an example policy. Replace `command` with an absolute path to a trusted local bridge and any fixed public arguments. A Python bridge can use `["/absolute/path/to/python", "-I", "-S", "/absolute/path/to/bridge.py"]`. A bridge reads one UTF-8 JSON object from stdin, invokes your approved agent through its own supported interface if needed, and prints one JSON object to stdout. Test it independently. Check your provider's data policy, access and charges before enabling it.

For a queue that hands off all named gaps with **no automatic promotion**, use a configuration like this.

```json
{
  "format": 1,
  "command": ["/opt/tools/bin/python", "-I", "-S", "/opt/tools/bridge.py"],
  "unlisted": true,
  "timeout": 30,
  "rules": []
}
```

Enable improvement in `suggest` mode, then use `worker enable PROFILE --config FILE --trust` and `worker run PROFILE --config FILE`. The operator starts the consumer once. Every qualifying job is then delivered automatically. A bridge can put unfamiliar problems into its own durable coding queue using the job ID as its idempotency key. Acknowledge only after it has saved the job. The gateway keeps a deferred receipt or an inactive proposal for those jobs.

### Wire format

A request for an unlisted case looks like this. Identifiers are abbreviated here.

```json
{
  "format": 1,
  "job": "a1b2c3",
  "signal": {
    "source": "script", "label": "minutes-open", "revision": "1",
    "reason": "repeated_external", "calls": 3, "failures": 0,
    "expensive": 0, "mean_ms": 20
  },
  "examples": []
}
```

Echo the actual full job ID. Return `{"format":1,"job":"a1b2c3","outcome":"defer"}` when evidence is insufficient or another system will investigate. A calculation proposal looks like the following.

```json
{
  "format": 1,
  "job": "a1b2c3",
  "outcome": "candidate",
  "program": {
    "where": [{"field": "state", "equals": "open"}],
    "reduce": "sum",
    "field": "minutes"
  }
}
```

A listed job also receives a trusted operator description and examples in the form `{"arguments":{"rows":[...]},"expected":{"value":17}}`. The gateway never sends the separate test cases to the worker. It sends no observed arguments, results, command lines, error text, environment values, traces or provider descriptions. Use public-safe labels. Treat labels, tool names and all observations as untrusted data. Never concatenate them into shell commands, paths or agent instructions.

### Permission and test boundaries

- **Operator approval** pins the policy, native executable and absolute file arguments by content. The source, label and input revision must match. A terminal `-*` matches nonempty label suffixes on external work. Exact rules take precedence, then the longest prefix. Gateway rules match exact qualified names. Command arguments stay fixed. Changes to the approved files require a new enable command.
- **Operator examples** have separate training and held-out cases. For an exact rule, supply the expected integer in each case. For a family, omit `expected`. The approved reference receives `{"label":"minutes-open","arguments":{"rows":[...]}}` and supplies the correct result. An exact reference receives only the arguments. Trusted references must be safe to call repeatedly with synthetic data. The worker cannot provide the tests used to approve itself.
- **Bounded programs** return one integer from at most 1,000 flat rows. Supported reductions are `count`, `count_distinct`, `sum`, `min` and `max`. Use up to four equality conditions, and a field except for `count`. The example worker searches zero or one condition and defers ambiguous matches. There is no arbitrary code, provider lookup, filesystem or network instruction in this language.
- **Automatic activation** requires profile mode `auto`, `--allow-auto`, a rule marked `auto`, a pinned reference, two or more held-out checks, correct outputs and a faster median evaluation on those cases. The comparison includes startup for the previous command. It excludes client startup and network time. See [the matched measurements](verification.md). If an otherwise correct candidate needs approval, use `worker promote PROFILE JOB_ID --config FILE`. An unlisted draft cannot be promoted. Add a reviewed rule and gather fresh evidence.
- **Scope** is one installation and one profile. Calculations cannot invoke another tool, run in a batch or grant access. Changing policy, improvement mode or threshold withdraws the old binding. A changed input revision or linked tool contract invalidates the related calculation. Bindings, command paths, jobs and derived tools are absent from configuration exports.

## Failure handling

The queue counts successful recurring external work, repeated failures or repeated expensive calls. A call is expensive at one second or 64 KiB of combined input and output. The configured repetition threshold applies separately to each signal. Anonymous command labels are skipped. Repeated events for a job update counters without launching duplicates. For retried deliveries provide the same optional `event_id` and identical metadata. Conflicting reuse fails. Give a changed script interface a new `revision` in a recorded event or use `improve track --revision v2`.

A worker process is trusted code with the host account's access. It starts in a private temporary directory with a minimal environment. Use a restricted account, sandbox and separate credentials as appropriate. No shell is used. Limits are 1 to 60 seconds per process and 128 KiB per stream. An invalid reply, changed program, mismatched job ID or failed comparison cannot publish a tool.

The consumer never automatically retries a failed or deferred job. A job interrupted while running becomes failed when a consumer notices a claim older than 15 minutes. Check the previous result in the worker or coding queue before using `worker retry PROFILE JOB_ID --reconciled`. The job ID stays the same. A late result cannot replace a cancelled or superseded job. Status lists the most recent 100 jobs. Keep the installation home and policy private.
