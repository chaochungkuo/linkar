"""Bounded subprocess diagnostics shared by manual and machine execution."""
from __future__ import annotations

import os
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
    def __init__(self, path: Path):
        self.path = path
        self.written = path.stat().st_size if path.exists() else 0
        self.total = 0
        self.error = None

    def append(self, data: bytes) -> None:
        if self.written + len(data) > LOG_LIMIT:
            previous = self.path.with_suffix(self.path.suffix + ".1")
            if self.path.exists():
                os.replace(self.path, previous)
            self.written = 0
        with self.path.open("ab") as handle:
            handle.write(data)
        self.written += len(data)
        self.total += len(data)

    def pump(self, stream) -> None:
        try:
            with stream:
                while True:
                    data = stream.read1(16384)
                    if not data:
                        return
                    self.append(data)
        except OSError as exc:
            self.error = exc
