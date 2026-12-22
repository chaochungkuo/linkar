"""Preflight all targets, then report each mutation without claiming atomicity."""
from __future__ import annotations

from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from uuid import uuid4
from urllib.parse import urlsplit

from packaging.specifiers import SpecifierSet
from packaging.version import Version

from linkar.assets import asset_cache_dir, github_clone_url, is_remote_asset_ref, git_clone_url, parse_remote_ref
from linkar.runtime.config import load_global_config, linkar_home_dir
from linkar.runtime.maintenance import maintenance_lock
from linkar.runtime.pack_validation import validate_pack
from linkar.runtime.shared import find_pack_spec_path, load_yaml, write_json
from linkar.errors import LinkarError
from .install import apply_installation, detect_installation
from .source import UpdateError, git, linkar_candidate, stage_repository
from .receipts import unresolved_receipts


def pack_check(root: Path, version: str) -> str:
    report = validate_pack(root, linkar_version=version)
    if not report["valid"]:
        messages = "; ".join(item["message"] for item in report["errors"][:5])
        raise UpdateError(f"Pack validation failed: {messages}")
    return "declared" if "compatibility" in load_yaml(find_pack_spec_path(root)) else "not_declared"


def plan_packs(config, temporary: Path, version: str, all_packs: bool) -> tuple[list[dict], list[dict]]:
    reports, actions = [], []
    for index, value in enumerate(config.data.get("packs", [])):
        item = {"ref": value} if isinstance(value, str) else value
        if not isinstance(item, dict) or not isinstance(item.get("ref"), str):
            raise UpdateError("Invalid global pack registration")
        ref = item["ref"]
        try:
            parts = urlsplit(ref.removeprefix("git+"))
        except ValueError:
            reports.append({"id": item.get("id", "invalid reference"), "status": "blocked",
                            "message": "Global pack reference is not a valid URL"})
            continue
        credential_url = bool(parts.password or (parts.scheme in {"http", "https"} and parts.username))
        display_ref = "<credential-bearing URL redacted>" if credential_url else ref
        public = {"id": item.get("id", display_ref), "ref": display_ref, "status": "unchanged"}
        reports.append(public)
        try:
            if credential_url:
                raise UpdateError("Use credential helpers, not credentials embedded in pack URLs")
            if not is_remote_asset_ref(ref):
                root = Path(ref).expanduser().resolve()
                public["compatibility"] = pack_check(root, version)
                public.update(status="skipped", message="Local checkout is maintained outside Linkar; no files changed")
                continue
            cache = asset_cache_dir(ref)
            before = None
            if cache.exists():
                if cache.is_symlink() or (cache / ".git").is_symlink() or not (cache / ".git").is_dir():
                    raise UpdateError("Pack cache is not an owned Git checkout")
                if git("status", "--porcelain", "--untracked-files=all", cwd=cache):
                    raise UpdateError("Pack cache has local changes; update stopped without resetting them")
                before = git("rev-parse", "HEAD", cwd=cache)
            public.update(before=before, after=before)
            if not all_packs:
                if before:
                    public["compatibility"] = pack_check(cache, version)
                else:
                    public.update(status="skipped", message="Not cached; use --all to stage and install this global pack")
                continue
            base, requested = parse_remote_ref(ref)
            url = github_clone_url(base) if base.startswith("github:") else git_clone_url(base)
            if before and git("remote", "get-url", "origin", cwd=cache) != url:
                raise UpdateError("Pack cache origin differs from the registered source")
            staged = temporary / f"pack-{index}"
            after, branch = stage_repository(url, staged, requested)
            public.update(target_revision=after, compatibility=pack_check(staged, version))
            if requested and branch is None:
                public.update(status="pinned", message="Explicit tag/commit is retained; choose a different reference explicitly")
                continue
            if before:
                current_branch = git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=cache, allow_failure=True)
                if current_branch != branch:
                    raise UpdateError("Cached branch differs from the registered branch; inspect it manually")
            if before == after:
                continue
            if before:
                # The staged clone has complete history; no shallow false negatives.
                try:
                    git("merge-base", "--is-ancestor", before, after, cwd=staged)
                except UpdateError:
                    raise UpdateError("Pack target is not a fast-forward; local history is preserved") from None
            public["status"] = "available"
            actions.append({"report": public, "cache": cache, "staged": staged,
                            "before": before, "after": after, "branch": branch, "url": url})
        except (LinkarError, OSError, ValueError) as exc:
            public.update(status="blocked", message=str(exc))
    return reports, actions


def install_pack(action: dict) -> None:
    cache, before = action["cache"], action["before"]
    if before:
        if (cache.is_symlink() or (cache / ".git").is_symlink() or not (cache / ".git").is_dir()
                or git("remote", "get-url", "origin", cwd=cache) != action["url"]
                or git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=cache, allow_failure=True) != action["branch"]
                or git("rev-parse", "HEAD", cwd=cache) != before
                or git("status", "--porcelain", "--untracked-files=all", cwd=cache)):
            raise UpdateError("Pack cache changed after preflight; it was not overwritten")
        git("fetch", str(action["staged"]), action["after"], cwd=cache)
        git("merge", "--ff-only", "--no-overwrite-ignore", action["after"], cwd=cache)
    else:
        cache.parent.mkdir(parents=True, exist_ok=True)
        staged_cache = cache.parent / f".{cache.name}-{uuid4().hex}"
        try:
            git("clone", "--no-checkout", "--", str(action["staged"]), str(staged_cache))
            git("checkout", "-B", action["branch"], action["after"], cwd=staged_cache)
            git("remote", "set-url", "origin", action["url"], cwd=staged_cache)
            git("update-ref", f"refs/remotes/origin/{action['branch']}", action["after"], cwd=staged_cache)
            git("symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{action['branch']}", cwd=staged_cache)
            git("branch", "--set-upstream-to", f"origin/{action['branch']}", cwd=staged_cache)
            if cache.exists() or cache.is_symlink():
                raise UpdateError("Pack cache appeared during update; inspect concurrent maintenance")
            staged_cache.rename(cache)
        finally:
            if staged_cache.exists():
                shutil.rmtree(staged_cache)
    if git("rev-parse", "HEAD", cwd=cache) != action["after"]:
        raise UpdateError("Pack update could not be verified")


def perform_update(*, all_packs: bool = False, check: bool = False) -> dict:
    report = {"kind": "update", "schema_version": 1, "ok": True, "check": check, "packs": [],
              "project_locks": "unchanged", "receipt": None}
    # Check mode uses only disposable staging; no global config/cache/lock writes.
    guard = nullcontext() if check else maintenance_lock(exclusive=True)
    with guard, tempfile.TemporaryDirectory(prefix="linkar-update-") as temporary:
        installation = detect_installation()
        current = {"manager": installation.manager, "before": installation.version,
                   "before_revision": installation.revision, "status": "unchanged", "target": None}
        report["linkar"] = current
        unresolved = unresolved_receipts(linkar_home_dir())
        if unresolved:
            current.update(status="blocked", message="Unresolved update receipts require operator recovery before another update")
            report.update(ok=False, outcome="blocked", unresolved_receipts=unresolved)
            return report
        candidate = linkar_candidate(Path(temporary) / "linkar")
        current.update(target=candidate["version"], target_revision=candidate["revision"],
                       after=installation.version, after_revision=installation.revision, source=candidate["source"])
        installed, selected = Version(installation.version), Version(candidate["version"])
        upgrade = selected > installed or (selected == installed and installation.revision is not None
                                           and installation.revision != candidate["revision"])
        effective = candidate["version"] if upgrade else installation.version
        if upgrade:
            current["status"] = "available"
            if installation.reason:
                current.update(status="blocked", message=installation.reason)
            python_version = ".".join(str(item) for item in sys.version_info[:3])
            if python_version not in SpecifierSet(candidate["requires_python"]):
                current.update(status="blocked", message="Selected Linkar release does not support this Python")
        elif selected < installed:
            current["message"] = "Installed version is newer; automatic downgrade is disabled"
        elif installation.reason:
            current["message"] = installation.reason
        config = load_global_config()
        config_bytes = config.path.read_bytes() if config.path.exists() else None
        packs, actions = plan_packs(config, Path(temporary), effective, all_packs)
        report["packs"] = packs
        if current["status"] == "blocked" or any(item["status"] == "blocked" for item in packs):
            report["ok"] = False
            return report
        if check or (not upgrade and not actions):
            return report
        if (config.path.read_bytes() if config.path.exists() else None) != config_bytes:
            raise UpdateError("Global configuration changed during preflight; retry the update")
        receipt_dir = linkar_home_dir() / "update-receipts"
        receipt_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        receipt = receipt_dir / f"{uuid4().hex}.json"
        descriptor = os.open(receipt, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        report["receipt"] = str(receipt)
        report["outcome"] = "applying"
        write_json(receipt, report)

        def recheck_context():
            if (config.path.read_bytes() if config.path.exists() else None) != config_bytes:
                raise UpdateError("Global configuration changed after preflight; remaining changes were stopped")
            if unresolved_receipts(linkar_home_dir(), exclude=receipt):
                raise UpdateError("Another unresolved update receipt appeared; remaining changes were stopped")

        try:
            if upgrade:
                recheck_context()
                current.update(status="updating", after=None, after_revision=None)
                write_json(receipt, report)
                apply_installation(installation, candidate)
                current.update(status="updated", after=candidate["version"], after_revision=candidate["revision"])
                write_json(receipt, report)
            for action in actions:
                recheck_context()
                action["report"].update(status="updating", after=None)
                write_json(receipt, report)
                install_pack(action)
                action["report"].update(status="updated", after=action["after"])
                write_json(receipt, report)
            report["outcome"] = "completed"
        except (UpdateError, OSError, ValueError) as exc:
            report.update(ok=False, outcome="needs_attention", message=str(exc))
            if current["status"] == "updating":
                current.update(status="needs_attention", after=None, after_revision=None)
            for action in actions:
                if action["report"]["status"] == "updating":
                    action["report"].update(status="needs_attention", after=None)
        finally:
            write_json(receipt, report)
        return report
