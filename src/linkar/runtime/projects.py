from __future__ import annotations

from pathlib import Path
from typing import Any

from linkar import __version__
from linkar.assets import ResolvedAsset, is_remote_asset_ref, update_remote_asset, resolve_asset_ref, resolve_asset_ref_at_revision
from linkar.errors import ProjectValidationError
from linkar.runtime.models import PackEntry, Project
from linkar.runtime.shared import derive_pack_id, find_template_spec_path, load_yaml, pack_entry_to_data, project_file, save_yaml


PROJECT_SCHEMA_VERSION = 1


def missing_project_error(action: str = "This command") -> ProjectValidationError:
    return ProjectValidationError(
        f"{action} requires an active project. Run it inside a directory containing project.yaml, "
        "pass --project PATH, or create one with 'linkar project init --name demo'."
    )


def load_project(path: str | Path) -> Project:
    root_path = Path(path).resolve()
    file_path = project_file(root_path)
    if not file_path.exists():
        raise ProjectValidationError(f"Project file not found: {file_path}")
    data = load_yaml(file_path)
    project_id = data.get("id")
    if not project_id:
        raise ProjectValidationError("project.yaml field 'id' is required")
    templates = data.setdefault("templates", [])
    if not isinstance(templates, list):
        raise ProjectValidationError("project.yaml field 'templates' must be a list")
    packs = data.setdefault("packs", [])
    if not isinstance(packs, list):
        raise ProjectValidationError("project.yaml field 'packs' must be a list")
    active_pack = data.get("active_pack")
    if active_pack is not None and not isinstance(active_pack, str):
        raise ProjectValidationError("project.yaml field 'active_pack' must be a string")
    linkar_metadata = data.get("linkar")
    if linkar_metadata is not None:
        if not isinstance(linkar_metadata, dict):
            raise ProjectValidationError("project.yaml field 'linkar' must be a mapping")
        schema_version = linkar_metadata.get("schema_version")
        if schema_version is not None and not isinstance(schema_version, int):
            raise ProjectValidationError("project.yaml field 'linkar.schema_version' must be an integer")
        if schema_version is not None and schema_version > PROJECT_SCHEMA_VERSION:
            raise ProjectValidationError(
                "project.yaml was created with a newer Linkar project schema. Please upgrade Linkar."
            )
        created_with = linkar_metadata.get("created_with")
        if created_with is not None and not isinstance(created_with, str):
            raise ProjectValidationError("project.yaml field 'linkar.created_with' must be a string")
    author = data.get("author")
    if author is not None:
        if not isinstance(author, dict):
            raise ProjectValidationError("project.yaml field 'author' must be a mapping")
        for key in ("name", "email", "organization"):
            value = author.get(key)
            if value is not None and not isinstance(value, str):
                raise ProjectValidationError(f"project.yaml field 'author.{key}' must be a string")
    return Project(root=file_path.parent, data=data)


def init_project(
    path: str | Path,
    project_id: str | None = None,
    *,
    author: dict[str, str] | None = None,
    initial_entries: list[dict[str, Any]] | None = None,
) -> Path:
    root = Path(path).resolve()
    root.mkdir(parents=True, exist_ok=True)
    file_path = root / "project.yaml"
    if file_path.exists():
        raise ProjectValidationError(f"Project already exists: {file_path}")
    data = {
        "id": project_id or root.name,
        "linkar": {
            "schema_version": PROJECT_SCHEMA_VERSION,
            "created_with": __version__,
        },
        "active_pack": None,
        "packs": [],
        "templates": initial_entries or [],
    }
    if author:
        data["author"] = author
    save_yaml(file_path, data)
    return file_path


def discover_project(start: str | Path | None = None) -> Project | None:
    root = Path.cwd() if start is None else Path(start).resolve()
    candidate = root / "project.yaml"
    if candidate.exists():
        return load_project(root)
    return None


def project_pack_entries(project: Project | None) -> list[PackEntry]:
    if project is None:
        return []
    entries: list[PackEntry] = []
    for item in project.data.get("packs", []):
        if isinstance(item, str):
            asset = resolve_asset_ref(item)
            entries.append(PackEntry(id=derive_pack_id(asset.ref), asset=asset))
            continue
        if not isinstance(item, dict):
            raise ProjectValidationError("project.yaml pack entries must be strings or mappings")
        ref = item.get("ref")
        if not ref or not isinstance(ref, str):
            raise ProjectValidationError("project.yaml pack entry field 'ref' is required")
        pack_id = item.get("id")
        if pack_id is not None and not isinstance(pack_id, str):
            raise ProjectValidationError("project.yaml pack entry field 'id' must be a string")
        binding = item.get("binding")
        if binding is not None and not isinstance(binding, str):
            raise ProjectValidationError("project.yaml pack entry field 'binding' must be a string")
        revision = item.get("revision")
        if revision is not None and not isinstance(revision, str):
            raise ProjectValidationError("project.yaml pack entry field 'revision' must be a string")
        asset = resolve_asset_ref_at_revision(ref, revision)
        entries.append(
            PackEntry(
                id=pack_id or derive_pack_id(asset.ref),
                asset=asset,
                binding=binding,
                locked_revision=revision,
            )
        )
    return entries


def get_active_pack_entry(project: Project | None) -> PackEntry | None:
    entries = project_pack_entries(project)
    if not entries:
        return None
    active_pack = project.data.get("active_pack") if project is not None else None
    if active_pack:
        for entry in entries:
            if entry.id == active_pack or entry.asset.ref == active_pack:
                return entry
    if len(entries) == 1:
        return entries[0]
    return None


def find_project_pack_entry(project: Project, identifier: str) -> PackEntry | None:
    for entry in project_pack_entries(project):
        if entry.id == identifier or entry.asset.ref == identifier:
            return entry
    return None


def list_configured_packs(project: str | Path | Project | None = None) -> list[dict[str, Any]]:
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Listing configured packs")
    active = project_obj.data.get("active_pack")
    return [
        {
            "id": entry.id,
            "ref": entry.asset.ref,
            "binding": entry.binding,
            "revision": entry.asset.revision,
            "active": active == entry.id or (active is None and len(project_obj.data.get("packs", [])) == 1),
        }
        for entry in project_pack_entries(project_obj)
    ]


def _project_pack_raw_entry(project: Project, entry: PackEntry) -> dict[str, Any] | str | None:
    for item in project.data.get("packs", []):
        if isinstance(item, str):
            if resolve_asset_ref(item).ref == entry.asset.ref:
                return item
            continue
        if not isinstance(item, dict):
            continue
        if item.get("id") == entry.id or item.get("ref") == entry.asset.ref:
            return item
    return None


def _templates_for_asset(asset: ResolvedAsset) -> list[dict[str, Any]]:
    templates_dir = asset.root / "templates"
    if not templates_dir.exists():
        return []
    templates: list[dict[str, Any]] = []
    for child in sorted(templates_dir.iterdir()):
        spec_path = find_template_spec_path(child)
        if not child.is_dir() or spec_path is None:
            continue
        spec = load_yaml(spec_path)
        templates.append(
            {
                "id": spec.get("id") or child.name,
                "version": spec.get("version"),
                "description": spec.get("description"),
                "required_inputs": [
                    name
                    for name, raw_spec in (spec.get("params") or {}).items()
                    if isinstance(raw_spec, dict) and raw_spec.get("required")
                ],
                "expected_outputs": list((spec.get("outputs") or {}).keys()) or ["results_dir"],
            }
        )
    return templates


def _compare_template_versions(
    locked_templates: list[dict[str, Any]],
    source_templates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    locked_by_id = {str(template.get("id")): template for template in locked_templates if template.get("id")}
    source_by_id = {str(template.get("id")): template for template in source_templates if template.get("id")}
    compared: list[dict[str, Any]] = []
    for template_id in sorted(set(locked_by_id) | set(source_by_id)):
        locked = locked_by_id.get(template_id)
        source = source_by_id.get(template_id)
        locked_version = locked.get("version") if locked else None
        source_version = source.get("version") if source else None
        if locked is None:
            status = "added"
        elif source is None:
            status = "removed"
        elif locked_version != source_version:
            status = "changed"
        else:
            status = "unchanged"
        template = source or locked or {}
        compared.append(
            {
                "id": template_id,
                "locked_version": locked_version,
                "latest_version": source_version,
                "status": status,
                "description": template.get("description"),
                "required_inputs": template.get("required_inputs") or [],
                "expected_outputs": template.get("expected_outputs") or [],
            }
        )
    return compared


def project_pack_status(
    *,
    project: str | Path | Project | None = None,
    check_remote: bool = False,
    include_templates: bool = False,
) -> list[dict[str, Any]]:
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Checking pack status")

    active = project_obj.data.get("active_pack")
    statuses: list[dict[str, Any]] = []
    entries = project_pack_entries(project_obj)
    for entry in entries:
        raw_entry = _project_pack_raw_entry(project_obj, entry)
        locked_revision = entry.locked_revision
        if isinstance(raw_entry, dict):
            raw_revision = raw_entry.get("revision")
            locked_revision = raw_revision if isinstance(raw_revision, str) else locked_revision

        remote = is_remote_asset_ref(entry.asset.ref)
        source_revision = entry.asset.revision
        checked_remote = False
        remote_revision: str | None = None
        if remote:
            source_asset = resolve_asset_ref(entry.asset.ref)
            source_revision = source_asset.revision
            if check_remote:
                update_result = update_remote_asset(entry.asset.ref)
                checked_remote = True
                after = update_result.after
                if isinstance(after, str) and after:
                    remote_revision = after
                    source_revision = after
                    source_asset = resolve_asset_ref(entry.asset.ref)

        comparison_revision = remote_revision or source_revision
        if not remote:
            status = "local"
        elif not locked_revision:
            status = "unlocked"
        elif comparison_revision and comparison_revision != locked_revision:
            status = "update_available"
        else:
            status = "current"

        payload = {
            "id": entry.id,
            "ref": entry.asset.ref,
            "binding": entry.binding,
            "active": active == entry.id or (active is None and len(project_obj.data.get("packs", [])) == 1),
            "remote": remote,
            "locked_revision": locked_revision,
            "source_revision": source_revision,
            "remote_revision": remote_revision,
            "checked_remote": checked_remote,
            "status": status,
        }
        if include_templates:
            locked_templates = _templates_for_asset(entry.asset)
            if remote and (source_revision != entry.asset.revision):
                source_templates = _templates_for_asset(source_asset)
                payload["templates"] = _compare_template_versions(locked_templates, source_templates)
            else:
                payload["templates"] = [
                    {
                        "id": template.get("id"),
                        "locked_version": template.get("version"),
                        "latest_version": template.get("version"),
                        "status": "unchanged",
                        "description": template.get("description"),
                        "required_inputs": template.get("required_inputs") or [],
                        "expected_outputs": template.get("expected_outputs") or [],
                    }
                    for template in locked_templates
                ]
        statuses.append(payload)
    return statuses


def update_project_pack(
    identifier: str | None = None,
    *,
    project: str | Path | Project | None = None,
    all_packs: bool = False,
) -> list[dict[str, Any]]:
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Updating packs")

    if all_packs:
        entries = project_pack_entries(project_obj)
    else:
        if not identifier:
            entry = get_active_pack_entry(project_obj)
            if entry is None:
                raise ProjectValidationError("No active pack configured")
        else:
            entry = find_project_pack_entry(project_obj, identifier)
            if entry is None:
                raise ProjectValidationError(f"Pack not found in project: {identifier}")
        entries = [entry]
    if not entries:
        raise ProjectValidationError("No packs configured in project")
    results: list[dict[str, Any]] = []
    for entry in entries:
        result = update_remote_asset(entry.asset.ref).as_dict() | {"id": entry.id, "binding": entry.binding}
        after_revision = result.get("after")
        if isinstance(after_revision, str) and after_revision:
            for item in project_obj.data.get("packs", []):
                if not isinstance(item, dict):
                    continue
                if item.get("id") == entry.id or item.get("ref") == entry.asset.ref:
                    item["revision"] = after_revision
                    break
        results.append(result)
    save_yaml(project_obj.root / "project.yaml", project_obj.data)
    return results


def get_project_author(project: str | Path | Project | None = None) -> dict[str, str] | None:
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Showing project author metadata")
    author = project_obj.data.get("author")
    if not isinstance(author, dict):
        return None
    result = {
        key: value
        for key in ("name", "email", "organization")
        if isinstance((value := author.get(key)), str) and value
    }
    return result or None


def set_project_author(
    *,
    name: str | None = None,
    email: str | None = None,
    organization: str | None = None,
    project: str | Path | Project | None = None,
) -> dict[str, str]:
    if not any(value is not None for value in (name, email, organization)):
        raise ProjectValidationError("Provide at least one author field to set")
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Updating project author metadata")
    author = dict(get_project_author(project_obj) or {})
    if name is not None:
        author["name"] = name
    if email is not None:
        author["email"] = email
    if organization is not None:
        author["organization"] = organization
    project_obj.data["author"] = author
    save_yaml(project_obj.root / "project.yaml", project_obj.data)
    return author


def clear_project_author(project: str | Path | Project | None = None) -> None:
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Clearing project author metadata")
    project_obj.data.pop("author", None)
    save_yaml(project_obj.root / "project.yaml", project_obj.data)


def add_project_pack(
    ref: str,
    *,
    project: str | Path | Project | None = None,
    pack_id: str | None = None,
    binding: str | None = None,
    activate: bool = False,
) -> dict[str, Any]:
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Adding a pack")
    asset = resolve_asset_ref(ref)
    resolved_id = pack_id or derive_pack_id(asset.ref)
    for entry in project_pack_entries(project_obj):
        if entry.id == resolved_id:
            raise ProjectValidationError(f"Pack id already exists in project: {resolved_id}")
        if entry.asset.ref == asset.ref:
            raise ProjectValidationError(f"Pack already exists in project: {asset.ref}")
    entry = PackEntry(id=resolved_id, asset=asset, binding=binding)
    project_obj.data.setdefault("packs", []).append(pack_entry_to_data(entry, include_revision=True))
    if activate or len(project_obj.data["packs"]) == 1:
        project_obj.data["active_pack"] = resolved_id
    save_yaml(project_obj.root / "project.yaml", project_obj.data)
    return {
        "id": resolved_id,
        "ref": asset.ref,
        "binding": binding,
        "revision": asset.revision,
        "active": project_obj.data.get("active_pack") == resolved_id,
    }


def set_active_pack(
    identifier: str,
    *,
    project: str | Path | Project | None = None,
) -> dict[str, Any]:
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Selecting an active pack")
    entry = find_project_pack_entry(project_obj, identifier)
    if entry is None:
        raise ProjectValidationError(f"Pack not found in project: {identifier}")
    project_obj.data["active_pack"] = entry.id
    save_yaml(project_obj.root / "project.yaml", project_obj.data)
    return {
        "id": entry.id,
        "ref": entry.asset.ref,
        "binding": entry.binding,
        "revision": entry.asset.revision,
        "active": True,
    }


def remove_project_pack(
    identifier: str,
    *,
    project: str | Path | Project | None = None,
) -> dict[str, Any]:
    if isinstance(project, (str, Path)):
        project_obj = load_project(project)
    elif project is None:
        project_obj = discover_project()
    else:
        project_obj = project
    if project_obj is None:
        raise missing_project_error("Removing a pack")
    entry = find_project_pack_entry(project_obj, identifier)
    if entry is None:
        raise ProjectValidationError(f"Pack not found in project: {identifier}")
    kept: list[dict[str, Any] | str] = []
    for item in project_obj.data.get("packs", []):
        if isinstance(item, str):
            if resolve_asset_ref(item).ref == entry.asset.ref:
                continue
            kept.append(item)
            continue
        if item.get("id") == entry.id or item.get("ref") == entry.asset.ref:
            continue
        kept.append(item)
    project_obj.data["packs"] = kept
    if project_obj.data.get("active_pack") == entry.id:
        remaining_entries = project_pack_entries(project_obj)
        project_obj.data["active_pack"] = remaining_entries[0].id if remaining_entries else None
    save_yaml(project_obj.root / "project.yaml", project_obj.data)
    return {
        "id": entry.id,
        "ref": entry.asset.ref,
        "binding": entry.binding,
        "revision": entry.asset.revision,
    }


def latest_project_output(project: Project | None, key: str, template_id: str | None = None) -> Any | None:
    if project is None:
        return None
    templates = project.data.get("templates", [])
    for item in reversed(templates):
        if template_id is not None and item.get("id") != template_id:
            continue
        outputs = item.get("outputs") or {}
        if key in outputs:
            return outputs[key]
    return None
