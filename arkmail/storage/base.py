from __future__ import annotations

from typing import Protocol


class StorageError(RuntimeError):
    """A storage backend could not read or write the persistent document."""


class Storage(Protocol):
    description: str

    def read(self) -> bytes | None:
        """Return the stored blob, or None if nothing has been stored yet."""

    def write(self, data: bytes) -> None:
        """Persist the blob atomically."""


def location_of(storage: Storage) -> str:
    """Where the data lives, ignoring any encryption wrapper."""
    return getattr(getattr(storage, "inner", storage), "description", "")
