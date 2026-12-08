"""Per-user coordination for new executions and explicit maintenance."""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
import os
from pathlib import Path
import stat

from linkar.errors import LinkarError


@contextmanager
def maintenance_lock(*, exclusive: bool = False):
    # This covers participating Linkar processes sharing LINKAR_HOME, not old
    # installations or run.sh launched independently by a shell/supervisor.
    try:
        import fcntl
    except ImportError:
        if exclusive:
            raise LinkarError("Automatic updates require POSIX file locking") from None
        yield
        return
    root = Path(os.environ.get("LINKAR_HOME", str(Path.home() / ".linkar"))).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    path = root / "maintenance.lock"
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise LinkarError("Maintenance lock must be a regular file owned by the current user")
        operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(descriptor, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LinkarError("An execution or update is active; retry after maintenance/jobs finish") from None
        yield
    finally:
        os.close(descriptor)


def execution_guard(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        with maintenance_lock():
            return function(*args, **kwargs)
    return guarded
