"""Process-level bootstrap: the environment, and the small local file that must be readable
*before* the persistent store is (it says where the store lives)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from dotenv import load_dotenv

log = logging.getLogger(__name__)


class ConfigError(RuntimeError):
    """Raised when configuration is invalid in a way the app cannot recover from."""


def load_env(env: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """Return the environment to read. A dict can be injected (tests); otherwise .env + os.environ."""
    if env is not None:
        return env
    load_dotenv()
    return os.environ


class BootstrapFile:
    """``<data_dir>/bootstrap.json``: dashboard-edited storage settings kept on local disk.

    The persistent store can't hold its own address, so the storage connection (repository, token,
    encryption key) lives here. On an ephemeral host the same values must also be set as environment
    variables to survive a redeploy; the dashboard says so.
    """

    def __init__(self, directory: str, disabled: bool = False) -> None:
        self.path = Path(directory).resolve() / "bootstrap.json"
        self.disabled = disabled
        self.values: dict[str, str] = {}
        if disabled:
            return
        try:
            self.values = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.warning("Ignoring unreadable %s: %s", self.path, exc.__class__.__name__)

    def save(self) -> None:
        if self.disabled:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".bootstrap-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.values, fh, indent=2, sort_keys=True)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
