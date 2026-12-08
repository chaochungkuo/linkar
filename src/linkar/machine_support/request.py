"""Strict, local-only machine requests and immutable input capture."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

from linkar.errors import LinkarError


class MachineError(LinkarError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def sha256(path: Path) -> str:
    result = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise MachineError("invalid_state", "Checksum input must be a regular file")
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def canonical_hash(document: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def absolute_path(value: Any, label: str) -> Path:
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        raise MachineError("invalid_request", f"{label} must be an absolute local path")
    path = Path(value)
    if ".." in path.parts or path != path.resolve():
        raise MachineError("invalid_request", f"{label} must not traverse symlinks or parents")
    return path


def read_request(path: Path) -> dict[str, Any]:
    document = read_regular_json(path, limit=1024 * 1024)
    fields = {"schema_version", "execution_id", "template_id", "pack", "workspace",
              "params", "frozen_inputs", "pack_revision"}
    if not isinstance(document, dict) or set(document) - fields:
        raise MachineError("invalid_request", "Unknown machine request fields")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise MachineError("unsupported_version", "schema_version must be 1")
    for field in ("execution_id", "template_id"):
        if not isinstance(document.get(field), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", document[field]):
            raise MachineError("invalid_request", f"Invalid {field}")
    pack = absolute_path(document.get("pack"), "pack")
    workspace = absolute_path(document.get("workspace"), "workspace")
    if not pack.is_dir() or workspace == pack or workspace.is_relative_to(pack) or pack.is_relative_to(workspace):
        raise MachineError("invalid_request", "Pack and workspace must be separate local directories")
    if not isinstance(document.get("params"), dict):
        raise MachineError("invalid_request", "params must be a mapping")
    if not isinstance(document.get("frozen_inputs", []), list):
        raise MachineError("invalid_request", "frozen_inputs must be an array")
    seen = set()
    for item in document.get("frozen_inputs", []):
        if not isinstance(item, dict) or set(item) != {"param", "sha256"}:
            raise MachineError("invalid_request", "Frozen inputs need param and sha256")
        if not isinstance(item["param"], str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,127}", item["param"]) or item["param"] in seen:
            raise MachineError("invalid_request", "Duplicate or invalid frozen input param")
        seen.add(item["param"])
        if not isinstance(item["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
            raise MachineError("invalid_request", "Invalid frozen input checksum")
        absolute_path(document["params"].get(item["param"]), "frozen input")
    revision = document.get("pack_revision")
    if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40,64}", revision)):
        raise MachineError("invalid_request", "pack_revision must be a full Git commit")
    return document


def read_regular_json(path: Path, *, limit: int = 4 * 1024 * 1024) -> dict[str, Any]:
    value = json.loads(read_regular_text(path, limit=limit), parse_constant=reject_nonfinite)
    if not isinstance(value, dict):
        raise MachineError("invalid_state", "Expected a machine JSON object")
    return value


def read_regular_text(path: Path, *, limit: int = 4 * 1024 * 1024) -> str:
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise MachineError("invalid_state", "Machine JSON must be a bounded regular file")
        content = handle.read(limit + 1)
        if len(content) > limit:
            raise MachineError("invalid_state", "Machine document grew beyond its bound")
    return content


def reject_nonfinite(value: str):
    raise MachineError("invalid_request", "Nonfinite JSON numbers are unsupported")


def verify_revision(document: dict[str, Any]) -> None:
    revision = document.get("pack_revision")
    if revision is None:
        return
    result = subprocess.run(["git", "-C", document["pack"], "rev-parse", "HEAD"],
                            capture_output=True, text=True, timeout=10)
    clean = subprocess.run(["git", "-C", document["pack"], "status", "--porcelain", "--untracked-files=normal"],
                           capture_output=True, text=True, timeout=10)
    if result.returncode or clean.returncode or result.stdout.strip() != revision or clean.stdout.strip():
        raise MachineError("pack_changed", "Pack revision must match a clean local checkout")


def copy_tree(source: Path, destination: Path) -> None:
    excluded = {".git", ".pixi", ".linkar", "__pycache__", ".pytest_cache", ".rattler-cache"}
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.name in excluded:
            continue
        if item.is_symlink():
            raise MachineError("unsafe_bundle", "Machine bundles cannot contain symlinks")
        target = destination / item.name
        if item.is_dir():
            copy_tree(item, target)
        elif item.is_file():
            shutil.copy2(item, target)


def bundle_hashes(workspace: Path) -> dict[str, str]:
    paths = list(workspace.rglob("*"))
    result = {}
    for path in paths:
        relative = path.relative_to(workspace)
        if relative.parts[0] == "results":
            continue
        if path.is_symlink():
            raise MachineError("unsafe_bundle", "Prepared bundle contains a symlink")
        if not path.is_file():
            continue
        if relative.parts[:2] == (".linkar", "machine") and relative.parts[2:3] not in {("pack",), ("frozen",)}:
            continue
        if relative.parts[0] == ".linkar" and relative.parts[1:2] != ("machine",):
            continue
        result[relative.as_posix()] = sha256(path)
    return result
