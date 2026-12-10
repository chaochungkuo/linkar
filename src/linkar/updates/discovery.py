"""Bounded, read-only remote metadata probes; never qualify or install software."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time
from urllib.request import Request, urlopen
from urllib.parse import urlsplit

from packaging.version import Version

REPOSITORY = "chaochungkuo/linkar"
LIMIT = 128 * 1024
SHA = re.compile(r"[a-f0-9]{40}")


class DiscoveryError(ValueError):
    pass


def remaining(deadline: float) -> float:
    value = deadline - time.monotonic()
    if value <= 0:
        raise DiscoveryError("timeout")
    return value


def git(args: list[str], deadline: float, root: Path | None = None) -> str:
    timeout = min(2, remaining(deadline))
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false",
           "SSH_ASKPASS": "/bin/false", "GIT_OPTIONAL_LOCKS": "0"}
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=2")
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=root,
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
            env=env, start_new_session=True)
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise DiscoveryError("timeout") from None
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=1)
        if code:
            raise DiscoveryError("git_unavailable")
        output.seek(0)
        data = output.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise DiscoveryError("metadata_too_large")
    return data.decode("utf-8").strip()


def head(root: Path, deadline: float) -> str | None:
    try:
        value = git(["rev-parse", "HEAD"], deadline, root)
        return value if SHA.fullmatch(value) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def safe_url(url: str) -> str:
    if any(ord(c) < 32 for c in url):
        raise DiscoveryError("unsafe_remote")
    parts = urlsplit(url)
    if (parts.password or (parts.scheme in {"http", "https"} and parts.username)
            or parts.query or parts.fragment):
        raise DiscoveryError("unsafe_remote")
    if parts.scheme in {"https", "ssh", "file"}:
        return url
    # Git's common SCP-style SSH notation. No arbitrary remote helpers.
    if re.fullmatch(r"[\w.-]+@[\w.-]+:[\w./-]+", url):
        return url
    raise DiscoveryError("unsupported_remote")


def latest_release(deadline: float) -> dict:
    request = Request(f"https://api.github.com/repos/{REPOSITORY}/releases/latest",
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "linkar-update-info"})
    with urlopen(request, timeout=min(2, remaining(deadline))) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise DiscoveryError("metadata_too_large")
    payload = json.loads(data)
    if not isinstance(payload, dict) or payload.get("draft") or payload.get("prerelease"):
        raise DiscoveryError("invalid_release")
    tag = payload.get("tag_name")
    if not isinstance(tag, str) or not re.fullmatch(r"v?\d+\.\d+\.\d+", tag):
        raise DiscoveryError("invalid_release")
    version = Version(tag.removeprefix("v"))
    return {"latest_version": str(version),
            "release_url": f"https://github.com/{REPOSITORY}/releases/tag/{tag}"}


def remote_revision(url: str, requested: str | None, deadline: float) -> dict:
    url = safe_url(url)
    branch = requested if requested and requested.startswith("refs/heads/") else f"refs/heads/{requested}" if requested else "HEAD"
    tag = requested if requested and requested.startswith("refs/tags/") else f"refs/tags/{requested}"
    if requested and requested.startswith("refs/tags/"):
        refs = [tag, tag + "^{}"]
    elif requested and requested.startswith("refs/heads/"):
        refs = [branch]
    else:
        refs = [branch, tag, tag + "^{}"] if requested else ["HEAD"]
    rows = git(["ls-remote", "--", url, *refs], deadline)
    values = {}
    for row in rows.splitlines():
        sha, name = row.split("\t", 1)
        if not SHA.fullmatch(sha):
            raise DiscoveryError("invalid_remote_revision")
        values[name] = sha
    if branch in values:
        return {"latest_revision": values[branch], "reference_kind": "branch"}
    if tag in values:
        return {"latest_revision": values.get(tag + "^{}", values[tag]), "reference_kind": "tag"}
    raise DiscoveryError("remote_ref_unavailable")
