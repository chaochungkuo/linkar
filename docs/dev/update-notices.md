# Update discovery and terminal notices

Linkar 0.11 separates lightweight discovery from the existing validating updater.
`updates` reads metadata; `update` qualifies and applies maintenance. No discovery
result authorizes deployment, changes a revision lock or installs software.

## Commands

```bash
linkar updates
linkar updates --refresh --format json
linkar updates --project /path/to/project --refresh --format yaml
linkar updates --pack github:owner/pack --refresh
```

Without `--refresh`, the command reads a cached snapshot only: no network,
cache/lock creation, Git invocation or asset resolution. It reads registered
global packs, the selected Project's raw pack registrations (the current-directory
Project by default), and any additional `--pack` references. Missing caches are
unknown, not proof that installations are current. `--refresh` writes discovery
metadata under the current user's `LINKAR_HOME/update-info/`.
Remote refresh and background notices require POSIX locking; cached reads and
ordinary CLI help do not acquire that lock or require the worker platform.

The engine probe reads the latest stable published GitHub release. When there is
no published stable release it reports `no_stable_release`; it does not qualify
main CI as a substitute. Applying updates retains its existing release/main-CI
selection policy and complete preflight.

Pack probes read local Git identity and `git ls-remote` for the tracked remote
reference. No clone, fetch, checkout, reset, binding or template execution occurs.
For local checkouts, discovery follows the current branch's configured upstream;
without one, it reports `local`. It never maintains those files. Global remote
packs are observed at their existing cache; an uncached pack remains `not_cached`
and is never materialized by discovery. Project revision locks and explicit
commit/tag references remain `pinned`. Branch names take precedence if a tag has
the same name, consistent with the updater.

`upstream_changed` means different commits, not proof of ancestry, fast-forward
safety, compatibility or a newer semantic pack version. Packs can contain many
independently versioned templates. The validating updater remains responsible
for compatibility checks and fast-forward admission; Project lock changes use
the existing explicit Project pack command.

## Structured result for future clients

JSON/YAML results have `schema_version: 1` and `kind: update_info`:

- `linkar`: running `installed_version`, observed `latest_version`, release URL,
  `update_available` (newer stable version only), `checked_at`, `stale`, and `error`.
- `packs`: registration identity and scope, local root, observed installed/remote
  revisions, pin and maintenance policy, status, availability, timestamp and error.
- `last_attempt_at`: latest refresh attempt, including an unsuccessful attempt.
- `qualification: not_evaluated` and `project_locks: unchanged` are explicit.
- `complete` requires fresh successful observations for every included component.
  Pinned and externally maintained components can be observed without a candidate.

Timestamps are Unix seconds in UTC. Pack installed identities are snapshots at
their check times, not live process or environment attestations. An installed
revision is reported only after observing local Git HEAD; a recorded Project
lock alone never proves installation. `locked_revision` remains separate, with
`pin_matches` false for an observed mismatch and null for an unobserved checkout.
A cached read can return `ok: true` while `complete: false`: the cache request succeeded, but discovery
is incomplete/stale. Unknown availability is JSON `null`, never an invented
up-to-date result. An explicit refresh with unavailable/invalid remote metadata
returns `ok: false` and a nonzero exit; retain per-component error/stale fields.

A failed refresh keeps last-good remote metadata and its original successful
timestamp, adds a safe error code and marks the observation stale. It does not
replace a known candidate with a fabricated current version. Remote exceptions
and credential-bearing URLs are not copied into results. Cache identity includes
the user's selected registrations and Project context, so one context cannot
reuse another's pack results.

Future SeqWatch integration can call `updates --refresh --format json` explicitly
under its dedicated account and store these observations separately from approved
deployment revisions. This command does not enroll agents, send results anywhere,
or implement a SeqWatch maintenance handshake.

## Interactive behavior and limits

After ordinary interactive CLI commands finish, Linkar displays known update
notices on stderr. A last-good stale notice is labeled cached/refresh-needed.
It rechecks a candidate pack's local HEAD within a short shared local budget,
suppressing that notice when the checkout has changed since observation. Engine
version comparison uses the currently loaded CLI version on every invocation.

If the last attempt is older than 24 hours (or absent), the CLI starts a detached
metadata worker. It never waits for foreground network discovery. The first cold
invocation normally has no notice; later invocations can use the completed cache.
Concurrent workers use a per-context nonblocking lock and recheck the timestamp
under that lock. Failed attempts also back off for 24 hours. An explicit
`updates --refresh` bypasses this interval and reports failure instead of hiding it.

Metadata operations use short timeouts and a shared 10-second probe budget;
remaining probes report timeout when exhausted. The detached worker also has a
12-second watchdog covering DNS/socket stalls. No background template or installer
is ever started. Cache files are atomically replaced with private permissions;
corrupt/missing/special-file caches are treated as unknown. Read-only homes,
network failures and notice errors never alter the original CLI exit outcome.

Both stdout and stderr must be terminals. Notices/background refresh are disabled
for JSON/YAML formats, redirected output, shell completion, `update`, `updates`,
MCP and server commands. `python -m linkar.machine` never invokes the notice hook.
Set `LINKAR_NO_UPDATE_CHECK=1` for an explicit automatic-notice opt-out. Set
`LINKAR_OFFLINE=1` to disable automatic notices and disallow explicit discovery
network probes. These variables do not impose an offline sandbox on arbitrary
templates. Machine-readable commands stay usable without enabling background work.
