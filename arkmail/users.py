"""Accounts: addresses, password hashes and a role. Persisted inside the shared state document."""

from __future__ import annotations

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
MAX_SIGNATURE = 1000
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

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def name(self) -> str:
        return self.email.split("@", 1)[0]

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

    def _users(self) -> dict[str, User]:
        return {
            email: User(
                email,
                rec.get("role", "user"),
                rec.get("created_at", ""),
                rec["password_hash"],
                bool(rec.get("root")),
                bool(rec.get("default_password")),
                rec.get("signature", ""),
            )
            for email, rec in self._state.data["users"].items()
        }

    def normalize(self, email: str) -> str:
        return (email or "").strip().lower()

    def get(self, email: str) -> User | None:
        with self._lock:
            rec = self._state.data["users"].get(self.normalize(email))
            return self._users().get(self.normalize(email)) if rec else None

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

    def set_signature(self, email: str, signature: str) -> User:
        """Any user may set their own signature; it is appended to the mail they write."""
        signature = (signature or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if len(signature) > MAX_SIGNATURE:
            raise UserError(f"Signature must be at most {MAX_SIGNATURE} characters")
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            new = replace(old, signature=signature)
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

    def delete(self, email: str) -> None:
        with self._lock:
            old = self.get(email)
            if old is None:
                raise UserError("No such user")
            if old.root:
                raise UserError("The root account cannot be deleted")
            with self._state.mutate() as data:
                del data["users"][old.email]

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
