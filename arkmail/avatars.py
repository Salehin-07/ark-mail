"""Profile pictures for people we get mail from or send mail to.

Our own accounts use the picture they uploaded. Everyone else is looked up on Gravatar, the public service most
mail apps use, *through this server*: the browser never talks to Gravatar, only a one-way hash of the address
is sent, and answers (including "no picture") are cached so each sender is asked about once.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections import OrderedDict

import httpx

log = logging.getLogger(__name__)

_ADDRESS = re.compile(r"^[^@\s<>\"']{1,64}@[^@\s<>\"']{1,255}$")
HIT_TTL = 24 * 3600
MISS_TTL = 6 * 3600
ERROR_TTL = 120
MAX_ENTRIES = 1000
MAX_BYTES = 200_000
SIZE = 128

Picture = tuple[str, bytes]  # (content type, bytes)


def plausible(address: str) -> bool:
    return bool(_ADDRESS.match(address or ""))


def gravatar_hash(address: str) -> str:
    return hashlib.sha256(address.strip().lower().encode()).hexdigest()


class GravatarCache:
    """Small in-memory cache with one lookup at a time per address (a newsletter in 25 rows asks once)."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client
        self._items: OrderedDict[str, tuple[float, Picture | None]] = OrderedDict()
        self._inflight: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=4.0, follow_redirects=True, headers={"User-Agent": "ArkMail"})
        return self._client

    def lookup(self, address: str) -> Picture | None:
        key = gravatar_hash(address)
        now = time.monotonic()
        with self._lock:
            hit = self._items.get(key)
            if hit and hit[0] > now:
                self._items.move_to_end(key)
                return hit[1]
            waiting = self._inflight.get(key)
            if waiting is None:
                self._inflight[key] = threading.Event()
        if waiting is not None:
            waiting.wait(8)
            with self._lock:
                hit = self._items.get(key)
            return hit[1] if hit else None
        picture, ttl = None, ERROR_TTL
        try:
            picture, ttl = self._fetch(key)
        finally:
            with self._lock:
                self._items[key] = (time.monotonic() + ttl, picture)
                self._items.move_to_end(key)
                while len(self._items) > MAX_ENTRIES:
                    self._items.popitem(last=False)
                self._inflight.pop(key).set()
        return picture

    def _fetch(self, key: str) -> tuple[Picture | None, int]:
        try:
            r = self._http().get(f"https://gravatar.com/avatar/{key}", params={"s": SIZE, "d": "404"})
        except httpx.HTTPError as exc:
            log.info("Gravatar lookup failed: %s", exc.__class__.__name__)
            return None, ERROR_TTL
        if r.status_code == 404:
            return None, MISS_TTL
        kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if (
            r.status_code != 200
            or kind not in {"image/jpeg", "image/png", "image/webp", "image/gif"}
            or len(r.content) > MAX_BYTES
        ):
            return None, ERROR_TTL
        return (kind, r.content), HIT_TTL
