---
title: CLI reference
description: Commands, subcommands, common examples, and structured output support for the Linkar CLI.
order: 11
---

## Discover available updates and terminal notices

From 0.11:

```bash
linkar updates
linkar updates --refresh --format json
linkar updates --project /path/to/project --refresh --format yaml
linkar updates --pack github:owner/pack --refresh
```

`updates` reads cached observations; `--refresh` reads stable GitHub release
metadata and pack remote revisions. No clone, fetch, installation, binding
execution or Project lock change occurs. Global registrations and the selected
current-directory/explicit Project are included. Local checkout discovery follows
its configured upstream; it never maintains those files. Pinned references stay
pinned. Different pack commits mean `upstream_changed`, not qualified compatibility
or proven fast-forward ancestry.

JSON/YAML expose version/revision identities, Unix UTC check timestamps, null
unknown availability, per-component errors/staleness, and
`qualification: not_evaluated`. Cached reads never create state or contact remotes.
`complete` requires fresh successful observations. Explicit refresh errors return
nonzero while retaining last-good metadata. This is a read interface future
clients can consume; no SeqWatch integration is activated.
Installed pack revisions reflect observed local Git HEAD, not an assumed Project
lock. Missing installations remain null; an observed Project pin mismatch is
reported separately through `pin_matches`.

Interactive CLI commands print known notices on stderr after their normal output.
Metadata refresh runs in a detached worker at most once per 24 hours; a cold-cache
invocation starts discovery for later commands. Stale notices are labeled cached.
Pipes, JSON/YAML output, completion, MCP and server commands suppress notices and
background work. The machine interface remains unchanged.

Use `LINKAR_NO_UPDATE_CHECK=1` to disable automatic notices/refresh, or
`LINKAR_OFFLINE=1` to also disallow explicit discovery network requests. This does
not make arbitrary templates offline. Discovery uses bounded probes and a worker
watchdog; network/cache failures cannot change the original command's result.
Nothing is automatically installed. Use `linkar update --check` for full
qualification before maintenance.
Remote refresh/background notices require POSIX locking; cached reads and
ordinary CLI help remain available without that worker platform.

## Update Linkar and global packs

From version 0.10:

```bash
linkar update --check
linkar update
linkar update --all --check
linkar update --all
```

`update` targets this supported current-user pipx/uv installation. `--all` also
updates registered global pack caches; existing Project revision locks are retained.
Local checkouts, explicit tag/commit pack references and custom/unknown installation
environments are not silently replaced. Editable and Pixi installs use their own
maintenance workflow. `--check` inspects temporary clones without changing live
installations or pack caches. Add `--format json` or `--format yaml` for structured
component outcomes and private receipt paths.
Version 0.10.1 recognizes pipx's exact manager-generated
`["--force-reinstall"]` receipt after `install --force`. Subsequent updates remain
supported, while other custom pip options or malformed receipts still block
automatic maintenance.

Unresolved `applying`/`needs_attention` receipts, or invalid receipt files, block
subsequent checks and applies before network qualification. Review the real
installer and cache state, stop any surviving installer processes, and retain the
resolved receipt in a private `update-receipts-resolved/` archive before planning
another update. No interrupted operation is automatically replayed. The updater
also rechecks configuration and existing cache identity before mutation; changes
after self-installation stop remaining pack updates without claiming rollback.

Targets use stable releases, or a successful-CI main SHA when no release exists.
Preflight validates pack structure and optional `compatibility.linkar` version
requirements. Legacy packs without declarations are marked `not_declared`.
Running jobs launched through version 0.10 coordinate with updates using the same
`LINKAR_HOME`; older jobs/direct shell scripts require explicit maintenance.
Partial failures report which components changed instead of claiming rollback.

Use `linkar pack update ID` to deliberately change a Project's locked pack revision.

Use this page when you know the command family you need. Use the guides when you want a worked
path from a fresh project to a completed run.

Most commands accept `-h` or `--help`. Runtime and project-data commands generally support
`--format json` and `--format yaml` for automation.

## Common options

<div class="command-list command-list-compact">
  <article class="command-card">
    <h3>Help and versions</h3>
    <p>Use command-local help first; dynamic template subcommands expose the same help style.</p>
    <pre><code>linkar --help
linkar --version
linkar run --help
linkar run TEMPLATE --help</code></pre>
  </article>
  <article class="command-card">
    <h3>Structured output</h3>
    <p>Commands that report runtime or project state can emit machine-readable JSON or YAML.</p>
    <pre><code>linkar templates --format yaml
linkar project runs --format json
linkar inspect run fastqc_001 --format yaml</code></pre>
  </article>
</div>

## Execution

<div class="command-list">
  <article class="command-card">
    <h3><code>linkar run TEMPLATE</code></h3>
    <p>Execute a template. Render-mode templates reuse the visible project bundle unless <code>--refresh</code> is passed.</p>
    <pre><code>linkar run demultiplex --param run_name=HLMCNDRX7
linkar run methods --refresh</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar render TEMPLATE</code></h3>
    <p>Stage a standalone editable bundle without executing it. The output directory must be empty or absent.</p>
    <pre><code>linkar render demultiplex --outdir ./demultiplex</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar collect RUN_REF</code></h3>
    <p>Refresh declared outputs after manual execution and record the resulting run state.</p>
    <pre><code>linkar collect ./demultiplex
linkar collect fastqc_001 --state failed
linkar collect fastqc_001 --format yaml</code></pre>
    <p>An explicit rendered-workspace path can be collected from any current directory; Linkar searches its parents for <code>project.yaml</code>.</p>
  </article>
  <article class="command-card">
    <h3><code>linkar clean [TARGET]</code></h3>
    <p>Remove template-declared disposable runtime artifacts from a project or rendered template directory, using the latest configured pack cleanup rules when available. When TARGET is omitted, Linkar cleans the current directory.</p>
    <pre><code>linkar clean --dry-run
linkar clean
linkar clean ./demultiplex --yes</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar inspect run RUN_REF</code></h3>
    <p>Inspect recorded metadata, params, outputs, warnings, and provenance.</p>
    <pre><code>linkar inspect run fastqc_001
linkar inspect run ./fastqc --format yaml</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar test TEMPLATE</code></h3>
    <p>Run a template-local <code>test.sh</code> or <code>test.py</code> through Linkar.</p>
    <pre><code>linkar test fastqc --pack ./examples/packs/basic</code></pre>
  </article>
</div>

Run and render share `--pack`, `--binding`, `--project`, `--outdir`, `--param KEY=VALUE`,
`--prompt/--no-prompt`, and `--format`. `run` also supports `--verbose` and `--refresh`.

## Projects

<div class="command-list">
  <article class="command-card">
    <h3><code>linkar project init</code></h3>
    <p>Create <code>project.yaml</code> in the target directory. Use <code>--adopt</code> to import existing runs while initializing.</p>
    <pre><code>linkar project init --name study
linkar project init --name study --adopt /path/to/run</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar project runs</code></h3>
    <p>List runs recorded in <code>project.yaml</code>.</p>
    <pre><code>linkar project runs
linkar project runs --format yaml</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar project view</code></h3>
    <p>Show project metadata and recorded runs.</p>
    <pre><code>linkar project view
linkar project view fastqc_001 --format yaml</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar project latest RUN_REF</code></h3>
    <p>Return the newest matching recorded run.</p>
    <pre><code>linkar project latest fastqc
linkar project latest ./methods</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar project adopt-run RUN_REF</code></h3>
    <p>Import existing Linkar run directories into the active project.</p>
    <pre><code>linkar project adopt-run /path/to/run</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar project remove-run RUN_REF</code></h3>
    <p>Remove a run record, optionally deleting files.</p>
    <pre><code>linkar project remove-run fastqc_001
linkar project remove-run fastqc --delete-files</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar project prune</code></h3>
    <p>Remove stale duplicate-path history.</p>
    <pre><code>linkar project prune --dry-run
linkar project prune --keep 2
linkar project prune --template methods --keep 1</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar project author ...</code></h3>
    <p>Manage author metadata stored in <code>project.yaml</code>.</p>
    <pre><code>linkar project author show
linkar project author set --name "Project Owner"
linkar project author clear</code></pre>
  </article>
</div>

Accepted run references include instance ids, unique template ids, visible project paths, run
directory paths, and metadata JSON paths when unambiguous. Both project-central
`.linkar/meta/<instance_id>.json` and legacy `.linkar/meta.json` paths are supported.

## Packs

Project packs are saved in `project.yaml`. Global packs are saved in the user-level Linkar config.
Use project packs when a project should carry its pack setup with it. Use global packs for personal
defaults.

<div class="command-list command-list-compact">
  <article class="command-card">
    <h3>Project packs</h3>
    <p>Saved in <code>project.yaml</code>; use these when a project should carry its pack setup.</p>
    <pre><code>linkar pack add REF --id ID
linkar pack validate REF
linkar pack list
linkar pack use ID
linkar pack show
linkar pack status
linkar pack update ID
linkar pack update --all
linkar pack remove ID</code></pre>
  </article>
  <article class="command-card">
    <h3>Global packs</h3>
    <p>Saved in the user-level Linkar config; use these for personal defaults.</p>
    <pre><code>linkar config pack add REF --id ID
linkar config pack list
linkar config pack use ID
linkar config pack show
linkar config pack update ID
linkar config pack update --all
linkar config pack remove ID</code></pre>
  </article>
</div>

Common examples:

```bash
linkar config pack add github:IZKF-Genomics/izkf_pack --id izkf_pack
linkar config pack use izkf_pack
linkar pack validate github:IZKF-Genomics/izkf_pack
linkar pack add github:IZKF-Genomics/izkf_pack --id izkf_pack --binding default
linkar pack status
linkar pack update izkf_pack
```

`linkar pack validate REF` checks every template contract and verifies that pack bindings refer to
existing templates, parameters, outputs, and `functions/NAME.py` resolvers. It exits with status 1
when it finds an error and supports `--format json` or `--format yaml` for CI.

## Discovery and automation

<div class="command-list">
  <article class="command-card">
    <h3><code>linkar templates</code></h3>
    <p>List templates visible from explicit packs and the active project configuration.</p>
    <pre><code>linkar templates
linkar templates --pack ./examples/packs/basic --format yaml</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar serve</code></h3>
    <p>Expose the local project/runtime API over HTTP.</p>
    <pre><code>linkar serve --port 8000 --api-token local-dev:read,resolve,execute</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar mcp serve</code></h3>
    <p>Start the stdio MCP server for agent clients.</p>
    <pre><code>linkar mcp serve</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar completion</code></h3>
    <p>Print or install shell completion scripts for supported shells.</p>
    <pre><code>linkar completion zsh
linkar completion install zsh --yes
linkar completion install bash --rc-file ~/.bashrc
linkar completion install fish</code></pre>
  </article>
  <article class="command-card">
    <h3><code>linkar config author ...</code></h3>
    <p>Manage default author metadata for new projects.</p>
    <pre><code>linkar config author set --name "Your Name" --email "you@example.org"
linkar config author show
linkar config author clear</code></pre>
  </article>
</div>

Use `linkar templates` before `run` or `render` when you want to verify which pack and template id
will be visible from the current project context.

## Check recorded project state

Run `linkar status` inside a project or pass `--project PATH`. Use
`--format json` or `--format yaml` to get each instance's recorded state,
path, adoption flag and separate workspace and metadata availability checks.
A manual execution becomes visible after collection. This command does not
poll running jobs or change project files.

## Find existing directories

`linkar discover` lists the sources configured by the service operator. A disabled
catalog is the default. To use a reviewed provider in a shell, set
`LINKAR_DISCOVERY_PROVIDER` to the absolute path of its Python script.

```bash
export LINKAR_DISCOVERY_PROVIDER=/opt/my-pack/discovery/linkar_catalog.py
linkar discover
linkar discover projects --query study --limit 5 --format json
```

Source names depend on the provider. Queries return names, paths and modification
times. Treat matches as candidates and check the intended project before adoption.

Template tests still execute from the template source directory. Linkar stores
test logs under `.linkar/logs/` in each test workspace alongside its runtime
record. A shared pack checkout does not need to hold these logs.
