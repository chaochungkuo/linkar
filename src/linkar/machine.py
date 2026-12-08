"""Versioned local automation interface: python -m linkar.machine."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from linkar import __version__
from linkar.errors import LinkarError
from linkar.machine_support.execution import execute, prepare, state
from linkar.machine_support.request import MachineError, read_request


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("capabilities", "prepare", "execute", "status"))
    parser.add_argument("--request", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "capabilities":
            data = {"schema_version": 1, "protocol": "linkar-machine/1", "version": __version__,
                    "commands": ["prepare", "execute", "status"], "platform": "posix"}
        else:
            if args.request is None:
                raise MachineError("invalid_request", "--request is required")
            request = read_request(args.request)
            data = {"prepare": prepare, "execute": execute, "status": state}[args.command](request)
        print(json.dumps({"ok": True, "data": data}, sort_keys=True, allow_nan=False))
        return 0
    except (LinkarError, OSError, ValueError, TypeError) as exc:
        code = getattr(exc, "code", "invalid_request")
        message = str(exc) if isinstance(exc, LinkarError) else "Machine document or local operation is invalid"
        print(json.dumps({"ok": False, "error": {"code": code, "message": message}}, sort_keys=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
