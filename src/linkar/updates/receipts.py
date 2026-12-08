"""A durable interruption fence for operations whose external state is uncertain."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat


def unresolved_receipts(home: Path, *, exclude: Path | None = None) -> list[str]:
    directory = home / "update-receipts"
    if not directory.exists() and not directory.is_symlink():
        return []
    if directory.is_symlink() or not directory.is_dir():
        return [str(directory)]
    unresolved = []
    for path in sorted(directory.glob("*.json")):
        if exclude is not None and path == exclude:
            continue
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
                info = os.fstat(handle.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024
                        or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())):
                    raise ValueError("Unverified receipt file")
                contents = handle.read(1024 * 1024 + 1)
                if len(contents) > 1024 * 1024:
                    raise ValueError("Oversized receipt")
                receipt = json.loads(contents)
            # Missing schema_version supports receipts written by the initial
            # 0.10 proposal; unknown versions and corrupt documents fail closed.
            if (not isinstance(receipt, dict) or receipt.get("kind") != "update"
                    or type(receipt.get("schema_version", 1)) is not int
                    or receipt.get("schema_version", 1) != 1
                    or type(receipt.get("ok")) is not bool
                    or receipt.get("outcome") != "completed" or not receipt["ok"]):
                unresolved.append(str(path))
            elif (not isinstance(receipt.get("linkar"), dict)
                  or receipt["linkar"].get("status") not in {"updated", "unchanged"}
                  or not isinstance(receipt.get("packs"), list)
                  or any(not isinstance(item, dict) or item.get("status") not in {"updated", "unchanged", "skipped", "pinned"}
                         for item in receipt["packs"])):
                unresolved.append(str(path))
        except (OSError, ValueError, UnicodeError):
            unresolved.append(str(path))
    return unresolved
