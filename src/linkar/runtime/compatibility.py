"""Optional declarative pack compatibility; no template code is executed."""
from __future__ import annotations

from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version

MACHINE_PROTOCOL = "linkar-machine/1"


def compatibility_errors(data: dict[str, Any], version: str) -> list[str]:
    if "compatibility" not in data:
        return []
    value = data["compatibility"]
    if not isinstance(value, dict) or not value or set(value) - {"linkar", "machine_protocol"}:
        return ["compatibility must contain only linkar and/or machine_protocol"]
    errors = []
    if "linkar" in value:
        requirement = value["linkar"]
        try:
            if not isinstance(requirement, str) or not requirement.strip():
                raise InvalidSpecifier("empty requirement")
            if Version(version) not in SpecifierSet(requirement):
                errors.append(f"Pack requires Linkar {requirement}; selected version is {version}")
        except InvalidSpecifier:
            errors.append("compatibility.linkar must be a PEP 440 version specifier")
    if "machine_protocol" in value and value["machine_protocol"] != MACHINE_PROTOCOL:
        errors.append(f"Unsupported pack machine protocol; updater supports {MACHINE_PROTOCOL}")
    return errors
