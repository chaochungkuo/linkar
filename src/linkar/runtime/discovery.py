"""Opt-in discovery through a local provider selected by the service operator."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from linkar.errors import ExecutionError, ParameterResolutionError


def discover(source: str | None = None, query: str = "", limit: int = 20) -> dict[str, Any]:
    """List sources or recent matches. Clients cannot supply executable or root paths."""
    if source is not None and (not isinstance(source, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", source)):
        raise ParameterResolutionError("Invalid discovery source name")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ParameterResolutionError("limit must be an integer from 1 to 100")
    if not isinstance(query, str) or len(query) > 256:
        raise ParameterResolutionError("query must be at most 256 characters")
    provider = os.environ.get("LINKAR_DISCOVERY_PROVIDER")
    result = {"kind": "discovery", "enabled": bool(provider), "source": source, "count": 0, "items": []}
    if not provider:
        if source is None:
            return result
        raise ParameterResolutionError("Discovery disabled. Configure LINKAR_DISCOVERY_PROVIDER on the host.")
    if not Path(provider).is_absolute() or not Path(provider).is_file():
        raise ExecutionError("LINKAR_DISCOVERY_PROVIDER must name an absolute path to a Python file")
    request = {"source": source, "query": query, "limit": limit}
    try:
        job = subprocess.run(
            [sys.executable, "-I", provider], input=json.dumps(request).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True,
        )
        items = json.loads(job.stdout)
    except subprocess.TimeoutExpired as exc:
        raise ExecutionError("Discovery timed out") from exc
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise ExecutionError("Discovery failed. Check the configured provider and source name.") from exc
    fields = ("name", "description") if source is None else ("name", "path", "mtime")
    if not isinstance(items, list) or any(
        not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in fields)
        for item in items
    ):
        raise ExecutionError("Invalid discovery provider response")
    public = [{key: item[key] for key in fields} for item in items[:limit]]
    return {**result, "items": public, "count": len(public)}
