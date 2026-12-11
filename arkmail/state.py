"""The persistent document: users, dashboard settings and generated secrets in one JSON blob.

Everything the app must remember lives here and is written through a ``Storage`` backend (local file or a
GitHub repository, optionally encrypted). Mutations are all-or-nothing: if the write fails, memory is rolled back.
"""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from arkmail.storage import Storage, StorageError
from arkmail.storage.vault import LOCKED_HINT

VERSION = 2


class StateStore:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {}
        self.last_saved: str = ""
        self.last_error: str = ""
        self.load()

    # -- persistence -------------------------------------------------------
    def load(self) -> None:
        with self.lock:
            blob = self.storage.read()
            try:
                self.data = self._migrate(json.loads(blob) if blob else {})
            except (ValueError, UnicodeDecodeError) as exc:
                raise StorageError(LOCKED_HINT) from exc

    @staticmethod
    def _migrate(raw: dict[str, Any]) -> dict[str, Any]:
        data = {"version": VERSION, "meta": {}, "settings": {}, "users": {}, "mcp": {}}
        data["meta"].update(raw.get("meta") or {})
        data["settings"].update(raw.get("settings") or {})
        users = dict(raw.get("users") or {})
        if raw.get("version", 1) < 2:  # pre-2 files used role "admin" for the single root account
            for rec in users.values():
                if rec.get("role") == "admin":
                    rec["root"] = True
        data["users"] = users
        data["mcp"] = dict(raw.get("mcp") or {})
        return data

    def save(self) -> None:
        with self.lock:
            try:
                self.storage.write(json.dumps(self.data, indent=2, sort_keys=True).encode())
            except Exception as exc:
                self.last_error = str(exc)[:200]
                raise
            self.last_error = ""
            self.last_saved = datetime.now(UTC).isoformat(timespec="seconds")

    @contextmanager
    def mutate(self) -> Iterator[dict[str, Any]]:
        """Edit ``data`` inside the block; it is persisted on success and rolled back on any error."""
        with self.lock:
            snapshot = copy.deepcopy(self.data)
            try:
                yield self.data
                self.save()
            except BaseException:
                self.data = snapshot
                raise

    # -- helpers -----------------------------------------------------------
    @property
    def meta(self) -> dict[str, Any]:
        return self.data["meta"]

    def rebind(self, storage: Storage) -> None:
        """Point at another backend and write the current document there."""
        with self.lock:
            old = self.storage
            self.storage = storage
            try:
                self.save()
            except BaseException:
                self.storage = old
                raise

    def adopt(self, storage: Storage) -> None:
        """Point at another backend and replace the in-memory document with what it already holds."""
        with self.lock:
            old_storage, old_data = self.storage, self.data
            self.storage = storage
            try:
                self.load()
            except BaseException:
                self.storage, self.data = old_storage, old_data
                raise
