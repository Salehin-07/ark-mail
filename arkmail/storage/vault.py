"""Optional encryption-at-rest, keyed by a passphrase that exists only in the environment.

* ``STORAGE_PASSPHRASE`` is never written anywhere. Forget it and the data is gone for good.
* Without a passphrase nothing is ever encrypted.
* With one, encryption is on by default and an admin can switch it off and on in the dashboard. Reading
  detects the format of what is stored, so switching never loses data: the next write simply uses the new mode.

Blob layout: ``ARKENC1`` + 16-byte salt + Fernet token (AES-128-CBC + HMAC-SHA256) under a scrypt-derived key.
"""

from __future__ import annotations

import base64
import hashlib
import os
import threading
from collections.abc import Callable

from cryptography.fernet import Fernet, InvalidToken

from arkmail.storage.base import Storage, StorageError

MAGIC = b"ARKENC1"
SALT_LEN = 16
LOCKED_HINT = (
    "The stored data is encrypted, but STORAGE_PASSPHRASE is missing or wrong. Set the passphrase you used before. "
    "If it is lost the data cannot be recovered: delete the data file from the repository to start fresh."
)


def _derive(passphrase: str, salt: bytes) -> Fernet:
    key = hashlib.scrypt(passphrase.encode(), salt=salt, n=2**15, r=8, p=1, dklen=32, maxmem=96 * 1024 * 1024)
    return Fernet(base64.urlsafe_b64encode(key))


class PassphraseStorage:
    """Wraps another Storage. Reads either format; writes encrypted only while ``enabled()`` is true."""

    def __init__(self, inner: Storage, passphrase: str, enabled: Callable[[], bool] = lambda: True) -> None:
        self.inner = inner
        self._passphrase = passphrase
        self._enabled = enabled
        self._keys: dict[bytes, Fernet] = {}
        self._salt: bytes | None = None
        self._lock = threading.Lock()
        self.last_encrypted = False

    @property
    def description(self) -> str:
        return self.inner.description + (" (encrypted)" if self.last_encrypted else "")

    def _fernet(self, salt: bytes) -> Fernet:
        with self._lock:
            if salt not in self._keys:
                self._keys[salt] = _derive(self._passphrase, salt)  # ~100 ms, once per salt
            return self._keys[salt]

    def read(self) -> bytes | None:
        blob = self.inner.read()
        if blob is None:
            return None
        if not blob.startswith(MAGIC):
            self.last_encrypted = False
            return blob
        salt, token = blob[len(MAGIC) : len(MAGIC) + SALT_LEN], blob[len(MAGIC) + SALT_LEN :]
        try:
            data = self._fernet(salt).decrypt(token)
        except InvalidToken as exc:
            raise StorageError(LOCKED_HINT) from exc
        self._salt, self.last_encrypted = salt, True
        return data

    def write(self, data: bytes) -> None:
        if not self._enabled():
            self.inner.write(data)
            self.last_encrypted = False
            return
        salt = self._salt or os.urandom(SALT_LEN)
        self.inner.write(MAGIC + salt + self._fernet(salt).encrypt(data))
        self._salt, self.last_encrypted = salt, True
