"""Cached update discovery for humans and automation, independent of the updater."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from urllib.error import HTTPError

from packaging.version import Version

from linkar import __version__
from linkar.errors import ProjectValidationError
from linkar.assets import asset_cache_dir, is_remote_asset_ref, parse_remote_ref, github_clone_url, git_clone_url
from linkar.runtime.config import linkar_home_dir, load_global_config
from linkar.runtime.projects import load_project, discover_project
from . import discovery

TTL = 24 * 60 * 60
REFRESH_BUDGET = 10


def scope(project: str | None = None, packs: tuple[str, ...] = ()) -> dict:
    """Read registrations only: do not resolve assets, bindings or clone packs."""
    config = load_global_config()
    selected = load_project(project) if project else discover_project()
    entries = []
    groups = [("global", config.data.get("packs", []))]
    if selected:
        groups.append(("project", selected.data.get("packs", [])))
    groups.append(("explicit", list(packs)))
    for owner, values in groups:
        for value in values:
            item = {"ref": value} if isinstance(value, str) else value
            if not isinstance(item, dict) or not isinstance(item.get("ref"), str):
                raise ProjectValidationError("Invalid pack registration")
            ref = item["ref"]
            base, requested = parse_remote_ref(ref) if is_remote_asset_ref(ref) else (ref, None)
            root = asset_cache_dir(ref) if is_remote_asset_ref(ref) else Path(ref).expanduser().resolve()
            revision = item.get("revision")
            if revision is not None and (not isinstance(revision, str) or not discovery.SHA.fullmatch(revision)):
                raise ProjectValidationError("Pack lock must be a full Git revision")
            if revision and is_remote_asset_ref(ref):
                root = asset_cache_dir(f"{base}@{revision}")
            # Never persist credential-bearing refs or send them to Git.
            safe = True
            if is_remote_asset_ref(ref):
                try:
                    discovery.safe_url(github_clone_url(base) if base.startswith("github:") else git_clone_url(base))
                except ValueError:
                    safe = False
            label = item.get("id") or (ref if safe else "redacted-pack")
            if not isinstance(label, str) or any(ord(c) < 32 for c in label):
                raise ProjectValidationError("Invalid pack identifier")
            entries.append({"id": label, "scope": owner, "ref": ref if safe else "<redacted>",
                            "root": str(root), "requested": requested if safe else None,
                            "locked_revision": revision, "safe": safe})
    return {"project": str(selected.root) if selected else None, "packs": entries}


def cache_path(context: dict) -> Path:
    key = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
    return linkar_home_dir() / "update-info" / f"{key}.json"


def read_cache(path: Path) -> dict:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "r") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 512 * 1024:
                return {}
            data = json.loads(handle.read(512 * 1024 + 1))
        if (isinstance(data, dict) and data.get("schema_version") == 1
                and isinstance(data.get("linkar"), dict) and isinstance(data.get("packs"), list)):
            records = [data["linkar"], *data["packs"]]
            if any(not isinstance(item, dict) for item in records):
                return {}
            timestamps = [data.get("last_attempt_at"), *(item.get("checked_at") for item in records)]
            if any(value is not None and (type(value) not in {int, float} or not math.isfinite(value)) for value in timestamps):
                return {}
            latest = data["linkar"].get("latest_version")
            if latest is not None and (not isinstance(latest, str) or not re.fullmatch(r"\d+\.\d+\.\d+", latest)):
                return {}
            for item in data["packs"]:
                if any(value is not None and (not isinstance(value, str) or not discovery.SHA.fullmatch(value))
                       for value in (item.get("installed_revision"), item.get("latest_revision"))):
                    return {}
            return data
    except (OSError, ValueError):
        pass
    return {}


def write_cache(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, name = tempfile.mkstemp(prefix=".info-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump(data, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def fresh(timestamp: object, now: float) -> bool:
    return type(timestamp) in {int, float} and 0 <= now - timestamp < TTL


def result(context: dict, cached: dict) -> dict:
    now = time.time()
    prior = cached.get("linkar", {})
    engine = {"status": "not_checked", "latest_version": None, "checked_at": None,
              "error": None, **prior, "installed_version": __version__, "update_available": None}
    if engine.get("latest_version"):
        try:
            engine["update_available"] = Version(engine["latest_version"]) > Version(__version__)
        except (ValueError, TypeError):
            engine["latest_version"] = None
    engine["stale"] = bool(engine.get("error")) or not fresh(engine.get("checked_at"), now)
    packs = []
    cached_packs = cached.get("packs", [])
    for index, entry in enumerate(context["packs"]):
        prior = cached_packs[index] if index < len(cached_packs) and isinstance(cached_packs[index], dict) else {}
        if any(prior.get(key) != entry[key] for key in ("id", "scope", "ref", "root", "locked_revision")):
            prior = {}
        packs.append({"status": "not_checked", "installed_revision": None,
                      "latest_revision": None, "update_available": None, "checked_at": None,
                      "error": None, **entry, **prior,
                      "stale": bool(prior.get("error")) or not fresh(prior.get("checked_at"), now)})
    return {"schema_version": 1, "kind": "update_info", "ok": True,
            "project": context["project"],
            "qualification": "not_evaluated", "project_locks": "unchanged",
            "last_attempt_at": cached.get("last_attempt_at"),
            "linkar": engine, "packs": packs,
            "complete": not engine["stale"] and all(not p["stale"] for p in packs)}


def refresh(context: dict, *, force: bool = True) -> dict:
    try:
        import fcntl
    except ImportError:
        raise ProjectValidationError("Remote update discovery requires POSIX file locking") from None
    path = cache_path(context)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "r+") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise OSError("Invalid discovery lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            report = result(context, read_cache(path))
            return {**report, "ok": False, "refresh_status": "busy"}
        cached = read_cache(path)
        if not force and fresh(cached.get("last_attempt_at"), time.time()):
            return result(context, cached)
        report = result(context, cached)
        report["last_attempt_at"] = time.time()
        # Retain this attempt even on a killed worker; avoid a process storm.
        write_cache(path, report)
        deadline = time.monotonic() + REFRESH_BUDGET
        errors = []
        targets = [("linkar", report["linkar"]), *(("pack", item) for item in report["packs"])]
        for kind, item in targets:
            try:
                if os.environ.get("LINKAR_OFFLINE", "").lower() in {"1", "true", "yes"}:
                    raise discovery.DiscoveryError("offline")
                discovery.remaining(deadline)
                if kind == "linkar":
                    item.update(discovery.latest_release(deadline))
                    item["status"] = "checked"
                else:
                    _pack(item, deadline)
                item.update(checked_at=time.time(), error=None)
            except HTTPError as exc:
                item["error"] = "no_stable_release" if exc.code == 404 else "remote_unavailable"
                errors.append(item["error"])
            except (OSError, ValueError, TimeoutError) as exc:
                item["error"] = str(exc) if isinstance(exc, discovery.DiscoveryError) else "remote_unavailable"
                errors.append(item["error"])
        report.update(ok=not errors, refresh_status="failed" if errors else "completed")
        write_cache(path, report)
        return {**result(context, report), "ok": report["ok"], "refresh_status": report["refresh_status"]}


def _pack(item: dict, deadline: float) -> None:
    root = Path(item["root"])
    item["installed_revision"] = discovery.head(root, deadline)
    if not item["safe"]:
        raise discovery.DiscoveryError("unsafe_remote")
    ref = item["ref"]
    local = not is_remote_asset_ref(ref)
    if item.get("locked_revision"):
        item.update(status="pinned", update_available=False,
                    pin_matches=item["installed_revision"] == item["locked_revision"]
                    if item["installed_revision"] else None)
        return
    if local:
        try:
            branch = discovery.git(["symbolic-ref", "--quiet", "--short", "HEAD"], deadline, root)
            upstream = discovery.git(["for-each-ref", "--format=%(upstream:remotename) %(upstream:remoteref)",
                                      f"refs/heads/{branch}"], deadline, root).split()
            if len(upstream) != 2 or not upstream[1].startswith("refs/heads/"):
                item.update(status="local", update_available=None)
                return
            url = discovery.git(["remote", "get-url", upstream[0]], deadline, root)
            requested = upstream[1].removeprefix("refs/heads/")
        except discovery.DiscoveryError as exc:
            if str(exc) == "timeout":
                raise
            item.update(status="local", update_available=None)
            return
    else:
        base, requested = parse_remote_ref(ref)
        if requested and discovery.SHA.fullmatch(requested):
            item.update(status="pinned", update_available=False)
            return
        url = github_clone_url(base) if base.startswith("github:") else git_clone_url(base)
    remote = discovery.remote_revision(url, requested, deadline)
    item.update(remote)
    pinned = remote["reference_kind"] == "tag"
    different = bool(item["installed_revision"]) and item["installed_revision"] != remote["latest_revision"]
    item.update(status="pinned" if pinned else "not_cached" if not item["installed_revision"] else
                "upstream_changed" if different else "current",
                update_available=False if pinned else different if item["installed_revision"] else None,
                maintenance="external" if local else "linkar")


def update_info(*, project: str | None = None, packs: tuple[str, ...] = (), refresh_remote: bool = False) -> dict:
    context = scope(project, packs)
    return refresh(context) if refresh_remote else result(context, read_cache(cache_path(context)))
