# Machine execution contract

Linkar 0.9 adds `linkar-machine/1` for trusted local execution clients on POSIX
hosts. Scheduling, host authorization, resource enforcement and process supervision
belong to the caller. The ordinary CLI, HTTP and MCP interfaces remain available.

```bash
python -m linkar.machine capabilities
python -m linkar.machine prepare --request /absolute/request.json
python -m linkar.machine execute --request /absolute/request.json
python -m linkar.machine status --request /absolute/request.json
```

A request is an immutable JSON object. Unknown top-level fields, unsupported
versions, nonlocal paths, parent traversal and unsafe identifiers are rejected.
Templates and pack helpers are trusted executable code; the supervising client
must restrict packs, source roots and workspaces to its approved configuration.

```json
{
  "schema_version": 1,
  "execution_id": "example-attempt-001",
  "template_id": "demultiplex",
  "pack": "/opt/approved/izkf_pack",
  "workspace": "/data/executions/example-attempt-001",
  "params": {
    "samplesheet": "/data/requests/manifest.csv",
    "bcl_dir": "/data/raw/EXAMPLE_RUN",
    "upstream_dir": "/opt/approved/demultiplexing_prefect",
    "threads": 8,
    "platform": "illumina",
    "use_api_samplesheet": false
  },
  "frozen_inputs": [
    {"param": "samplesheet", "sha256": "<64 lowercase hex characters>"}
  ]
}
```

The example checksum is a placeholder, not runnable input. `pack_revision` may
additionally specify a full Git commit; prepare then requires a matching clean
local checkout. No network resolution, global pack lookup, binding execution or
render hooks run in this interface. Omitted parameter defaults come from the
snapshot of the explicit local template and are retained in the prepared record.

## Preparation and launch ownership

Preparation snapshots the template files and the pack's `functions/` helpers,
copies checksum-verified frozen files, renders `run.sh`, and retains resolved
parameters, declared outputs and cleanup rules. This contract supports templates
whose pack-level dependencies are in `functions/`; other dependencies must be
explicit approved input paths. Prepared file hashes and the prepared definition
are checked before launch. The original manifest may change afterward without
changing the frozen execution; editing the prepared copy blocks launch.

Request identity is SHA-256 over canonical JSON (sorted keys, compact separators,
no nonfinite numbers). Identical prepare requests return the existing state.
Different contents or execution IDs cannot reuse an owned workspace. A nonblocking
workspace lock excludes concurrent preparation/execution. The caller must enforce
global execution identity and run ownership across different workspaces/hosts.

State progresses through `preparing`, `prepared`, `launching`, `running`,
`validating`, and `succeeded` or `failed`. The runner durably writes `launching`
before starting a process. It never automatically repeats a launch after that
point. An interrupted preparation requires a new reviewed workspace. Repeated
execute on a terminal attempt returns its recorded state without running again.
An existing nonterminal launch returns a `needs_attention` error. `status` reads
the snapshot even while execution holds the lock; a `running` snapshot is not
a liveness guarantee.

Success replies are `{"ok":true,"data":{...}}`. Errors are
`{"ok":false,"error":{"code":"...","message":"..."}}` with a nonzero
CLI exit status. A successful response for a terminal execution can contain
`state: "failed"`: callers must inspect state, not just the CLI exit code.

## Evidence, logs and outputs

Files under `.linkar/machine/` include `request.json`, `prepared.json`,
`state.json`, sequenced `events.jsonl`, `outputs.json` after validated success,
and bounded `stdout.log` / `stderr.log` with one rotated sibling each. Runtime
snapshots use atomic replacement and filesystem synchronization. Machine stdout
contains only the JSON response; subprocess output never enters that response.

The template receives `LINKAR_EXECUTION_ID`, `LINKAR_EVENT_FILE` (a separate
`template_events.jsonl` stream), and `LINKAR_SAMPLESHEET_SHA256` when samplesheet
is frozen. Templates own their own event sequence and truthful stage meanings;
Linkar owns a separate lifecycle sequence. Reports or collected files cannot
change launch ownership.

Declare required outputs using `required: true`; globs may set `min_count`.
Paths and globs are relative to the workspace's `results/`, matching existing
Linkar collection semantics. Machine validation rejects missing required outputs
and paths escaping that directory. This is structural validation; the template
owns semantic checks such as converter identity and expected sample coverage.
An empty sample or a QC threshold requires an explicit processing policy.

`linkar collect` refuses machine-owned metadata. Cleanup is explicit and allowed
only after validated success; it uses the execution's frozen rules rather than
the latest pack rules and cannot delete `.linkar` evidence. Cleanup is not part
of processing success and the machine runner does not clean automatically.

## Signals and recovery

SIGTERM/SIGINT are forwarded to the isolated process group. After three seconds
the runner escalates to SIGKILL; log-pipe drains are bounded and unresolved
descendants require supervisor reconciliation. A known termination is recorded
as failure. The external supervisor remains responsible for the complete service
cgroup and host-level deadlines. SIGKILL, host reboot or an I/O failure may leave
`launching`/`running` without a terminal record. Reconcile supervisor identity,
process-tree state and outputs before an explicit new attempt; deleting the
journal or calling execute again is not recovery. This interface does not claim
exactly-once execution across machine failures.

Each lifecycle transition retains a pending event in the atomic snapshot before
updating the event journal. Status or a repeated operation repairs an interrupted
event write with the original identity; it cannot start the process again.

Ordinary CLI runs now persist a running snapshot before execution, retain bounded
log files under `.linkar/logs/`, and retain at most a 1 MiB character tail per
stream in legacy runtime JSON. These snapshots are evidence, not a remote queue.

## Verification

`tests/test_machine.py` exercises duplicate requests/launches, changed prepared
files, frozen inputs, required outputs, bounded logs, signal handling, a killed
runner's launch fence, state access during execution, cleanup and atomic writes.
These synthetic cases do not qualify a real demultiplexing converter or a host
supervisor deployment; the owning application provides those acceptance tests.
