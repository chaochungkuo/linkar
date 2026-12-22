"""Optional declarative pack guidance and sensitive parameter handling."""
from __future__ import annotations

import math
import re
import shlex
from pathlib import Path, PureWindowsPath
from typing import Any

import yaml

from linkar.errors import LinkarError, TemplateValidationError
from linkar.runtime.models import TemplateSpec
from linkar.runtime.shared import format_env_value, parse_param_value

USAGE_FILENAME = "linkar_usage.yaml"
REDACTED = "[REDACTED]"
FIELDS = {"recommended_action", "requires_project", "review_files", "effects", "sensitive_params", "examples", "sensitive_output"}


def _usage_entries(pack_root: Path | None) -> dict[str, Any]:
    if pack_root is None:
        return {}
    path = pack_root / USAGE_FILENAME
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise TemplateValidationError(f"Cannot read {USAGE_FILENAME}") from exc
    if not isinstance(data, dict) or set(data) != {"templates"} or not isinstance(data["templates"], dict):
        raise TemplateValidationError(f"{USAGE_FILENAME} must contain a templates mapping")
    return data["templates"]


def _validate_entry(template: TemplateSpec, entry: Any) -> dict[str, Any]:
    prefix = f"{USAGE_FILENAME}.templates.{template.id}"

    def invalid(field: str, message: str) -> None:
        raise TemplateValidationError(f"{prefix}.{field}: {message}")

    if not isinstance(entry, dict):
        raise TemplateValidationError(f"{prefix} must be a mapping")
    for key in entry:
        if key not in FIELDS:
            invalid(str(key), "Unknown usage field")
    if "recommended_action" in entry and entry["recommended_action"] not in ("render", "run"):
        invalid("recommended_action", "Expected render or run")
    for field in ("requires_project", "sensitive_output"):
        if field in entry and type(entry[field]) is not bool:
            invalid(field, "Expected a boolean")
    for field in ("effects", "review_files", "sensitive_params"):
        items = entry.get(field, [])
        if not isinstance(items, list) or not all(isinstance(item, str) and item.strip() for item in items):
            invalid(field, "Expected a list of non-empty strings")
    for path in entry.get("review_files", []):
        if (Path(path).is_absolute() or PureWindowsPath(path).drive or "\\" in path
                or ".." in Path(path).parts or Path(path) == Path(".") or "\0" in path):
            invalid("review_files", "Expected a safe path relative to the rendered run directory")
    for name in entry.get("sensitive_params", []):
        if name not in template.params:
            invalid("sensitive_params", f"Unknown parameter: {name}")
        spec = template.params[name] or {}
        if spec.get("default") not in (None, ""):
            invalid("sensitive_params", f"Sensitive parameter '{name}' must not declare a default")
    examples = entry.get("examples", [])
    if not isinstance(examples, list):
        invalid("examples", "Expected a list")
    for example in examples:
        if not isinstance(example, dict) or set(example) != {"params"} or not isinstance(example["params"], dict):
            invalid("examples", "Each example must contain a params mapping")
        for name, value in example["params"].items():
            if name not in template.params:
                invalid("examples", f"Unknown parameter: {name}")
            if name in entry.get("sensitive_params", []):
                invalid("examples", f"Sensitive parameter '{name}' must be omitted")
            param_type = (template.params[name] or {}).get("type", "str")
            try:
                if isinstance(value, list):
                    if param_type != "list[path]" or any(not isinstance(item, str) for item in value):
                        raise ValueError()
                elif not isinstance(value, (str, int, float, bool)):
                    raise ValueError()
                if param_type != "list[path]" and isinstance(value, float) and not math.isfinite(value):
                    raise ValueError()
                parsed = parse_param_value(value, param_type)
                if isinstance(parsed, float) and not math.isfinite(parsed):
                    raise ValueError()
            except (ValueError, TypeError, LinkarError, OSError):
                invalid("examples", f"Invalid value for parameter '{name}'")
    return entry


def load_template_usage(template: TemplateSpec) -> dict[str, Any] | None:
    entries = _usage_entries(template.pack_root)
    if template.id not in entries:
        return None
    return _validate_entry(template, entries[template.id])


def validate_pack_usage(pack_root: Path, templates: dict[str, TemplateSpec]) -> list[dict[str, str]]:
    errors = []

    def issue(path: str, message: str) -> None:
        errors.append({"code": "invalid_usage", "path": path, "message": message})

    try:
        entries = _usage_entries(pack_root)
    except TemplateValidationError as exc:
        issue(USAGE_FILENAME, str(exc))
        return errors
    for template_id, entry in entries.items():
        path = f"{USAGE_FILENAME}.templates.{template_id}"
        if template_id not in templates:
            issue(path, "Unknown template")
            continue
        try:
            _validate_entry(templates[template_id], entry)
        except TemplateValidationError as exc:
            issue(path, str(exc))
    return errors


def sensitive_names(template: TemplateSpec) -> set[str]:
    return set((load_template_usage(template) or {}).get("sensitive_params", []))


def redact_params(template: TemplateSpec, params: dict[str, Any]) -> dict[str, Any]:
    names = sensitive_names(template)
    return {key: REDACTED if key in names and value not in (None, "", []) else value
            for key, value in params.items()}


def secret_values(template: TemplateSpec, params: dict[str, Any]) -> list[str]:
    return sensitive_values(sensitive_names(template), params)


def sensitive_values(names: set[str], params: dict[str, Any]) -> list[str]:
    values = set()
    for name in names:
        value = params.get(name)
        if value is not None:
            if isinstance(value, list):
                values.update(str(item) for item in value if item)
            values.add(format_env_value(value))
    values -= {"", REDACTED}
    values.update(shlex.quote(value) for value in tuple(values))
    return sorted(values, key=lambda value: (-len(value), value))


def redact(value: Any, secrets: list[str]) -> Any:
    """Replace literal sensitive values in a JSON-compatible diagnostic."""
    if not secrets:
        return value
    if isinstance(value, str):
        return re.sub("|".join(re.escape(secret) for secret in secrets), lambda _: REDACTED, value)
    if isinstance(value, dict):
        return {key: redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    return value


def sensitive_output(template: TemplateSpec) -> bool:
    return (load_template_usage(template) or {}).get("sensitive_output", False)
