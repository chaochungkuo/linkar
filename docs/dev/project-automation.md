# Project automation

CLI users can continue with `linkar project init --name study --adopt /data/processed/run`.
For a local API client, send this JSON to `POST /v1/projects` with the execute role.

```json
{"parent":"/data/projects","name":"study","adopt":["/data/processed/run"]}
```

The parent is a directory on the server. The name is a single child directory name.
Omit `adopt` to create an empty project. Use absolute paths to avoid differences between
client and server working directories. For a shared run, select the appropriate
sample project's output directory containing its own `.linkar/meta.json`.

To add existing runs, send a nonempty list to `POST /v1/projects/current:adopt` (execute).

```json
{"project":"/data/projects/study","adopt":["/data/processed/run2"]}
```

Both operations validate the batch before writing the project index. A repeated
instance ID or metadata path fails the request. The API reads output declarations
and `template_outputs.json` in place and preserves the recorded state. The CLI
adoption path also collects into the source. Call `linkar collect` explicitly
when the source record itself needs updating. Use the existing machine protocol
for machine-owned executions. Serialize changes to the same project.

Use `GET /v1/projects/current/status?project=/data/projects/study` (read) or
`linkar status --project /data/projects/study --format json` to reconcile after
a timeout. The API wraps the same report in `ok` and `data`. Each item reports
the last recorded state, adoption flag, instance path and current workspace and
metadata availability. A completed record may have missing files. The check
does not poll schedulers, run bindings, inspect output contents or read logs.

The equivalent MCP tools are `linkar_create_project(parent, name, adopt)`,
`linkar_adopt_run(project, adopt)` and `linkar_project_status(project)`.
Use trusted clients and limit filesystem access to the service account's workload.

## Optional catalog protocol

Set `LINKAR_DISCOVERY_PROVIDER` to one trusted, absolute Python script path in the
CLI, HTTP server or MCP process environment. The `read` role can query it. Linkar
invokes the script with the current Python interpreter and `-I`, with a 30-second
timeout. The script runs with the host's permissions and must be read-only.
Use a provider compatible with the host Python version and dependencies.

The provider reads one JSON object from standard input with `source`, `query`
and `limit`. A null source lists sources as an array of objects containing
`name` and `description`. A named source returns matching directories with
`name`, `path` and `mtime`. All fields are strings. Write only the JSON array to
standard output. Reject unknown sources and constrain paths to approved roots.
Linkar filters response fields, caps results at 100 and suppresses provider stderr.
