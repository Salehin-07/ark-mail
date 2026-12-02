"""Turn storage settings into a working backend."""

from __future__ import annotations

import logging
from collections.abc import Callable

from arkmail.config import ConfigError
from arkmail.storage.base import Storage
from arkmail.storage.github import GitHubStorage
from arkmail.storage.local import LocalFileStorage
from arkmail.storage.vault import EncryptedStorage, generate_key

log = logging.getLogger(__name__)


def build_storage(
    *,
    backend: str,
    data_dir: str,
    repo: str = "",
    token: str = "",
    branch: str = "main",
    path: str = "ark-mail.json",
    key: str = "",
    on_generated_key: Callable[[str], None] | None = None,
) -> Storage:
    storage: Storage
    if backend == "github":
        if not repo or not token:
            raise ConfigError("GitHub storage needs both a repository (owner/name) and a token.")
        gh = GitHubStorage(repo, token, branch, path)
        if not key:
            # A public repository must never hold readable account data: make a key if there isn't one.
            if not gh.inspect()["private"]:
                key = generate_key()
                log.warning("Repository %s is public: generated an encryption key (see Dashboard → Storage).", repo)
                if on_generated_key:
                    on_generated_key(key)
        storage = gh
    else:
        storage = LocalFileStorage(data_dir)
    return EncryptedStorage(storage, key) if key else storage
