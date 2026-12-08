"""Resolve immutable GitHub targets and stage Git trees away from live caches."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

try:
    import tomllib
except ImportError:  # Python 3.9/3.10
    import tomli as tomllib

from packaging.version import Version
from packaging.specifiers import InvalidSpecifier, SpecifierSet

from linkar.errors import LinkarError

REPOSITORY = "chaochungkuo/linkar"
SOURCE_URL = f"https://github.com/{REPOSITORY}.git"


class UpdateError(LinkarError):
    pass


def git(*args: str, cwd: Path | None = None, allow_failure: bool = False) -> str:
    try:
        result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=120,
                                env=_git_environment())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError("Git update check failed or timed out") from exc
    if result.returncode and not allow_failure:
        # Remote errors can echo credential-bearing URLs/configuration.
        raise UpdateError("Git operation refused; inspect repository access and local changes")
    return result.stdout.strip() if result.returncode == 0 else ""


def _git_environment():
    import os
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def github_json(path: str, *, missing_ok: bool = False):
    request = Request(f"https://api.github.com/repos/{REPOSITORY}/{path}",
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "linkar-updater"})
    try:
        with urlopen(request, timeout=20) as response:
            body = response.read(2 * 1024 * 1024 + 1)
        if len(body) > 2 * 1024 * 1024:
            raise UpdateError("GitHub response exceeds the metadata limit")
        return json.loads(body)
    except HTTPError as exc:
        if missing_ok and exc.code == 404:
            return None
        raise UpdateError(f"GitHub update metadata unavailable (HTTP {exc.code})") from None
    except (URLError, TimeoutError, ValueError) as exc:
        raise UpdateError("GitHub update metadata unavailable or invalid") from exc


def stage_repository(url: str, destination: Path, ref: str | None = None) -> tuple[str, str | None]:
    parts = urlsplit(url)
    if parts.password or (parts.scheme in {"http", "https"} and parts.username):
        raise UpdateError("Use credential helpers, not credentials embedded in pack URLs")
    git("clone", "--no-checkout", "--", url, str(destination))
    if ref:
        # Branches move; tags/commit references remain pinned by this updater.
        branch = ref if git("show-ref", "--verify", f"refs/remotes/origin/{ref}",
                            cwd=destination, allow_failure=True) else None
        selected = f"refs/remotes/origin/{ref}" if branch else ref
    else:
        symbolic = git("symbolic-ref", "refs/remotes/origin/HEAD", cwd=destination)
        branch = symbolic.removeprefix("refs/remotes/origin/")
        selected = symbolic
    sha = git("rev-parse", "--verify", "--end-of-options", f"{selected}^{{commit}}", cwd=destination)
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise UpdateError("Update target must resolve to a full commit")
    git("checkout", "--detach", sha, cwd=destination)
    return sha, branch


def linkar_candidate(destination: Path) -> dict:
    release = github_json("releases/latest", missing_ok=True)
    tag = None
    if release is not None:
        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            raise UpdateError("Latest release metadata is not a stable release")
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not re.fullmatch(r"v?\d+\.\d+\.\d+", tag):
            raise UpdateError("Latest release has an unsupported version tag")
    sha, _ = stage_repository(SOURCE_URL, destination, f"refs/tags/{tag}" if tag else "main")
    if tag is None:
        runs = github_json(f"actions/runs?head_sha={sha}&per_page=100")
        if not isinstance(runs, dict) or not isinstance(runs.get("workflow_runs"), list):
            raise UpdateError("Invalid GitHub CI metadata")
        candidates = [run for run in runs.get("workflow_runs", []) if isinstance(run, dict)
                      if run.get("head_sha") == sha and run.get("head_branch") == "main"
                      and run.get("event") in {"push", "workflow_dispatch"}
                      and run.get("path") == ".github/workflows/ci.yml"]
        if any(type(run.get("id")) is not int or type(run.get("run_attempt", 1)) is not int for run in candidates):
            raise UpdateError("Invalid GitHub CI run identity metadata")
        latest = max(candidates, key=lambda run: (run.get("id", 0), run.get("run_attempt", 0)), default=None)
        if latest is None or latest.get("status") != "completed" or latest.get("conclusion") != "success":
            raise UpdateError("No stable release and latest main commit has no successful completed CI")
    try:
        with (destination / "pyproject.toml").open("rb") as handle:
            metadata = tomllib.load(handle).get("project", {})
    except (OSError, ValueError) as exc:
        raise UpdateError("Candidate package metadata is unavailable or invalid") from exc
    if metadata.get("name") != "linkar" or not isinstance(metadata.get("version"), str):
        raise UpdateError("Candidate does not identify a Linkar package")
    try:
        version = Version(metadata["version"])
    except ValueError as exc:
        raise UpdateError("Candidate has an invalid package version") from exc
    requirement = metadata.get("requires-python", "")
    if not isinstance(requirement, str):
        raise UpdateError("Candidate has an invalid Python requirement")
    try:
        SpecifierSet(requirement)
    except InvalidSpecifier as exc:
        raise UpdateError("Candidate has an invalid Python requirement") from exc
    if version.is_prerelease or version.is_devrelease:
        raise UpdateError("Automatic updates select stable versions only")
    if tag and version != Version(tag.removeprefix("v")):
        raise UpdateError("Release tag and package version disagree")
    return {"version": str(version), "revision": sha,
            "source": "release" if tag else "ci_main", "requires_python": requirement}
