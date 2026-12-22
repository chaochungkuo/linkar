---
title: Project runs and metadata
description: What lives in `project.yaml`, what lives under `.linkar/`, and how run adoption, render, collect, and remove fit together.
order: 6
---

Linkar projects are local working state, not a registry and not a hidden database.

If you want the step-by-step user flow first, read `Project lifecycle` and come back here for the
storage and provenance details.

## What a project records

`project.yaml` records:

- project id
- Linkar project metadata, including the project schema version and the Linkar version that created it
- optional author metadata
- attached packs
- active pack
- recorded template runs

A recorded run entry usually contains:

- `id`
- `instance_id`
- `path`
- `history_path`
- `params`
- `outputs`
- `meta`
- `state`
- optional `pack`
- optional `binding`
- optional `adopted`

## Stable path versus active workspace

For `linkar run ...` inside a project, Linkar separates:

- a stable project-facing path such as `./fastqc`
- immutable history under `.linkar/runs/fastqc_001`

The stable path is for humans and downstream local usage.
The history path is for provenance and reproducibility.

All Linkar-owned project state is kept below the one project-root `.linkar/` directory:

```text
study/
  project.yaml
  fastqc -> .linkar/runs/fastqc_001
  .linkar/
    runs/fastqc_001/
    meta/fastqc_001.json
    runtime/fastqc_001.json
```

The run workspace itself has no nested `.linkar/` directory.

The planned project model makes the stable path the default source of truth. For normal project
usage, a template id should have one active workspace and one active `project.yaml` entry. Hidden
history remains available for explicit multi-instance work, but it should not be created merely
because the user rerendered the same template.

Render-mode templates are the exception. When a template declares `run.mode: render` and you execute
it with `linkar run` inside a project, Linkar runs it directly in the visible project directory such
as `./export`. In that case `path` and `history_path` are the same project-facing location.

By default, `linkar run` reuses the current visible bundle for these templates. Use
`linkar run TEMPLATE --refresh` when you want Linkar to regenerate that bundle before execution.

## Rendered artifacts

Rendered artifacts behave differently.

`linkar render ...` inside a project writes directly to the visible project path, for example:

```text
study/
  demultiplex/
    run.sh
    samplesheet.csv
    results/
  .linkar/
    meta/demultiplex_001.json
    runtime/demultiplex_001.json
```

That artifact is intentionally editable and runnable on its own.
When render happens inside a project, Linkar also records that artifact in `project.yaml` with
`state: rendered`.

The planned render behavior is:

- rerendering the same template id refreshes the active workspace after confirmation
- params and outputs overwrite the existing active entry
- `--new-instance` is required to intentionally add another entry for the same template id
- external or temporary `--outdir` renders do not silently become canonical project entries

That means the project ledger can now track:

- prepared but not yet executed rendered bundles
- managed executed runs
- adopted historical runs imported from elsewhere

The `adopted` flag is provenance, not lifecycle. Use `state` for lifecycle and `adopted: true`
only when the run was imported into the project index after the fact.

## Run metadata and runtime records

For project-managed runs, metadata is centralized below the project-root `.linkar/` directory.

Important files:

- `.linkar/meta/<instance_id>.json`
- `.linkar/runtime/<instance_id>.json`

`meta.json` stores:

- template id/version
- instance id
- resolved params
- param provenance
- declared outputs
- collected outputs
- pack and binding info
- warnings
- command
- lifecycle state

`runtime.json` stores:

- command
- cwd
- return code
- success
- timestamps
- captured stdout
- captured stderr
- warnings

User-facing outputs belong under `results/`, not under `.linkar/`.

Standalone bundles remain portable by storing `.linkar/meta.json` and `.linkar/runtime.json` inside
the bundle. Existing projects that use that older per-run convention remain readable; no migration
is required.

## Adopting existing runs

If you already have an ad hoc Linkar run, you can adopt it into a project:

```bash
linkar project init --name study --adopt /path/to/run
linkar project adopt-run /path/to/run
```

Adoption requires real Linkar metadata. It is not a generic import of arbitrary folders.

Before adoption, Linkar refreshes outputs through the declared output contract so imported metadata
matches the declared output contract.

Adopted runs keep `adopted: true` and also receive a lifecycle `state`, usually `completed`,
`failed`, or `rendered`, inferred from their recorded metadata.

## Collecting outputs after manual execution

If you run a rendered `run.sh` directly, use:

```bash
linkar collect /path/to/rendered_dir
```

This updates:

- the registered metadata JSON file
- `project.yaml` outputs when the artifact belongs to a project

The default recorded state is `completed`. Pass `--state failed` for an unsuccessful manual run or
`--state rendered` when you only want to refresh the staged bundle's outputs.

`collect` refreshes declared outputs for a registered run. It does not create an unrelated project
entry from scratch; registration happens during `render`, `run`, or explicit adoption.

The CLI also tells you whether the active project's `project.yaml` entry was updated or whether the
collection only affected local run metadata.

Shared run references across `collect`, `inspect run`, `project view`, and `project remove-run`
accept:

- instance ids such as `fastqc_001`
- unique template ids when they are unambiguous in the project
- run directory paths
- project-central or legacy metadata JSON paths

## Removing runs from a project

Project run removal is first-class:

```bash
linkar project remove-run fastqc_001
linkar project remove-run fastqc --delete-files
linkar project latest fastqc
linkar project prune --dry-run
linkar project prune
linkar project prune --keep 2
```

Behavior:

- accepts `instance_id`
- accepts a unique template id if it is unambiguous in the project
- accepts a run path or meta path
- `project latest` returns the newest matching recorded run for a template id, visible path, instance id, or meta path
- `--delete-files` removes the recorded run directory from disk when it is safe to do so. Shared or adopted run data is protected, and Linkar leaves the entry in the project if deletion is blocked.
- `project prune` keeps the newest run per visible path and, by default, deletes orphaned historical run directories for the pruned entries
- `project prune --keep N` retains the newest `N` runs per visible path
- `project prune --keep-files` cleans `project.yaml` without deleting directories
- `project prune --dry-run` previews the cleanup before applying it
- Pruning preserves directories shared with retained runs and adopted run directories.
- New instances use the next identifier above the existing project entries and on-disk run, metadata, and runtime records.

When you rerun a render-mode template in place and older duplicate-path history still exists,
Linkar keeps the current visible run active and prints a warning suggesting `linkar project prune`.

If a template id matches multiple recorded runs, Linkar returns an ambiguity error instead of
guessing. The error now includes each matching run's instance id, state, visible path, and history
path so you can choose a precise reference quickly.
