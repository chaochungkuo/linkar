"""Small, parameter-free project summaries and batch imports for automation."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from linkar.errors import ProjectValidationError
from linkar.runtime.config import get_global_author
from linkar.runtime.models import Project
from linkar.runtime.projects import discover_project, init_project, load_project
from linkar.runtime.runs import (
    build_adopted_project_entry, collect_outputs_from_declared,
    load_template_outputs_contract, metadata_workspace,
)
from linkar.runtime.shared import save_yaml


def _path(value: Any, label: str) -> Path:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ProjectValidationError(f"{label} must be a non-empty path")
    return Path(value).expanduser().resolve()


def _summary(project: Project) -> dict[str, Any]:
    items = []
    for entry in project.data.get("templates", []):
        path = entry.get("history_path") or entry.get("path")
        meta = entry.get("meta")
        items.append({
            "template": entry.get("id"), "instance_id": entry.get("instance_id"),
            "path": path, "state": entry.get("state") or "unknown",
            "adopted": bool(entry.get("adopted")),
            "workspace_exists": bool(path and (project.root / path).is_dir()),
            "metadata_exists": bool(meta and (project.root / meta).is_file()),
        })
    return {"kind": "project_status", "id": project.data["id"], "path": str(project.root),
            "count": len(items), "items": items}


def project_status(project: str | None = None) -> dict[str, Any]:
    """Report the last recorded state separately from current file availability."""
    obj = load_project(_path(project, "project")) if project is not None else discover_project()
    if obj is None:
        raise ProjectValidationError("No current project. Supply a project path.")
    return _summary(obj)


def _import_entries(project: Project, refs: list[str]) -> list[dict[str, Any]]:
    """Validate the entire batch in memory. Never collect into another user's workspace."""
    entries = list(project.data.get("templates", []))
    ids = {e.get("instance_id") for e in entries}
    paths = {(project.root / e["meta"]).resolve() for e in entries if e.get("meta")}
    for ref in refs:
        source = _path(ref, "adopt entry")
        meta = (source / ".linkar/meta.json" if source.is_dir() else source).resolve()
        if not meta.is_file() or meta.suffix != ".json":
            raise ProjectValidationError(f"Run metadata not found: {meta}")
        data = json.loads(meta.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("machine_execution"):
            raise ProjectValidationError(f"Expected ordinary Linkar run metadata: {meta}")
        workspace = metadata_workspace(data, meta, None)
        if not workspace.is_dir():
            raise ProjectValidationError(f"Run directory not found: {workspace}")
        declared = data.get("declared_outputs") or {"results_dir": {}}
        data["outputs"] = {
            **load_template_outputs_contract(workspace, data),
            **collect_outputs_from_declared(declared, workspace),
        }
        entry = build_adopted_project_entry(project, data, outdir=workspace, meta_path=meta)
        if entry["instance_id"] in ids or meta in paths:
            raise ProjectValidationError(f"Run already present: {entry['instance_id']}")
        if data.get("state") in ("completed", "failed", "rendered", "running", "interrupted"):
            entry["state"] = data["state"]
        ids.add(entry["instance_id"])
        paths.add(meta)
        entries.append(entry)
    return entries


def change_project(payload: dict[str, Any], *, create: bool) -> dict[str, Any]:
    """Create a named child project or adopt existing run directories in one ledger write."""
    allowed = {"parent", "name", "adopt"} if create else {"project", "adopt"}
    if set(payload) - allowed:
        raise ProjectValidationError(f"Unexpected fields. Allowed: {', '.join(sorted(allowed))}")
    refs = payload.get("adopt", [])
    if not isinstance(refs, list) or (not create and not refs):
        raise ProjectValidationError("adopt must be a list of run paths, non-empty for adoption")
    try:
        if create:
            parent = _path(payload.get("parent"), "parent")
            name = payload.get("name")
            if (not isinstance(name, str) or not name.strip() or name in (".", "..")
                    or Path(name).name != name or "\x00" in name or (parent / name).is_symlink()):
                raise ProjectValidationError("name must be a single project directory name")
            obj = Project(root=parent / name, data={"id": name})
        else:
            target = _path(payload.get("project"), "project")
            if not target.is_dir() and target.name != "project.yaml":
                raise ProjectValidationError("project must be a directory or project.yaml")
            obj = load_project(target)
        entries = _import_entries(obj, refs)
        obj.data["templates"] = entries
        if create:
            init_project(obj.root, project_id=name, author=get_global_author(), initial_entries=entries)
        else:
            save_yaml(obj.root / "project.yaml", obj.data)
        return _summary(obj)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
        raise ProjectValidationError(f"Cannot import project or run metadata: {exc}") from exc
