---
title: Local API reference
description: A practical reference for Linkar's local HTTP API, including auth, discovery, route conventions, and the resolve-confirm-run flow.
order: 10
---

Linkar's local HTTP API exposes the same runtime semantics as the CLI.

Use it when:

- an agent needs structured inspection instead of shell parsing
- a service wants to trigger templates remotely on the same server
- you want a stable machine-facing contract around projects, templates, and runs

## Start the server

For trusted local use:

```bash
linkar serve --port 8000
```

With bearer-token auth:

```bash
linkar serve --port 8000 --api-token local-dev:read,resolve,execute
```

The `--api-token` option accepts `TOKEN[:ROLES]` and can be repeated.

Available roles:

- `read`
- `resolve`
- `execute`

## First calls to make

Start with discovery:

```bash
curl http://127.0.0.1:8000/v1
curl http://127.0.0.1:8000/v1/schema
```

With auth enabled:

```bash
curl -H 'Authorization: Bearer local-dev' http://127.0.0.1:8000/v1
curl -H 'Authorization: Bearer local-dev' http://127.0.0.1:8000/v1/schema
```

The running server also exposes a live HTML reference page at:

```text
/v1/docs
```

## Response conventions

Success envelope:

```json
{"ok": true, "data": {...}}
```

Error envelope:

```json
{"ok": false, "error": {"code": "param_resolution_error", "message": "..."}}
```

Collection conventions:

- `items` contains the canonical collection entries
- `count` gives the item count
- compatibility keys such as `templates`, `runs`, and `assets` still exist

Detail conventions:

- major detail responses expose a `kind` field
- examples include `service`, `project`, `template`, `run`, `run_outputs`, and `run_status`

## Recommended v1 routes

Discovery:

- `GET /v1`
- `GET /v1/schema`
- `GET /v1/docs`
- `GET /v1/health`

Project scope:

- `GET /v1/projects/current`
- `GET /v1/projects/current/runs`
- `GET /v1/projects/current/runs/latest`
- `GET /v1/projects/current/assets`

Template scope:

- `GET /v1/templates`
- `GET /v1/templates/{template_id}`
- `POST /v1/templates/{template_id}:resolve`
- `POST /v1/templates/{template_id}:run`
- `POST /v1/templates/{template_id}:render`
- `POST /v1/templates/{template_id}:test`

Run scope:

- `GET /v1/runs/{run_ref}`
- `POST /v1/runs:collect`
- `GET /v1/runs/{run_ref}/outputs`
- `GET /v1/runs/{run_ref}/status`
- `GET /v1/runs/{run_ref}/runtime`

For run-oriented endpoints, `run_ref` can be:

- an instance id such as `fastqc_001`
- a unique template id within the project such as `fastqc`
- a run directory path
- a project-central or legacy run metadata JSON path

Legacy unversioned routes still exist for backward compatibility, but new clients should prefer `/v1/...`.

## Resolve, then run

The preferred v1 execution path is:

1. inspect the project and template
2. call `:resolve`
3. review `resolved_params`, `param_provenance`, `warnings`, and `confirmation`
4. if `ready: true`, use the returned `resolve_token`
5. call `:run` with `confirm: true`

Resolve example:

```bash
curl -X POST http://127.0.0.1:8000/v1/templates/simple_echo:resolve \
  -H 'Authorization: Bearer local-dev' \
  -H 'Content-Type: application/json' \
  -d '{"pack_refs":["./examples/packs/basic"],"params":{"name":"Agent"}}'
```

The response includes:

- `resolved_params`
- `param_provenance`
- `unresolved_params`
- `warnings`
- `confirmation`
- `resolve_token` when the plan is ready

Then confirm and run:

```bash
curl -X POST http://127.0.0.1:8000/v1/templates/simple_echo:run \
  -H 'Authorization: Bearer local-dev' \
  -H 'Content-Type: application/json' \
  -d '{"resolve_token":"TOKEN_FROM_RESOLVE","confirm":true}'
```

## Example project flow

Inspect the current project:

```bash
curl -H 'Authorization: Bearer local-dev' \
  'http://127.0.0.1:8000/v1/projects/current?project=/data/projects/my_project'
```

List recorded runs:

```bash
curl -H 'Authorization: Bearer local-dev' \
  'http://127.0.0.1:8000/v1/projects/current/runs?project=/data/projects/my_project'
```

Get the newest matching recorded run:

```bash
curl -H 'Authorization: Bearer local-dev' \
  'http://127.0.0.1:8000/v1/projects/current/runs/latest?project=/data/projects/my_project&run_ref=methods'
```

Inspect a run:

```bash
curl -H 'Authorization: Bearer local-dev' \
  'http://127.0.0.1:8000/v1/runs/my_run_001?project=/data/projects/my_project'
```

Read run outputs:

```bash
curl -H 'Authorization: Bearer local-dev' \
  'http://127.0.0.1:8000/v1/runs/my_run_001/outputs?project=/data/projects/my_project'
```

Refresh outputs and learn whether the project ledger changed:

```bash
curl -X POST http://127.0.0.1:8000/v1/runs:collect \
  -H 'Authorization: Bearer local-dev' \
  -H 'Content-Type: application/json' \
  -d '{"project":"/data/projects/my_project","run_ref":"methods","state":"completed"}'
```

`state` is optional and defaults to `completed`. Set it to `rendered` when only refreshing a staged
bundle, or to `failed` after an unsuccessful manual run.

The response includes:

- `project_updated`
- `project_path`
- `meta`
- `outputs`

## Why this matters for agents

The API is structured so an agent can:

- discover what Linkar can do
- inspect template contracts
- understand project context
- resolve params with provenance
- ask for confirmation before execution
- inspect outputs and status without shell parsing

That is the main value of the local API: it makes Linkar legible to both humans and machines.

## Create, adopt and check projects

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

## Optional directory discovery

Call `GET /v1/discovery` or MCP `linkar_discover()` to list source names and
descriptions. If `enabled` is false, supply paths explicitly. When enabled,
`GET /v1/discovery/projects?query=study&limit=5` and
`linkar_discover(source="projects", query="study", limit=5)` return the same
matches. The default limit is 20 and the allowed range is 1–100.

The server operator selects one trusted local Python file through
`LINKAR_DISCOVERY_PROVIDER`. The client cannot choose a script or filesystem root.
The provider runs with the operator's permissions. Enable it only for readers
allowed to see these directory names and paths. Python isolated mode controls
imports and does not sandbox provider code.
