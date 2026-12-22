"""Bounded subprocess diagnostics shared by manual and machine execution."""
from __future__ import annotations

import os
import re
from collections import deque
from pathlib import Path

LOG_LIMIT = 1024 * 1024


class OutputTail:
    def __init__(self):
        self.chunks = deque()
        self.size = 0

    def append(self, text: str) -> None:
        self.chunks.append(text[-LOG_LIMIT:])
        self.size += len(self.chunks[-1])
        while self.size > LOG_LIMIT:
            excess = self.size - LOG_LIMIT
            first = self.chunks.popleft()
            if len(first) > excess:
                self.chunks.appendleft(first[excess:])
                self.size -= excess
            else:
                self.size -= len(first)

    def text(self) -> str:
        return "".join(self.chunks)


class BoundedLog:
    """Keep the most recent two chunks of a stream, with bounded disk and memory."""
    def __init__(self, path: Path, secrets: list[str] | None = None, *, discard: bool = False):
        self.path = path
        self.discard = discard
        self.written = path.stat().st_size if path.exists() else 0
        self.total = 0
        self.error = None
        self.secrets = [value.encode("utf-8") for value in secrets or [] if value]
        self.pattern = re.compile(b"|".join(re.escape(value) for value in self.secrets)) if self.secrets else None
        self.pending = b""

    def append(self, data: bytes) -> None:
        self.total += len(data)
        if self.discard:
            return
        if self.pattern is None:
            self._write(data)
            return
        data = self.pending + data
        # Keep a suffix long enough to match a secret across read boundaries.
        limit = max(0, len(data) - max(map(len, self.secrets)) + 1)
        position = 0
        chunks = []
        for match in self.pattern.finditer(data):
            if match.start() >= limit:
                break
            chunks.append(data[position:match.start()])
            chunks.append(b"[REDACTED]")
            position = match.end()
        if position < limit:
            chunks.append(data[position:limit])
            position = limit
        self.pending = data[position:]
        if chunks:
            self._write(b"".join(chunks))

    def finish(self) -> None:
        if self.pending:
            self._write(self.pattern.sub(b"[REDACTED]", self.pending))
            self.pending = b""

    def _write(self, data: bytes) -> None:
        if self.written + len(data) > LOG_LIMIT:
            previous = self.path.with_suffix(self.path.suffix + ".1")
            if self.path.exists():
                os.replace(self.path, previous)
            self.written = 0
        with self.path.open("ab") as handle:
            handle.write(data)
        self.written += len(data)

    def pump(self, stream) -> None:
        try:
            with stream:
                while True:
                    data = stream.read1(16384)
                    if not data:
                        self.finish()
                        return
                    self.append(data)
        except OSError as exc:
            self.error = exc
