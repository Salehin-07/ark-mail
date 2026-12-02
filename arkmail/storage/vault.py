"""Optional encryption-at-rest for the stored document (Fernet: AES-128-CBC + HMAC-SHA256)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from arkmail.storage.base import Storage, StorageError


def generate_key() -> str:
    return Fernet.generate_key().decode()


def validate_key(key: str) -> None:
    try:
        Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise StorageError(
            "The encryption key is not valid. Use the Generate button, or: "
            'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        ) from exc


class EncryptedStorage:
    """Wraps another Storage; transparently encrypts on write and decrypts on read."""

    def __init__(self, inner: Storage, key: str) -> None:
        validate_key(key)
        self._fernet = Fernet(key.encode())
        self._inner = inner
        self.description = inner.description + " (encrypted)"

    def read(self) -> bytes | None:
        blob = self._inner.read()
        if blob is None:
            return None
        if blob.lstrip().startswith(b"{"):
            return blob  # legacy plaintext; re-encrypted on the next write
        try:
            return self._fernet.decrypt(blob)
        except InvalidToken as exc:
            raise StorageError("Cannot decrypt the stored data: the encryption key is wrong or missing.") from exc

    def write(self, data: bytes) -> None:
        self._inner.write(self._fernet.encrypt(data))
