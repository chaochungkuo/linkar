"""Best-effort terminal notices. Background discovery never runs a template."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from packaging.version import Version

from linkar import __version__
from . import discovery
from .information import REFRESH_BUDGET, cache_path, fresh, read_cache, refresh, result, scope


def enabled(args: list[str]) -> bool:
    if os.name != "posix":
        return False
    if any(os.environ.get(key, "").lower() in {"1", "true", "yes"}
           for key in ("LINKAR_NO_UPDATE_CHECK", "LINKAR_OFFLINE")):
        return False
    if os.environ.get("_LINKAR_COMPLETE") or not (sys.stdout.isatty() and sys.stderr.isatty()):
        return False
    if args and args[0] in {"update", "updates", "serve", "mcp", "completion"}:
        return False
    for index, value in enumerate(args):
        if value in {"--format=json", "--format=yaml"}:
            return False
        if value == "--format" and index + 1 < len(args) and args[index + 1] in {"json", "yaml"}:
            return False
    return True


def arguments(args: list[str]) -> tuple[str | None, tuple[str, ...]]:
    project = None
    packs = []
    for index, value in enumerate(args):
        for flag in ("--project", "--pack"):
            chosen = value.split("=", 1)[1] if value.startswith(flag + "=") else (
                args[index + 1] if value == flag and index + 1 < len(args) else None)
            if chosen:
                if flag == "--project":
                    project = chosen
                else:
                    packs.append(chosen)
    return project, tuple(packs)


def maybe_notice(args: list[str]) -> None:
    """Called after CLI output. Never change its result or contact a remote here."""
    try:
        if not enabled(args):
            return
        project, packs = arguments(args)
        context = scope(project, packs)
        cached = read_cache(cache_path(context))
        report = result(context, cached)
        engine = report["linkar"]
        if engine.get("latest_version") and Version(engine["latest_version"]) > Version(__version__):
            suffix = " (cached; refresh needed)" if engine["stale"] else ""
            print(f"Linkar update available: {__version__} -> {engine['latest_version']}{suffix}. Run: linkar update", file=sys.stderr)
        # A cache is a snapshot: suppress a notice if the local checkout has
        # since changed. Local probes share a short total budget; no network.
        deadline = time.monotonic() + 0.15
        for item in report["packs"]:
            if item.get("status") != "upstream_changed":
                continue
            if discovery.head(Path(item["root"]), deadline) != item.get("installed_revision"):
                continue
            action = "maintain the local checkout explicitly" if item.get("maintenance") == "external" else "run: linkar update --all --check"
            suffix = " Cached observation; refresh needed." if item["stale"] else ""
            print(f"Pack upstream changed: {item['id']}. {action} (not qualified for deployment).{suffix}", file=sys.stderr)
        if not fresh(cached.get("last_attempt_at"), time.time()):
            command = [sys.executable, "-m", "linkar.updates.notice", "--refresh"]
            if project:
                command += ["--project", project]
            for pack in packs:
                command += ["--pack", pack]
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    except Exception:
        # Advisory UX must not break help, completions, errors or execution.
        return


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", required=True)
    parser.add_argument("--project")
    parser.add_argument("--pack", action="append", default=[])
    args = parser.parse_args()
    # Includes DNS/socket stalls as well as ordinary per-operation timeouts.
    watchdog = threading.Timer(REFRESH_BUDGET + 2, lambda: os._exit(1))
    watchdog.daemon = True
    watchdog.start()
    try:
        refresh(scope(args.project, tuple(args.pack)), force=False)
    except Exception:
        pass
    finally:
        watchdog.cancel()


if __name__ == "__main__":
    main()
