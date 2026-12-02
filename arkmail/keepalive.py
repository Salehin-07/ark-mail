"""Self-ping loop so free hosts (e.g. Render) don't spin the service down for inactivity.

Reconfigurable at run time: the dashboard can switch it on/off or change the URL and interval without a restart.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime

import httpx

log = logging.getLogger(__name__)


class KeepAlive:
    def __init__(self) -> None:
        self.url = ""
        self.interval = 600.0
        self.last_status = ""
        self.last_at = ""
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def configure(self, enabled: bool, url: str, interval: float) -> None:
        with self._lock:
            self.url = url.rstrip("/") + "/healthz" if url else ""
            self.interval = float(interval)
            if enabled and self.url:
                if not self.running:
                    self._stop = threading.Event()
                    self._thread = threading.Thread(target=self._run, args=(self._stop,), name="keepalive", daemon=True)
                    self._thread.start()
                    log.info("Keep-alive pinging %s every %ss", self.url, int(self.interval))
            else:
                self.stop()

    def stop(self) -> None:
        self._stop.set()

    def ping_now(self) -> str:
        self._record(*self._ping())
        return self.last_status

    def _ping(self) -> tuple[bool, str]:
        if not self.url:
            return False, "No URL"
        try:
            with httpx.Client(timeout=15.0, headers={"User-Agent": "ark-mail-keepalive"}) as client:
                resp = client.get(self.url)
            return resp.status_code < 400, f"HTTP {resp.status_code}"
        except httpx.HTTPError as exc:
            return False, exc.__class__.__name__

    def _record(self, ok: bool, detail: str) -> None:
        self.last_status = ("OK " if ok else "Failed: ") + detail
        self.last_at = datetime.now(UTC).isoformat(timespec="seconds")
        if not ok:
            log.warning("Keep-alive ping failed: %s", detail)

    def _run(self, stop: threading.Event) -> None:
        # wait() returns True once stop is set, ending the loop; the interval is re-read every round.
        while not stop.wait(self.interval):
            self._record(*self._ping())
