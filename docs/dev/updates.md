# Updating the CLI and user-global packs

Linkar 0.10 adds `linkar update`, `linkar update --all`, and check-only planning.
Updates run with the current user's permissions; no sudo, service enrollment,
remote server changes or automatic Project scanning is involved.

## Commands and scope

```bash
linkar update --check --format json
linkar update
linkar update --all --check
linkar update --all
```

`update` changes only the running installation and checks compatibility of already
cached global packs. `--all` also stages updates for every remote pack registered
in the current user's global config. Local checkouts remain externally maintained;
explicit tag/commit registrations stay pinned. Project configuration files and
their revision locks are never rewritten. Unpinned references keep their existing
resolution semantics; this command does not create retrospective Project locks.

Use the existing explicit `linkar pack update [ID] [--all]` command when you intend
to change a Project lock, and `linkar config pack update` for the older independent
global-cache maintenance path. The unified updater adds compatibility preflight;
it does not change those commands into a multi-component transaction.

Check-only uses temporary clones to inspect immutable commits. It performs network
and installer-location reads but does not create maintenance locks, pack caches,
receipts or config files. Network/qualification errors fail the check rather than
reporting an unverified target as current.

## Installation detection and target selection

Automatic self-update supports standard, unsuffixed, current-user pipx and uv tool
environments. Receipts and manager-reported environment directories must identify
the exact running environment. Recorded extras such as `mcp` are preserved.
Pipx injected packages/custom pip arguments and uv additional requirements/options
require manual maintenance rather than silently dropping custom settings.

Editable checkouts, Pixi, ordinary pip environments, unknown receipts, different
owners, alternate Git sources and source/metadata mismatches are not guessed. The command explains the
manual maintenance requirement when an upgrade is available. Pack-only maintenance
remains available through existing commands. There is no forced reset or sudo.

The self-update source is the official `chaochungkuo/linkar` GitHub repository.
The latest non-prerelease published release is preferred and must match its package
version. If no release exists, the selected main commit needs a successful latest
completed CI run for that exact SHA. A running or failed rerun blocks qualification.
Prerelease versions and automatic version downgrades are refused. Every install
uses the resolved full commit, not a branch that could move after preflight.

Pipx receives a forced install of the pinned Git requirement, retaining its current
interpreter; uv receives a forced reinstall using the existing base Python. The
new environment is checked in an isolated Python subprocess for both distribution
version and Git origin commit before pack caches change. These commands delegate
to the existing managers rather than invoking arbitrary pip or modifying another
user's installation. Installer behavior is documented by
[pipx](https://pipx.pypa.io/stable/reference/cli/) and
[uv](https://docs.astral.sh/uv/reference/cli/#uv-tool-install).

## Pack compatibility and preflight

A pack can optionally declare:

```yaml
compatibility:
  linkar: ">=0.10,<1"
  machine_protocol: linkar-machine/1
templates: {}
```

The schema and `linkar pack validate` recognize these fields. Version requirements
use PEP 440 specifiers. An unsupported protocol or invalid requirement blocks
updating before the installer or live cache is changed. The updater validates pack
structure against the selected effective Linkar version, without executing bindings,
render hooks or template scripts. Future template grammar may still require updating
Linkar alone before a second `--all` check can understand the new pack.

Legacy packs remain supported. Their report says `compatibility: not_declared`:
structural validation is not a claim of scientific/pipeline compatibility. This
change does not add declarations to izkf_pack or certify vendor conversions.

Only fast-forward cache updates are allowed. Dirty/untracked changes, a mismatched
branch or divergent history block the whole preflight. Existing ignored files are
not overwritten by a merge. All targets are inspected before any installation
mutation; Project locks and global registration bytes are retained.

## Active work, outcomes and recovery

Run/render/test and machine prepare/execute in version 0.10 take a shared maintenance
lock under `LINKAR_HOME`; the updater and existing remote-cache update helper take
an exclusive lock. Competing operations refuse immediately instead of waiting
indefinitely. Capability/status inspection remains available. Different Linkar
homes do not share this fence.

This coordinates participating processes only. It cannot discover old Linkar jobs,
manual `run.sh` invocations or third-party supervisors. The first upgrade and any
automation service deployment need explicit idle/drain coordination by their owner.
A hard-killed Linkar parent also releases its lock even if an orphan child remains;
inspect interrupted executions before maintenance. No SeqWatch maintenance handshake
or supervisor-liveness registry is implemented here.

Preflight blockers apply nothing. During apply, Linkar updates first, then each pack.
A pack failure stops subsequent changes but does not pretend earlier updates were
rolled back. `--format json` and `--format yaml` expose component status and before,
target and verified-after identities. Failed/uncertain operations have null after
values. Exit zero means the requested check/update completed; blockers or partial
failure exit nonzero.

A private JSON receipt under `LINKAR_HOME/update-receipts/` records intent before
mutation and results after every operation. An interrupted or failed installer may
have partially changed its environment: inspect it and the receipt before retrying.
Retain installer-managed recovery material; a receipt is not a backup. Installer
timeout/interruption terminates its process group, but cannot undo completed writes.

The updater does not run scientific pipelines, test real sequencing data, activate
services or update upstream pipeline environments during installation.
