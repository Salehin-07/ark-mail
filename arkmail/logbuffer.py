"""Keeps the most recent log lines in memory so the dashboard can show them (free hosts have no log search)."""

from __future__ import annotations

import logging
from collections import deque


class RingHandler(logging.Handler):
    def __init__(self, capacity: int = 400) -> None:
        super().__init__(logging.INFO)
        self.lines: deque[str] = deque(maxlen=capacity)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:  # pragma: no cover - logging must never raise
            self.handleError(record)


_handler = RingHandler()


def install() -> RingHandler:
    root = logging.getLogger()
    if _handler not in root.handlers:
        root.addHandler(_handler)
        if root.level in (logging.NOTSET, logging.WARNING):
            root.setLevel(logging.INFO)
    return _handler
