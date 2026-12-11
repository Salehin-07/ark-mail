"""Every option the app has, declared once.

A value resolves in this order: **dashboard** (saved) > **environment** > **default**. The dashboard, the docs
(``docs/CONFIGURATION.md``) and the tests are all generated from ``FIELDS`` so they cannot drift apart.

Storage-connection fields are *bootstrap* fields: they are needed before the persistent store can be read, so the
dashboard saves them to ``<data_dir>/bootstrap.json`` instead of into the store.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from arkmail.config import BootstrapFile

if TYPE_CHECKING:
    from arkmail.state import StateStore

log = logging.getLogger(__name__)


class SettingsError(ValueError):
    """Carries ``{field key: message}`` for every value that was rejected."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(errors.values()))
        self.errors = errors


GROUPS: dict[str, str] = {
    "general": "General",
    "mail": "Mail",
    "security": "Accounts & security",
    "keepalive": "Keep-alive",
    "storage": "Storage",
}


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    group: str
    kind: str = "text"  # text | textarea | int | bool | choice | secret | color | url | domain
    default: Any = ""
    env: str = ""
    help: str = ""
    choices: tuple[str, ...] = ()
    min: int | None = None
    max: int | None = None
    bootstrap: bool = False
    readonly: bool = False
    placeholder: str = ""

    @property
    def env_name(self) -> str:
        return self.env or self.key.upper()


def _derived_domain(s: Settings) -> str:
    """Best guess for the mail domain: the host the app is served from, else ``localhost``."""
    for raw in (s.env.get("PUBLIC_URL", ""), s.env.get("RENDER_EXTERNAL_URL", ""), s.env.get("RENDER_EXTERNAL_HOSTNAME", "")):
        host = urlparse(raw if "//" in raw else f"//{raw}").hostname if raw else None
        if host:
            return host.removeprefix("www.").lower()
    return "localhost"


def _default_public_url(s: Settings) -> str:
    return s.env.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")


def _default_backend(s: Settings) -> str:
    return "github" if s.get("github_repo") and s.get("github_token") else "file"


FIELDS: tuple[Field, ...] = (
    # -- general ---------------------------------------------------------------------------------------
    Field(
        "app_name",
        "App name",
        "general",
        default="Ark Mail",
        help="Shown in the title bar, the sign-in page and as the installed app's name.",
    ),
    Field(
        "public_url",
        "Public URL",
        "general",
        "url",
        default=_default_public_url,
        placeholder="https://mail.example.com",
        help="Where the app is reachable. Used by keep-alive and the installed app. Filled in automatically on Render.",
    ),
    Field(
        "theme_color",
        "Accent colour",
        "general",
        "color",
        default="#1a73e8",
        help="Buttons, links and the browser/app toolbar colour.",
    ),
    Field("page_size", "Messages per page", "general", "int", 25, min=5, max=100),
    # -- mail ------------------------------------------------------------------------------------------
    Field(
        "mail_domain",
        "Mail domain",
        "mail",
        "domain",
        default=_derived_domain,
        placeholder="example.com",
        help="Every address is name@this-domain. It must be verified in Resend. Changing it renames all accounts to the new domain.",
    ),
    Field(
        "resend_api_key",
        "Resend API key",
        "mail",
        "secret",
        placeholder="re_…",
        help="Create one at resend.com/api-keys. Full access is needed to list received mail.",
    ),
    Field(
        "signature",
        "Default signature",
        "mail",
        "textarea",
        help="Default signature, used for people who have not set their own under Account.",
    ),
    Field(
        "signature_html",
        "Default signature is HTML",
        "mail",
        "bool",
        False,
        help="Turn on if the default signature above is HTML (links, bold, images, tables). Scripts and forms are always removed.",
    ),
    Field(
        "avatars_gravatar",
        "Show Gravatar pictures",
        "mail",
        "bool",
        True,
        help="Shows the public Gravatar picture of a sender or recipient, if they have one. Lookups go through this server and send only a one-way hash of the address. Accounts on your own domain use the picture they uploaded under Account first.",
    ),
    Field(
        "avatars_logos",
        "Show company logos",
        "mail",
        "bool",
        True,
        help="For senders without a picture, shows their company's logo from the address's domain (noreply@github.com shows GitHub). Personal providers such as gmail.com are skipped. Only the domain is sent to the logo service, through this server.",
    ),
    Field(
        "mail_cache_seconds",
        "Mailbox cache (seconds)",
        "mail",
        "int",
        20,
        min=0,
        max=600,
        help="How long a mailbox listing is reused before asking Resend again.",
    ),
    Field(
        "mail_max_scan",
        "Messages scanned per folder",
        "mail",
        "int",
        300,
        min=25,
        max=2000,
        help="Resend has no per-address query, so the newest N account-wide messages are scanned.",
    ),
    Field(
        "max_attachment_mb",
        "Attachment limit (MB per message)",
        "mail",
        "int",
        10,
        min=1,
        max=30,
        help="Resend allows 40 MB per email including encoding overhead.",
    ),
    # -- accounts & security ---------------------------------------------------------------------------
    Field("min_password_length", "Minimum password length", "security", "int", 8, min=8, max=64, help="Never less than 8."),
    Field("session_days", "Stay signed in (days)", "security", "int", 7, min=1, max=90),
    Field(
        "login_attempts_per_minute",
        "Sign-in attempts per minute",
        "security",
        "int",
        10,
        min=1,
        max=120,
        help="Per IP address. The hourly limit is six times this.",
    ),
    Field("send_per_minute", "Messages per minute (per user)", "security", "int", 20, min=1, max=120),
    Field("send_per_day", "Messages per day (per user)", "security", "int", 200, min=1, max=5000),
    Field(
        "mcp_enabled",
        "Allow MCP connections",
        "security",
        "bool",
        True,
        help="Lets AI apps (Claude, ChatGPT, Codex, Gemini, opencode ...) read and send mail at /mcp. Only admins can create connections, under Dashboard → Connections. Turn off to refuse every MCP and OAuth request.",
    ),
    # -- keep-alive ------------------------------------------------------------------------------------
    Field(
        "keepalive_enabled",
        "Keep the service awake",
        "keepalive",
        "bool",
        True,
        help="Pings the app's own public URL so free hosts do not spin it down after 15 idle minutes.",
    ),
    Field(
        "keepalive_url",
        "Keep-alive URL",
        "keepalive",
        "url",
        default=lambda s: s.get("public_url"),
        help="Leave as the public URL unless you ping a different address.",
    ),
    Field(
        "keepalive_interval", "Ping every (seconds)", "keepalive", "int", 600, env="KEEPALIVE_INTERVAL_SECONDS", min=60, max=3600
    ),
    # -- storage (bootstrap) -----------------------------------------------------------------------------
    Field(
        "storage_backend",
        "Where accounts and settings are kept",
        "storage",
        "choice",
        default=_default_backend,
        choices=("file", "github"),
        bootstrap=True,
        help="'file' is lost on every redeploy on free hosts. 'github' keeps it in a repository. Defaults to GitHub as soon as a repo and token are set.",
    ),
    Field(
        "github_repo",
        "GitHub repository",
        "storage",
        default="",
        env="GITHUB_STORAGE_REPO",
        bootstrap=True,
        placeholder="owner/ark-mail-data",
        help="A separate repository for data. Private is best.",
    ),
    Field(
        "github_token",
        "GitHub token",
        "storage",
        "secret",
        env="GITHUB_STORAGE_TOKEN",
        bootstrap=True,
        placeholder="github_pat_…",
        help="Fine-grained token limited to that repo with Contents: read & write.",
    ),
    Field("github_branch", "Branch", "storage", default="main", env="GITHUB_STORAGE_BRANCH", bootstrap=True),
    Field("github_path", "File path in the repo", "storage", default="ark-mail.json", env="GITHUB_STORAGE_PATH", bootstrap=True),
    Field(
        "storage_encrypt",
        "Encrypt stored data",
        "storage",
        "bool",
        True,
        help="Only has an effect while STORAGE_PASSPHRASE is set in the environment. Turn it off or on at any time; nothing is lost either way. Keep it on for a public repository.",
    ),
    Field(
        "data_dir",
        "Local data folder",
        "storage",
        default="data",
        bootstrap=True,
        readonly=True,
        help="Set with the DATA_DIR environment variable. Mount a volume here to keep local files.",
    ),
)
BY_KEY: dict[str, Field] = {f.key: f for f in FIELDS}

# Variables read once at start-up that are not dashboard settings. (Documented; tested for drift.)
BOOT_VARS: tuple[tuple[str, str], ...] = (
    ("SECRET_KEY", "Signs session cookies. Generated and stored automatically when missing or shorter than 16 characters."),
    (
        "ADMIN_EMAIL",
        "Address of the first admin account (default admin@<mail domain>). Only used when the first account is created.",
    ),
    ("ADMIN_PASSWORD", "Password of the first admin account (default ark). Only used when the first account is created."),
    ("RESET_ADMIN_PASSWORD", "If set, the root account's password is reset to this value at start-up. Remove it afterwards."),
    (
        "STORAGE_PASSPHRASE",
        "Encrypts the stored data (scrypt-derived AES key). Environment only: never saved or shown anywhere, and impossible to recover if forgotten. Without it nothing is encrypted.",
    ),
    ("IGNORE_BOOTSTRAP", "Set to 1 to ignore data/bootstrap.json (recovery if a saved storage connection stopped working)."),
    ("FLASK_DEBUG", "1 enables debug mode (never in production)."),
    ("PORT", "Port to listen on (default 8000; Render sets this)."),
    ("HOST", "Address to bind (default 0.0.0.0)."),
    ("WEB_THREADS", "Worker threads (default 16). Keep a single process: state is held in memory."),
    ("WEB_TIMEOUT", "Request timeout in seconds (default 60)."),
)

_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n", ""}


def normalize_repo(raw: str) -> str:
    raw = raw.strip()
    for prefix in ("https://github.com/", "http://github.com/", "git@github.com:", "github.com/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
    return raw.removesuffix(".git").strip("/")


def cast(f: Field, raw: Any) -> Any:
    """Validate and convert one value. Raises ValueError with a message fit for the form."""
    if f.kind == "bool":
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise ValueError("Choose on or off")
    if f.kind == "int":
        try:
            number = int(str(raw).strip())
        except ValueError:
            raise ValueError("Enter a whole number") from None
        if (f.min is not None and number < f.min) or (f.max is not None and number > f.max):
            raise ValueError(f"Enter a number between {f.min} and {f.max}")
        return number
    text = str(raw).strip() if f.kind != "textarea" else str(raw).replace("\r\n", "\n").strip()
    limit = 6000 if f.kind == "textarea" else 400
    if len(text) > limit:
        raise ValueError(f"Keep it under {limit} characters")
    if f.kind == "choice":
        text = text.lower()
        if text not in f.choices:
            raise ValueError("Choose one of: " + ", ".join(f.choices))
    elif f.kind == "color":
        if not _COLOR.match(text):
            raise ValueError("Use a hex colour like #1a73e8")
    elif f.kind == "url":
        if text:
            parsed = urlparse(text)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("Enter a full address starting with https://")
            text = text.rstrip("/")
    elif f.kind == "domain":
        text = text.lower().lstrip("@")
        if not _DOMAIN.match(text):
            raise ValueError("Enter a domain like example.com")
    if f.key == "github_repo":
        text = normalize_repo(text)
        if text and not _REPO.match(text):
            raise ValueError("Use the form owner/name")
    return text


class Settings:
    """Layered, validated access to every option. Attribute access returns the effective value."""

    def __init__(self, env: Mapping[str, str], bootstrap: BootstrapFile) -> None:
        self.env = env
        self.boot = bootstrap
        self._state: StateStore | None = None

    def bind_state(self, state: StateStore) -> None:
        self._state = state

    # -- reading -----------------------------------------------------------
    def _stored(self, f: Field) -> tuple[bool, Any]:
        if f.bootstrap:
            return (f.key in self.boot.values), self.boot.values.get(f.key)
        if self._state is None:
            return False, None
        saved = self._state.data["settings"]
        return (f.key in saved), saved.get(f.key)

    def resolve(self, key: str) -> tuple[Any, str]:
        """Return ``(value, source)`` where source is 'dashboard', 'env' or 'default'."""
        f = BY_KEY[key]
        if not f.readonly:
            has, value = self._stored(f)
            if has:
                try:
                    return cast(f, value), "dashboard"
                except ValueError:
                    log.warning("Ignoring invalid saved value for %s", key)
        raw = self.env.get(f.env_name)
        if raw is not None and raw.strip() != "":
            try:
                return cast(f, raw), "env"
            except ValueError as exc:
                log.warning("Ignoring invalid %s in the environment: %s", f.env_name, exc)
        default = f.default(self) if callable(f.default) else f.default
        return default, "default"

    def get(self, key: str) -> Any:
        return self.resolve(key)[0]

    def __getattr__(self, name: str) -> Any:
        if name in BY_KEY:
            return self.get(name)
        raise AttributeError(name)

    # -- writing -----------------------------------------------------------
    def update(self, values: Mapping[str, Any], *, reset: set[str] | None = None, clear: set[str] | None = None) -> set[str]:
        """Validate then apply. Returns the keys that actually changed. Raises SettingsError for bad input.

        Only values that differ from what is currently in effect are saved, so untouched fields keep following
        the environment. ``reset`` drops the saved value; ``clear`` blanks a secret.
        """
        errors: dict[str, str] = {}
        pending: dict[str, Any] = {}
        reset = set(reset or ()) | set(clear or ())  # removing a saved secret falls back to the environment
        clear = set()
        for key, raw in values.items():
            f = BY_KEY.get(key)
            if f is None or f.readonly:
                continue
            if f.kind == "secret" and (raw is None or str(raw).strip() == "") and key not in (clear or set()):
                continue  # blank secret means "leave it as it is"
            try:
                pending[key] = "" if key in (clear or set()) and f.kind == "secret" else cast(f, raw)
            except ValueError as exc:
                errors[key] = str(exc)
        if errors:
            raise SettingsError(errors)
        changed: set[str] = set()
        staged: list[tuple[Field, str, Any]] = []
        for key in reset:
            if key in BY_KEY and self._stored(BY_KEY[key])[0]:
                staged.append((BY_KEY[key], "reset", None))
        for key, value in pending.items():
            f = BY_KEY[key]
            if value != self.get(key):
                staged.append((f, "set", value))
        if not staged:
            return changed
        self._apply(staged)
        return {f.key for f, _, _ in staged}

    def _apply(self, staged: list[tuple[Field, str, Any]]) -> None:
        boot_before = dict(self.boot.values)
        boot_touched = any(f.bootstrap for f, _, _ in staged)
        for f, action, value in staged:
            if f.bootstrap:
                if action == "reset":
                    self.boot.values.pop(f.key, None)
                else:
                    self.boot.values[f.key] = value
        try:
            state_edits = [(f, a, v) for f, a, v in staged if not f.bootstrap]
            if state_edits:
                assert self._state is not None
                with self._state.mutate() as data:
                    for f, action, value in state_edits:
                        if action == "reset":
                            data["settings"].pop(f.key, None)
                        else:
                            data["settings"][f.key] = value
            if boot_touched:
                self.boot.save()
        except BaseException:
            self.boot.values = boot_before
            raise

    def set_bootstrap(self, key: str, value: str) -> None:
        """Persist one storage-connection value (used for auto-generated keys)."""
        self.boot.values[key] = value
        self.boot.save()

    # -- presenting --------------------------------------------------------
    def view(
        self, group: str, errors: Mapping[str, str] | None = None, submitted: Mapping[str, str] | None = None
    ) -> list[dict[str, Any]]:
        """Rows for the dashboard form: always the real effective value, plus where it came from."""
        rows = []
        for f in FIELDS:
            if f.group != group:
                continue
            value, source = self.resolve(f.key)
            shown = value
            if submitted and f.key in submitted and f.kind != "secret":
                shown = submitted[f.key]
            rows.append(
                {
                    "field": f,
                    "value": "" if f.kind == "secret" else shown,
                    "source": source,
                    "is_set": bool(value) if f.kind == "secret" else None,
                    "error": (errors or {}).get(f.key, ""),
                    "env": f.env_name,
                }
            )
        return rows
