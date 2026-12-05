"""Profile pictures for people we get mail from or send mail to.

Our own accounts use the picture they uploaded. For everyone else, in this order:

1. **Gravatar**, the public profile picture service, by a one-way hash of the address;
2. the sender's **company logo**, from the address's domain (``noreply@github.com`` shows GitHub's logo). Personal
   mail providers (gmail.com, outlook.com ...) are skipped, because their icon says nothing about the person.

All lookups go through this server: the browser never contacts a third party, only the hash (Gravatar) or the bare
domain (logos) leaves the server, and every answer, including "nothing found", is cached.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import httpx

log = logging.getLogger(__name__)

_ADDRESS = re.compile(r"^[^@\s<>\"']{1,64}@[^@\s<>\"']{1,255}$")
_DOMAIN = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")
HIT_TTL = 24 * 3600
MISS_TTL = 6 * 3600
ERROR_TTL = 120
MAX_ENTRIES = 2000
MAX_BYTES = 200_000
MIN_LOGO_BYTES = 120  # smaller than this is a blank/placeholder, not a logo
SIZE = 128
GRAVATAR_URL = "https://gravatar.com/avatar/{key}"
LOGO_URL = "https://icons.duckduckgo.com/ip3/{domain}.ico"  # swap here to use another favicon/logo service
_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/x-icon", "image/vnd.microsoft.icon"}

# Providers where the domain's logo would be the provider's, not the sender's.
PERSONAL_DOMAINS = frozenset(
    """gmail.com googlemail.com outlook.com hotmail.com live.com msn.com passport.com yahoo.com ymail.com rocketmail.com
    aol.com icloud.com me.com mac.com proton.me protonmail.com pm.me gmx.com gmx.net gmx.de web.de mail.com fastmail.com
    fastmail.fm zoho.com zohomail.com yandex.com yandex.ru mail.ru bk.ru inbox.ru list.ru qq.com 163.com 126.com sina.com
    hey.com tutanota.com tuta.io tutamail.com duck.com skiff.com mailinator.com yahoo.co.uk yahoo.co.in yahoo.co.jp
    hotmail.co.uk outlook.sa live.co.uk""".split()
)
_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne"}

Picture = tuple[str, bytes]  # (content type, bytes)


def plausible(address: str) -> bool:
    return bool(_ADDRESS.match(address or ""))


def gravatar_hash(address: str) -> str:
    return hashlib.sha256(address.strip().lower().encode()).hexdigest()


def logo_domains(address: str, own_domain: str = "") -> list[str]:
    """Domains worth asking for a logo, most specific first (``mail.shop.com`` -> ``mail.shop.com``, ``shop.com``)."""
    domain = address.rpartition("@")[2].strip().lower().rstrip(".")
    if not _DOMAIN.match(domain) or domain in PERSONAL_DOMAINS or domain == own_domain.lower():
        return []
    labels = domain.split(".")
    keep = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL else 2
    parent = ".".join(labels[-keep:])
    out = [domain] if domain != parent else []
    if parent not in PERSONAL_DOMAINS and parent != own_domain.lower():
        out.append(parent)
    return out[:2]


class AvatarCache:
    """In-memory cache, one lookup at a time per key (a newsletter in 25 rows asks once)."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client
        self._items: OrderedDict[str, tuple[float, Picture | None]] = OrderedDict()
        self._inflight: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=3.0, follow_redirects=True, headers={"User-Agent": "ArkMail"})
        return self._client

    # -- public ------------------------------------------------------------------------------------
    def lookup(self, address: str, *, gravatar: bool = True, logos: bool = True, own_domain: str = "") -> Picture | None:
        key = f"a{int(gravatar)}{int(logos)}:{gravatar_hash(address)}"
        return self._cached(key, lambda: self._resolve(address, gravatar, logos, own_domain))

    def lookup_soon(
        self, address: str, *, gravatar: bool = True, logos: bool = True, own_domain: str = "", wait: float = 1.2
    ) -> tuple[Picture | None, bool]:
        """Like ``lookup`` but never holds a web thread longer than ``wait`` seconds: a slow lookup carries on in a
        small background pool and fills the cache for the next request. Returns (picture, finished)."""
        key = f"a{int(gravatar)}{int(logos)}:{gravatar_hash(address)}"
        with self._lock:
            hit = self._items.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1], True
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="avatar")
            pool = self._pool
        future = pool.submit(self.lookup, address, gravatar=gravatar, logos=logos, own_domain=own_domain)
        try:
            return future.result(timeout=wait), True
        except FutureTimeout:
            return None, False
        except Exception:  # noqa: BLE001 - a picture is never worth an error page
            log.info("Picture lookup crashed", exc_info=True)
            return None, True

    # -- resolving ---------------------------------------------------------------------------------
    def _resolve(self, address: str, gravatar: bool, logos: bool, own_domain: str) -> tuple[Picture | None, int]:
        ttl = MISS_TTL
        if gravatar:
            picture, ttl = self._gravatar(gravatar_hash(address))
            if picture:
                return picture, ttl
        if logos:
            for domain in logo_domains(address, own_domain):
                found = self._cached(f"d:{domain}", lambda d=domain: self._logo(d))
                if found:
                    return found, HIT_TTL
        return None, ttl

    def _gravatar(self, key: str) -> tuple[Picture | None, int]:
        return self._get(GRAVATAR_URL.format(key=key), {"s": SIZE, "d": "404"})

    def _logo(self, domain: str) -> tuple[Picture | None, int]:
        picture, ttl = self._get(LOGO_URL.format(domain=domain), {})
        if picture and len(picture[1]) < MIN_LOGO_BYTES:
            return None, MISS_TTL
        return picture, ttl

    def _get(self, url: str, params: dict) -> tuple[Picture | None, int]:
        try:
            r = self._http().get(url, params=params)
        except httpx.HTTPError as exc:
            log.info("Picture lookup failed: %s", exc.__class__.__name__)
            return None, ERROR_TTL
        if r.status_code in (403, 404, 410):
            return None, MISS_TTL
        kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if r.status_code != 200 or kind not in _IMAGE_TYPES or not r.content or len(r.content) > MAX_BYTES:
            return None, ERROR_TTL
        return (kind, r.content), HIT_TTL

    # -- cache with in-flight de-duplication -------------------------------------------------------
    def _cached(self, key: str, produce: Callable[[], tuple[Picture | None, int]]) -> Picture | None:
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
            waiting.wait(10)
            with self._lock:
                hit = self._items.get(key)
            return hit[1] if hit else None
        picture, ttl = None, ERROR_TTL
        try:
            picture, ttl = produce()
        finally:
            with self._lock:
                self._items[key] = (time.monotonic() + ttl, picture)
                self._items.move_to_end(key)
                while len(self._items) > MAX_ENTRIES:
                    self._items.popitem(last=False)
                self._inflight.pop(key).set()
        return picture


GravatarCache = AvatarCache  # the old name
