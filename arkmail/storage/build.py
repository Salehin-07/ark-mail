"""Turn storage settings into a working backend."""

from __future__ import annotations

from collections.abc import Callable

from arkmail.config import ConfigError
from arkmail.storage.base import Storage
from arkmail.storage.github import GitHubStorage
from arkmail.storage.local import LocalFileStorage
from arkmail.storage.vault import PassphraseStorage


def build_storage(
    *,
    backend: str,
    data_dir: str,
    repo: str = "",
    token: str = "",
    branch: str = "main",
    path: str = "ark-mail.json",
    passphrase: str = "",
    encrypt: Callable[[], bool] = lambda: True,
) -> Storage:
    """Without a passphrase there is no encryption layer at all."""
    storage: Storage
    if backend == "github":
        if not repo or not token:
            raise ConfigError("GitHub storage needs both a repository (owner/name) and a token.")
        gh = GitHubStorage(repo, token, branch, path)
        gh.inspect()  # fail early with a readable reason; also records whether the repo is private
        storage = gh
    else:
        storage = LocalFileStorage(data_dir)
    return PassphraseStorage(storage, passphrase, encrypt) if passphrase else storage
