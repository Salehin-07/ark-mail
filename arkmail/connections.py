"""Connections for MCP clients (Claude Code, Codex, opencode, Gemini, Claude, ChatGPT, ...).

Two ways in, both created **only by admins** and both bound to one mailbox:

* **Access tokens**: made on Dashboard → Connections, shown once, stored only as a hash.
* **OAuth**: the client registers itself (stateless, nothing is stored), then an admin approves it on the consent page.
  Access tokens are signed and short-lived; the long-lived part is a grant stored in the shared state document.

Every request re-checks that the mailbox still exists and that the admin who created the connection is still an admin,
so deleting or demoting someone cuts off what they connected.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from itsdangerous import BadData, URLSafeTimedSerializer

from arkmail.state import StateStore
from arkmail.users import UserStore

SCOPES: dict[str, str] = {"mail:read": "Read mail", "mail:send": "Send mail"}
ACCESS_TTL = 8 * 3600
CODE_TTL = 120
TOKEN_PREFIX, ACCESS_PREFIX, REFRESH_PREFIX = "amt_", "amo_", "amr_"
_BAD_SCHEMES = {"javascript", "data", "file", "vbscript", "about", "blob", "ftp", "ws", "wss", "http", "https"}
_SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*$")
_LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]"}


class ConnectionError_(ValueError):  # noqa: N801 - avoid shadowing the builtin ConnectionError
    """A message that is safe to show to an admin."""


@dataclass(frozen=True)
class Principal:
    mailbox: str
    scopes: frozenset[str]
    label: str
    kind: str  # "token" | "oauth"
    ref: str

    def can(self, scope: str) -> bool:
        return scope in self.scopes


def normalize_scopes(raw: Iterable[str] | str | None) -> frozenset[str]:
    items = raw.replace(",", " ").split() if isinstance(raw, str) else list(raw or [])
    return frozenset(s for s in (i.strip() for i in items) if s in SCOPES)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def pkce_matches(verifier: str, challenge: str) -> bool:
    if not (43 <= len(verifier) <= 128) or not re.fullmatch(r"[A-Za-z0-9\-._~]+", verifier):
        return False
    return hmac.compare_digest(b64url(hashlib.sha256(verifier.encode()).digest()), challenge)


def valid_redirect(uri: str) -> bool:
    """https, loopback http (any port) or a private-use scheme such as ``cursor://``; never a fragment."""
    try:
        p = urlparse(uri)
    except ValueError:
        return False
    if not uri or len(uri) > 1000 or p.fragment or any(c in uri for c in " \r\n\t\\"):
        return False
    scheme = p.scheme.lower()
    if scheme == "https":
        return bool(p.hostname)
    if scheme == "http":
        return (p.hostname or "").lower() in _LOOPBACK
    return bool(_SCHEME.match(scheme)) and scheme not in _BAD_SCHEMES


class Connections:
    def __init__(self, state: StateStore, users: UserStore, secret: Callable[[], str]) -> None:
        self._state = state
        self._users = users
        self._secret = secret
        self._lock = threading.RLock()
        self._codes: dict[str, dict[str, Any]] = {}
        self.last_used: dict[str, float] = {}

    # -- helpers -------------------------------------------------------------------------------------
    def _section(self, name: str) -> dict[str, dict[str, Any]]:
        return (self._state.data.get("mcp") or {}).get(name) or {}

    def _check_target(self, admin_email: str, mailbox: str, scopes: frozenset[str]) -> str:
        creator = self._users.get(admin_email)
        if creator is None or not creator.is_admin:
            raise ConnectionError_("Only admins can add connections.")
        box = self._users.get(mailbox)
        if box is None:
            raise ConnectionError_("That mailbox does not exist.")
        if not scopes:
            raise ConnectionError_("Pick at least one permission.")
        return box.email

    def _live(self, rec: dict[str, Any]) -> bool:
        creator = self._users.get(rec.get("created_by", ""))
        return bool(creator and creator.is_admin and self._users.get(rec.get("mailbox", "")))

    def _serializer(self, salt: str) -> URLSafeTimedSerializer:
        return URLSafeTimedSerializer(self._secret(), salt=salt)

    # -- access tokens (made on the dashboard) -------------------------------------------------------
    def create_token(self, admin_email: str, label: str, mailbox: str, scopes: Iterable[str]) -> tuple[str, str]:
        wanted = normalize_scopes(scopes)
        box = self._check_target(admin_email, mailbox, wanted)
        label = (label or "").strip()[:60] or "Unnamed"
        with self._lock:
            tid = secrets.token_hex(4)
            while tid in self._section("tokens"):
                tid = secrets.token_hex(4)
            secret = secrets.token_urlsafe(32)
            with self._state.mutate() as data:
                data.setdefault("mcp", {}).setdefault("tokens", {})[tid] = {
                    "label": label,
                    "mailbox": box,
                    "scopes": sorted(wanted),
                    "created_by": self._users.normalize(admin_email),
                    "created_at": _now(),
                    "hash": _digest(secret),
                }
        return tid, f"{TOKEN_PREFIX}{tid}.{secret}"

    def tokens(self) -> list[dict[str, Any]]:
        out = [
            {"id": i, **{k: v for k, v in r.items() if k != "hash"}, "live": self._live(r)}
            for i, r in self._section("tokens").items()
        ]
        return sorted(out, key=lambda r: r["created_at"], reverse=True)

    def revoke_token(self, tid: str) -> bool:
        with self._lock:
            if tid not in self._section("tokens"):
                return False
            with self._state.mutate() as data:
                del data["mcp"]["tokens"][tid]
            return True

    # -- oauth grants --------------------------------------------------------------------------------
    def grants(self) -> list[dict[str, Any]]:
        out = [
            {"id": i, **{k: v for k, v in r.items() if k not in {"refresh_hash", "prev_hash"}}, "live": self._live(r)}
            for i, r in self._section("grants").items()
        ]
        return sorted(out, key=lambda r: r["created_at"], reverse=True)

    def revoke_grant(self, gid: str) -> bool:
        with self._lock:
            if gid not in self._section("grants"):
                return False
            with self._state.mutate() as data:
                del data["mcp"]["grants"][gid]
            return True

    def create_grant(
        self, client_id: str, client_name: str, mailbox: str, scopes: Iterable[str], admin_email: str
    ) -> tuple[str, str]:
        wanted = normalize_scopes(scopes)
        box = self._check_target(admin_email, mailbox, wanted)
        with self._lock:
            gid = secrets.token_hex(6)
            secret = secrets.token_urlsafe(32)
            with self._state.mutate() as data:
                data.setdefault("mcp", {}).setdefault("grants", {})[gid] = {
                    "label": (client_name or "").strip()[:60] or "OAuth app",
                    "client_id": client_id,
                    "mailbox": box,
                    "scopes": sorted(wanted),
                    "created_by": self._users.normalize(admin_email),
                    "created_at": _now(),
                    "refresh_hash": _digest(secret),
                    "prev_hash": "",
                }
        return gid, f"{REFRESH_PREFIX}{gid}.{secret}"

    def access_token(self, gid: str) -> str:
        return ACCESS_PREFIX + self._serializer("arkmail-oauth-access").dumps({"g": gid})

    def refresh(self, refresh_token: str, client_id: str) -> tuple[str, str, frozenset[str]] | None:
        """Trade a refresh token for a new one (rotation). The previous one stays valid once, so a lost reply is harmless."""
        if not refresh_token.startswith(REFRESH_PREFIX):
            return None
        gid, _, secret = refresh_token[len(REFRESH_PREFIX) :].partition(".")
        with self._lock:
            rec = self._section("grants").get(gid)
            if not rec or rec.get("client_id") != client_id or not self._live(rec):
                return None
            given = _digest(secret)
            if not (
                hmac.compare_digest(given, rec["refresh_hash"])
                or (rec.get("prev_hash") and hmac.compare_digest(given, rec["prev_hash"]))
            ):
                return None
            new = secrets.token_urlsafe(32)
            with self._state.mutate() as data:
                grant = data["mcp"]["grants"][gid]
                grant["prev_hash"], grant["refresh_hash"] = grant["refresh_hash"], _digest(new)
            return gid, f"{REFRESH_PREFIX}{gid}.{new}", frozenset(rec["scopes"])

    # -- authorization codes (in memory, single use) -------------------------------------------------
    def put_code(self, data: dict[str, Any]) -> str:
        code = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._codes = {c: d for c, d in self._codes.items() if d["exp"] > now}
            self._codes[code] = {**data, "exp": now + CODE_TTL}
        return code

    def take_code(self, code: str) -> dict[str, Any] | None:
        with self._lock:
            data = self._codes.pop(code, None)
        return data if data and data["exp"] > time.monotonic() else None

    # -- stateless OAuth clients (dynamic registration stores nothing) -------------------------------
    def make_client(self, name: str, redirect_uris: list[str], method: str) -> tuple[str, str]:
        cid = self._serializer("arkmail-oauth-client").dumps({"n": name[:80], "r": redirect_uris, "m": method})
        return cid, ("" if method == "none" else self.client_secret(cid))

    def parse_client(self, client_id: str) -> dict[str, Any] | None:
        try:
            data = self._serializer("arkmail-oauth-client").loads(client_id or "")
        except BadData:
            return None
        return data if isinstance(data, dict) and data.get("r") else None

    def client_secret(self, client_id: str) -> str:
        return b64url(hmac.new(self._secret().encode(), b"client-secret:" + client_id.encode(), hashlib.sha256).digest())

    # -- who is calling? ------------------------------------------------------------------------------
    def authenticate(self, bearer: str) -> Principal | None:
        bearer = (bearer or "").strip()
        if bearer.startswith(TOKEN_PREFIX):
            tid, _, secret = bearer[len(TOKEN_PREFIX) :].partition(".")
            rec = self._section("tokens").get(tid)
            if not rec or not secret or not hmac.compare_digest(_digest(secret), rec["hash"]):
                return None
            ref, kind = f"token:{tid}", "token"
        elif bearer.startswith(ACCESS_PREFIX):
            try:
                gid = (
                    self._serializer("arkmail-oauth-access").loads(bearer[len(ACCESS_PREFIX) :], max_age=ACCESS_TTL).get("g", "")
                )
            except (BadData, AttributeError):
                return None
            rec = self._section("grants").get(gid)
            if not rec:
                return None
            ref, kind = f"grant:{gid}", "oauth"
        else:
            return None
        if not self._live(rec):
            return None
        self.last_used[ref] = time.time()
        return Principal(rec["mailbox"], frozenset(rec["scopes"]), rec.get("label", ""), kind, ref)
