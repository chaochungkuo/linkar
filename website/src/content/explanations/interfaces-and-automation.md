---
title: CLI, API, and MCP interfaces
description: The same runtime semantics are exposed to humans, local API clients, and agent tooling.
order: 7
---

Linkar has three interface layers:

- CLI
- local HTTP API
- stdio MCP server

Linkar 0.9 also provides a local POSIX machine execution interface for supervised
automation. It uses the same template model with stronger launch/state contracts:

```bash
python -m linkar.machine capabilities
python -m linkar.machine prepare --request /absolute/request.json
python -m linkar.machine execute --request /absolute/request.json
python -m linkar.machine status --request /absolute/request.json
```

The versioned request supplies an execution ID, explicit local pack and template,
workspace, parameters and frozen input checksums. Preparation snapshots the
template and `functions/` helpers without global bindings or network resolution.
Machine stdout is JSON; bounded subprocess logs, atomic snapshots and lifecycle
events live in `.linkar/machine/`. Required outputs use `required: true` and
optional glob `min_count`, relative to `results/`.

An identical terminal execution returns its recorded result without rerunning.
An interrupted launch is fenced for supervisor reconciliation; a `running` snapshot
does not prove a live process. The caller owns authorization, resources, process
supervision and recovery. No remote scheduler or HTTP job service is introduced.
Ordinary `collect` cannot mark a machine execution completed; cleanup uses frozen
rules only after validated success. See the repository's
`docs/dev/machine-execution.md` for the complete wire and recovery contract.

They are meant to expose the same runtime model, not three different products.

## CLI semantics

The CLI is intentionally thin.

Important commands:

- `linkar run ...`
- `linkar render ...`
- `linkar collect ...`
- `linkar clean ...`
- `linkar test ...`
- `linkar inspect run ...`
- `linkar project ...`
- `linkar pack ...`
- `linkar config pack ...`
- `linkar config author ...`
- `linkar completion ...`

Key behavior:

- `run` always executes
- `render` always stages only
- render-mode templates reuse the visible project bundle on `run`; pass `--refresh` to rerender first
- `collect` records outputs after manual execution
- `clean` removes template-declared runtime artifacts from a project or rendered template directory
- `project latest` returns the newest matching recorded run without making you scan full history
- `project remove-run` can detach or delete recorded runs
- `project prune` can collapse older duplicate-path history while keeping the newest visible run
- `project prune --keep N` keeps more than one recent run per visible path when you want shallow history instead of a single survivor
- `config author` stores reusable author defaults for new projects

Execution command output contract:

- default human output is rich when a terminal supports it
- default plain stdout is the primary workspace or run directory path
- `--format json` and `--format yaml` are the stable structured forms for `run`, `render`, `collect`, `clean`, and `test`

If you want the end-to-end mental model first, read `Project lifecycle` before the more detailed
runtime pages.

Run references accepted across `collect`, `inspect run`, `project view`, and `project remove-run` are:

- instance ids such as `fastqc_001`
- unique template ids within a project such as `fastqc`
- run directory paths
- project-central or legacy run metadata JSON paths

## Help and shell completion

The main CLI and dynamic template subcommands use the same Rich help style.

Shell completion supports:

```bash
linkar completion bash
linkar completion zsh
linkar completion fish
linkar completion install bash
linkar completion install zsh
linkar completion install fish
```

`completion install` is the side-effecting path. The plain shell commands only print completion
code.

Existing projects can also manage their own stored author metadata without reinitializing:

```bash
linkar project author show
linkar project author set --name "Project Owner" --email "owner@example.org"
linkar project author clear
```

## Local API

The local HTTP server is not a separate orchestration layer. It is a thin JSON wrapper around the
same core semantics:

```bash
linkar serve --port 8000 --api-token local-dev:read,resolve,execute
```

Start discovery with:

```bash
curl -H 'Authorization: Bearer local-dev' http://127.0.0.1:8000/v1
curl -H 'Authorization: Bearer local-dev' http://127.0.0.1:8000/v1/schema
```

Recommended v1 routes:

- `GET /v1`
- `GET /v1/schema`
- `GET /v1/projects/current`
- `GET /v1/projects/current/runs`
- `GET /v1/projects/current/runs/latest`
- `GET /v1/projects/current/assets`
- `GET /v1/templates`
- `GET /v1/templates/{template_id}`
- `POST /v1/templates/{template_id}:resolve`
- `POST /v1/templates/{template_id}:run`
- `POST /v1/templates/{template_id}:render`
- `POST /v1/templates/{template_id}:test`
- `GET /v1/runs/{run_ref}`
- `POST /v1/runs:collect`
- `GET /v1/runs/{run_ref}/outputs`
- `GET /v1/runs/{run_ref}/status`
- `GET /v1/runs/{run_ref}/runtime`

Important conventions:

- collection responses expose `items` and `count`
- detail responses expose a `kind` field
- `:resolve` returns provenance, warnings, confirmation metadata, and a short-lived `resolve_token` when the plan is ready
- `:run` can still accept direct params, but the preferred v1 pattern is `resolve -> confirm -> run`

Legacy unversioned routes still exist for backward compatibility, but new clients should prefer `/v1/...`.

## MCP

The MCP server exposes the same runtime to agent clients:

```bash
linkar mcp serve
```

For a facility project, first call `linkar_discover` without a source to see
whether a directory catalog is configured. Select the intended processed run
or sample-project directory, then call `linkar_create_project` with its path in
`adopt`. Use `linkar_adopt_run` to add further runs. Check `linkar_project_status`
before retrying a request. Directory discovery is optional.

Read `usage` from `linkar_describe_template` when supplied. Check the recommended
action, review files and external effects. Resolution can contact services
and populate caches through pack bindings. Rendering can run preparation hooks.
Use explicit permission for external submissions and deletions. The separate
machine runner requires fixed inputs and rejects render hooks.

Representative MCP tools:

- `linkar_discover`, `linkar_create_project`, `linkar_adopt_run`, `linkar_project_status`
- `linkar_list_templates`
- `linkar_describe_template`
- `linkar_resolve`
- `linkar_run`
- `linkar_render`
- `linkar_collect`
- `linkar_test`
- `linkar_inspect_run`
- `linkar_get_run_outputs`
- `linkar_get_run_runtime`

For Codex-style clients, the main advantage of MCP is that it exposes small explicit tools instead
of forcing the client to wrap shell commands or raw HTTP itself.

If `linkar` is already installed, a typical Codex setup looks like:

```bash
codex mcp add linkar -- linkar mcp serve
```

If you are working from a repo checkout instead:

```bash
codex mcp add linkar \
  --env PYTHONPATH=/path/to/linkar/src \
  -- python3 -m linkar.mcp_server
```

Then verify it with:

```bash
codex mcp list
codex mcp get linkar
```

The product value here is consistency: humans and agents are using the same underlying contract.
