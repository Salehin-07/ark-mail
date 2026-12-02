"""Persist the document in a GitHub repository (private or public) through the Contents API.

Free hosts have ephemeral disks, so the state is committed to a repo and pulled again on start-up. The repository
should be separate from the application repository. Single-writer assumption: one running instance.
"""

from __future__ import annotations

import base64
import logging
import time

import httpx

from arkmail.storage.base import StorageError

log = logging.getLogger(__name__)
API = "https://api.github.com"


class GitHubStorage:
    def __init__(
        self,
        repo: str,
        token: str,
        branch: str = "main",
        path: str = "ark-mail.json",
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.repo = repo
        self.branch = branch or "main"
        self.path = path.lstrip("/")
        self.description = f"GitHub repo {repo}@{self.branch}:{self.path}"
        self._sha: str | None = None
        self.private: bool | None = None
        self._client = httpx.Client(
            base_url=API,
            timeout=20.0,
            transport=transport,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ark-mail",
            },
        )

    # -- helpers -----------------------------------------------------------
    def _url(self) -> str:
        return f"/repos/{self.repo}/contents/{self.path}"

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        last: Exception | None = None
        for attempt in range(3):
            try:
                resp = self._client.request(method, url, **kwargs)
            except httpx.HTTPError as exc:
                last = exc
                time.sleep(0.4 * (attempt + 1))
                continue
            if resp.status_code >= 500 and method == "GET":
                time.sleep(0.4 * (attempt + 1))
                last = None
                continue
            return self._check(resp)
        raise StorageError(f"Could not reach GitHub ({last.__class__.__name__ if last else 'server error'})")

    @staticmethod
    def _check(resp: httpx.Response) -> httpx.Response:
        if resp.status_code == 401:
            raise StorageError("GitHub rejected the token (expired or revoked).")
        if resp.status_code == 403:
            if resp.headers.get("x-ratelimit-remaining") == "0":
                raise StorageError("GitHub rate limit reached. Try again in a few minutes.")
            raise StorageError("The token is not allowed to do that: it needs 'Contents: read & write' on the repo.")
        return resp

    def inspect(self) -> dict[str, bool]:
        """Return {'private': bool}. Raises StorageError with a human reason if the repo is unusable."""
        resp = self._request("GET", f"/repos/{self.repo}")
        if resp.status_code == 404:
            raise StorageError(f"Repository {self.repo} was not found, or the token cannot see it.")
        if resp.status_code != 200:
            raise StorageError(f"GitHub answered HTTP {resp.status_code} for {self.repo}.")
        body = resp.json()
        perms = body.get("permissions") or {}
        if perms and not (perms.get("push") or perms.get("admin")):
            raise StorageError("The token can read this repo but not write to it.")
        self.private = bool(body.get("private", False))
        return {"private": self.private}

    def is_private(self) -> bool:
        return self.inspect()["private"]

    # -- Storage API -------------------------------------------------------
    def read(self) -> bytes | None:
        resp = self._request("GET", self._url(), params={"ref": self.branch})
        if resp.status_code == 404:
            self._sha = None
            return None
        if resp.status_code != 200:
            raise StorageError(f"GitHub read failed (HTTP {resp.status_code})")
        body = resp.json()
        self._sha = body.get("sha")
        if body.get("encoding") == "base64" and body.get("content"):
            return base64.b64decode(body["content"])
        raw = self._request(
            "GET", self._url(), params={"ref": self.branch}, headers={"Accept": "application/vnd.github.raw+json"}
        )
        if raw.status_code != 200:
            raise StorageError(f"GitHub read failed (HTTP {raw.status_code})")
        return raw.content

    def write(self, data: bytes) -> None:
        for attempt in (1, 2):
            payload = {
                "message": "chore: update Ark Mail data",
                "content": base64.b64encode(data).decode(),
                "branch": self.branch,
            }
            if self._sha:
                payload["sha"] = self._sha
            resp = self._request("PUT", self._url(), json=payload)
            if resp.status_code in (200, 201):
                self._sha = resp.json()["content"]["sha"]
                return
            if resp.status_code in (409, 422) and attempt == 1:
                self._refresh_sha()  # stale sha, or the file appeared elsewhere: refresh and retry once
                continue
            if resp.status_code in (404, 422):
                raise StorageError(f"GitHub could not write to {self.repo}@{self.branch} (does the branch exist?)")
            raise StorageError(f"GitHub write failed (HTTP {resp.status_code})")

    def _refresh_sha(self) -> None:
        resp = self._request("GET", self._url(), params={"ref": self.branch})
        self._sha = resp.json().get("sha") if resp.status_code == 200 else None
