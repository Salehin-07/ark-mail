"""Accounts: addresses, password hashes and a role. Persisted inside the shared state document."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import secrets
import threading
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from werkzeug.security import check_password_hash, generate_password_hash

from arkmail.state import StateStore

if TYPE_CHECKING:
    from arkmail.settings import Settings

DEFAULT_PASSWORD = "ark"
MAX_PASSWORD = 128
MAX_AVATAR = 40_000  # bytes. Pictures live inside the one shared state document, so they are kept small.
_AVATAR_MAGIC = {
    "image/webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
    "image/jpeg": lambda b: b[:3] == b"\xff\xd8\xff",
    "image/png": lambda b: b[:8] == b"\x89PNG\r\n\x1a\n",
}
_DATA_URL = re.compile(r"^data:(image/(?:webp|jpeg|png));base64,([A-Za-z0-9+/=\s]+)$")
LOCAL_PART = re.compile(r"^[a-z0-9](?:[a-z0-9._+-]{0,62}[a-z0-9])?$")
_DUMMY_HASH = generate_password_hash("not-a-real-password")


class UserError(ValueError):
    """A user-facing validation problem."""


@dataclass(frozen=True)
class User:
    email: str
    role: str
    created_at: str
    password_hash: str
    root: bool = False
    default_password: bool = False
    signature: str = ""
    avatar_type: str = ""
    avatar: str = ""  # base64 of the picture; empty means none
    signature_html: bool = False
    mail_avatar: bool = True  # put the profile picture into outgoing mail (served from a public link)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def name(self) -> str:
        return self.email.split("@", 1)[0]

    @property
    def avatar_bytes(self) -> bytes:
        return base64.b64decode(self.avatar) if self.avatar else b""

    @property
    def avatar_v(self) -> str:
        """Cache-buster for the picture's URL; changes whenever the picture does."""
        return hashlib.sha256(self.avatar.encode()).hexdigest()[:8] if self.avatar else ""

    @property
    def fingerprint(self) -> str:
        """Changes whenever the password or role changes; used to invalidate old sessions."""
        return hashlib.sha256(f"{self.password_hash}|{self.role}".encode()).hexdigest()[:24]

    def record(self) -> dict:
        rec = {"password_hash": self.password_hash, "role": self.role, "created_at": self.created_at}
        if self.root:
            rec["root"] = True
        if self.default_password:
            rec["default_password"] = True
        if self.signature:
            rec["signature"] = self.signature
            if self.signature_html:
                rec["signature_html"] = True
        if self.avatar:
            rec["avatar_type"] = self.avatar_type
            rec["avatar"] = self.avatar
        if not self.mail_avatar:
            rec["mail_avatar"] = False
        return rec


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class UserStore:
    def __init__(self, state: StateStore, settings: Settings) -> None:
        self._state = state
        self._settings = settings
        self._lock = threading.RLock()

    # -- reading ---------------------------------------------------------
    @property
    def domain(self) -> str:
        return self._settings.mail_domain

    @staticmethod
    def _make(email: str, rec: dict) -> User:
        return User(
            email,
            rec.get("role", "user"),
            rec.get("created_at", ""),
            rec["password_hash"],
            bool(rec.get("root")),
            bool(rec.get("default_password")),
            rec.get("signature", ""),
            rec.get("avatar_type", ""),
            rec.get("avatar", ""),
            bool(rec.get("signature_html")),
            bool(rec.get("mail_avatar", True)),
        )

    def _users(self) -> dict[str, User]:
        return {email: self._make(email, rec) for email, rec in self._state.data["users"].items()}

    def normalize(self, email: str) -> str:
        return (email or "").strip().lower()

    def get(self, email: str) -> User | None:
        with self._lock:
            key = self.normalize(email)
            rec = self._state.data["users"].get(key)
            return self._make(key, rec) if rec else None

    def all(self) -> list[User]:
        with self._lock:
            return sorted(self._users().values(), key=lambda u: (not u.root, not u.is_admin, u.email))

    def root(self) -> User | None:
        return next((u for u in self.all() if u.root), None)

    def authenticate(self, email: str, password: str) -> User | None:
        user = self.get(email)
        # Always run one hash check so unknown users cost the same time as wrong passwords.
        ok = check_password_hash(user.password_hash if user else _DUMMY_HASH, password or "")
        return user if (user and ok) else None

    # -- validation ------------------------------------------------------
    def validate_address(self, email: str) -> str:
        email = self.normalize(email)
        local, _, domain = email.partition("@")
        if domain != self.domain:
            raise UserError(f"Address must end with @{self.domain}")
        if not LOCAL_PART.match(local):
            raise UserError("Use letters, numbers and . _ + - (1-64 characters) before the @")
        return email

    def validate_password(self, password: str) -> None:
        minimum = max(8, int(self._settings.min_password_length))
        if len(password) < minimum:
            raise UserError(f"Password must be at least {minimum} characters")
        if len(password) > MAX_PASSWORD:
            raise UserError(f"Password must be at most {MAX_PASSWORD} characters")

    # -- mutations -------------------------------------------------------
    def create(self, email: str, password: str, role: str = "user") -> User:
        email = self.validate_address(email)
        self.validate_password(password)
        if role not in {"user", "admin"}:
            raise UserError("Unknown role")
        with self._lock:
            if email in self._state.data["users"]:
                raise UserError("That address already exists")
            user = User(email, role, _now(), generate_password_hash(password))
            with self._state.mutate() as data:
                data["users"][email] = user.record()
            return user

    def set_password(self, email: str, password: str) -> User:
        self.validate_password(password)
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            new = replace(old, password_hash=generate_password_hash(password), default_password=False)
            with self._state.mutate() as data:
                data["users"][old.email] = new.record()
            return new

    def set_signature(self, email: str, signature: str, html: bool = False) -> User:
        """Any user may set their own signature (plain text or HTML); it is added to the mail they write."""
        signature = (signature or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            new = replace(old, signature=signature, signature_html=bool(html and signature))
            with self._state.mutate() as data:
                data["users"][old.email] = new.record()
            return new

    def set_avatar(self, email: str, data_url: str = "", raw: bytes = b"", content_type: str = "") -> User:
        """Set the profile picture from a browser-resized ``data:`` URL, or from raw uploaded bytes."""
        if data_url:
            m = _DATA_URL.match(data_url.strip())
            if not m:
                raise UserError("Use a PNG, JPEG or WebP picture")
            content_type = m.group(1)
            try:
                raw = base64.b64decode("".join(m.group(2).split()), validate=True)
            except (binascii.Error, ValueError):
                raise UserError("That picture could not be read") from None
        content_type = (content_type or "").lower().replace("image/jpg", "image/jpeg")
        check = _AVATAR_MAGIC.get(content_type)
        if not raw or check is None or not check(raw):
            raise UserError("Use a PNG, JPEG or WebP picture")
        if len(raw) > MAX_AVATAR:
            raise UserError(f"Picture is too large ({MAX_AVATAR // 1000} KB at most)")
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            new = replace(old, avatar_type=content_type, avatar=base64.b64encode(raw).decode())
            with self._state.mutate() as data:
                data["users"][old.email] = new.record()
            return new

    def set_mail_avatar(self, email: str, on: bool) -> User:
        """Choose whether the profile picture is added to the mail this user sends."""
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            new = replace(old, mail_avatar=bool(on))
            with self._state.mutate() as data:
                data["users"][old.email] = new.record()
            return new

    def clear_avatar(self, email: str) -> User:
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            new = replace(old, avatar_type="", avatar="")
            with self._state.mutate() as data:
                data["users"][old.email] = new.record()
            return new

    def set_role(self, email: str, role: str) -> User:
        if role not in {"user", "admin"}:
            raise UserError("Unknown role")
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            if old.root:
                raise UserError("The root account is always an admin")
            new = replace(old, role=role, root=False)
            with self._state.mutate() as data:
                data["users"][old.email] = new.record()
            return new

    def admin_count(self) -> int:
        return sum(1 for u in self.all() if u.is_admin)

    def delete(self, email: str) -> None:
        """Delete any account, the root admin included, as long as one admin is left.

        Deleting the root account hands the root role to the longest-standing remaining admin.
        """
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            if old.is_admin and self.admin_count() <= 1:
                raise UserError("This is the only admin. Make someone else an admin first.")
            heir = None
            if old.root:
                admins = sorted(
                    (u for u in self.all() if u.is_admin and u.email != old.email), key=lambda u: (u.created_at, u.email)
                )
                heir = admins[0]
            with self._state.mutate() as data:
                del data["users"][old.email]
                if heir:
                    data["users"][heir.email] = replace(heir, root=True).record()

    # -- start-up --------------------------------------------------------
    def ensure_domain(self) -> bool:
        """Rename every account to the current mail domain if it changed. Returns True if anything moved."""
        with self._lock:
            current = self._state.meta.get("domain")
            target = self.domain
            if current == target:
                return False
            moved = {}
            for email, rec in self._state.data["users"].items():
                local = email.split("@", 1)[0]
                moved[f"{local}@{target}"] = rec
            with self._state.mutate() as data:
                data["users"] = moved
                data["meta"]["domain"] = target
            return bool(current) and bool(moved)

    def ensure_root(self, email_hint: str = "", password: str = "") -> User:
        """Create the first admin when there are no accounts yet (admin@<domain> / ark unless told otherwise)."""
        with self._lock:
            existing = self.root()
            if existing:
                return existing
            admins = sorted((u for u in self.all() if u.is_admin), key=lambda u: (u.created_at, u.email))
            if admins:  # the root account was deleted or renamed away: the longest-standing admin takes over
                with self._state.mutate() as data:
                    data["users"][admins[0].email] = replace(admins[0], root=True).record()
                return self.get(admins[0].email)
            local = (email_hint.split("@", 1)[0] if email_hint else "") or "admin"
            local = local.strip().lower()
            if not LOCAL_PART.match(local):
                local = "admin"
            email = f"{local}@{self.domain}"
            chosen = password or DEFAULT_PASSWORD
            if password:
                self.validate_password(password)
            with self._state.mutate() as data:
                # An older file might already hold this address: promote it instead of failing.
                keep = data["users"].get(email, {})
                user = User(
                    email,
                    "admin",
                    keep.get("created_at") or _now(),
                    generate_password_hash(chosen),
                    True,
                    chosen == DEFAULT_PASSWORD,
                )
                data["users"][email] = user.record()
                data["meta"].setdefault("domain", self.domain)
            return user

    def reset_root_password(self, password: str) -> None:
        root = self.root()
        if root:
            self.set_password(root.email, password)

    @staticmethod
    def random_password() -> str:
        return secrets.token_urlsafe(9)
