"""Append-only EventStream with pub/sub subscribers and JSONL trajectory logging."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from threading import RLock
from types import TracebackType
from typing import Any, Self, TextIO

from harness.events.schema import Event

EventSubscriber = Callable[[Event], None]


class EventStream:
    """Single source of truth for all events emitted during an agent run."""

    def __init__(self) -> None:
        self._events: list[Event] = []
        self._subscribers: list[EventSubscriber] = []

    def subscribe(self, callback: EventSubscriber) -> None:
        self._subscribers.append(callback)

    def publish(self, event: Event) -> None:
        self._events.append(event)
        for callback in self._subscribers:
            callback(event)

    @property
    def events(self) -> tuple[Event, ...]:
        return tuple(self._events)

    def __len__(self) -> int:
        return len(self._events)


class JsonlTrajectoryLogger:
    """Sidecar subscriber that persists every Event as one JSON line."""

    def __init__(self, output_path: Path) -> None:
        self._file: TextIO | None = None
        self._identity: tuple[int, int] | None = None
        self._lock = RLock()
        self.output_path = Path(output_path)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, event: Event) -> None:
        line = json.dumps(event.to_dict(), ensure_ascii=False) + "\n"
        with self._lock:
            if self._file is not None:
                try:
                    current = self.output_path.stat()
                    identity = current.st_dev, current.st_ino
                except FileNotFoundError:
                    identity = None
                if identity != self._identity:
                    self.close()

            if self._file is None:
                file = self.output_path.open("a", encoding="utf-8", buffering=1)
                try:
                    opened = os.fstat(file.fileno())
                    if not stat.S_ISREG(opened.st_mode):
                        with file:
                            file.write(line)
                        return
                except BaseException:
                    file.close()
                    raise
                self._file = file
                self._identity = opened.st_dev, opened.st_ino
            self._file.write(line)

    def close(self) -> None:
        """Release the append handle. The next event opens the current path."""
        with self._lock:
            file, self._file = self._file, None
            self._identity = None
            if file is not None:
                file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def __del__(self) -> None:
        if self._file is not None:
            self.close()

    @staticmethod
    def load(path: Path) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        with Path(path).open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
        return records
