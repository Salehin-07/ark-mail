"""Thin service layer over the official Resend SDK.

Resend is the single source of truth for messages: sent mail comes from ``resend.Emails.list`` and received
(inbound) mail from ``resend.Emails.Receiving``. Mail is attributed to a mailbox by address, so no message data
is stored here. Configuration is read live from the dashboard settings.
"""

from __future__ import annotations

import base64
import html
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from email.utils import parseaddr
from typing import Any

import resend
from resend.exceptions import InvalidApiKeyError, MissingApiKeyError, RateLimitError, ResendError

from arkmail.settings import Settings

log = logging.getLogger(__name__)


class MailError(RuntimeError):
    """A message-safe error that can be shown to the user."""


class NotFound(MailError):
    pass


@dataclass
class Message:
    id: str
    folder: str
    sender: str
    sender_name: str
    sender_addr: str
    to: list[str]
    cc: list[str]
    subject: str
    created_at: str
    text: str = ""
    html: str = ""
    message_id: str = ""
    reply_to: list[str] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)


def _as_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def addr_of(value: str) -> str:
    return parseaddr(value or "")[1].lower()


def split_addresses(raw: str) -> list[str]:
    """Split a user-typed list on commas/semicolons/newlines."""
    parts = raw.replace(";", ",").replace("\n", ",").split(",")
    return [p.strip() for p in parts if p.strip()]


def _to_message(raw: dict[str, Any], folder: str) -> Message:
    sender = raw.get("from") or ""
    name, addr = parseaddr(sender)
    return Message(
        id=raw["id"],
        folder=folder,
        sender=sender,
        sender_name=name or addr.split("@")[0] or sender,
        sender_addr=addr.lower(),
        to=_as_list(raw.get("to")),
        cc=_as_list(raw.get("cc")),
        subject=(raw.get("subject") or "").strip() or "(no subject)",
        created_at=str(raw.get("created_at") or ""),
        text=raw.get("text") or "",
        html=raw.get("html") or "",
        message_id=raw.get("message_id") or "",
        reply_to=_as_list(raw.get("reply_to")),
        attachments=list(raw.get("attachments") or []),
    )


def _recipients(raw: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for key in ("to", "cc", "bcc", "received_for"):
        out.update(addr_of(a) for a in _as_list(raw.get(key)))
    return out


def explain(exc: Exception, domain: str = "") -> str:
    """Turn a Resend/SDK failure into one actionable sentence. The raw detail always goes to the log."""
    message = str(getattr(exc, "message", "") or exc)
    low = message.lower()
    code = str(getattr(exc, "code", ""))
    if isinstance(exc, RateLimitError):
        return "Resend is rate limiting requests (2 per second on the default plan). Try again in a moment."
    if isinstance(exc, MissingApiKeyError | InvalidApiKeyError) or "api key is invalid" in low:
        return "Resend rejected the API key. An administrator needs to check it under Dashboard → Mail."
    if "restricted" in low and "send" in low:
        return "This Resend API key can only send mail. Listing mail needs a key with full access."
    if "not verified" in low or "domain is not" in low:
        name = f"The domain {domain} is" if domain else "Your domain is"
        return f"{name} not verified in Resend yet, so it cannot send. Add the DNS records shown under Dashboard → Mail."
    if "testing emails" in low or "only send testing" in low:
        return "Resend is in testing mode: verify your domain in Resend before sending to other people."
    if isinstance(exc, ResendError) and message and not message.startswith("Request failed"):
        return f"Resend: {message[:240]}"
    if code == "HttpClientError" or message.startswith("Request failed") or isinstance(exc, (OSError, RuntimeError)):
        return "Could not reach Resend. Check the server's internet access and try again."
    return "Resend returned an unexpected error. See Dashboard → System → Logs."


class MailService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.enabled = False
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._parsed: dict[tuple[str, str], tuple[list[dict[str, Any]], list[Message]]] = {}
        self._messages: OrderedDict[tuple[str, str], tuple[float, dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()
        self.configure()

    def configure(self) -> None:
        """Pick up a changed API key or limits from the dashboard."""
        key = self.settings.resend_api_key
        self.enabled = bool(key)
        if key:
            resend.api_key = key
        self.invalidate()

    # -- helpers ---------------------------------------------------------
    def _require(self) -> None:
        if not self.enabled:
            raise MailError("Mail is not connected yet. An administrator needs to add the Resend API key.")

    def _guard(self, exc: Exception) -> MailError:
        log.warning("Resend call failed: %s: %s", exc.__class__.__name__, exc)
        return MailError(explain(exc, self.settings.mail_domain))

    def _scan(self, kind: str, force: bool = False) -> list[dict[str, Any]]:
        """Fetch (and briefly cache) the account-wide list for 'inbox' or 'sent'."""
        self._require()
        ttl = min(5, self.settings.mail_cache_seconds) if force else self.settings.mail_cache_seconds
        with self._lock:
            hit = self._cache.get(kind)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
            items: list[dict[str, Any]] = []
            after: str | None = None
            try:
                while len(items) < self.settings.mail_max_scan:
                    params: dict[str, Any] = {"limit": 100}
                    if after:
                        params["after"] = after
                    page = resend.Emails.Receiving.list(params) if kind == "inbox" else resend.Emails.list(params)
                    data = page.get("data", []) or []
                    items.extend(data)
                    if not page.get("has_more") or not data:
                        break
                    after = data[-1]["id"]
            except Exception as exc:
                if hit:  # serve stale data rather than an empty mailbox
                    log.warning("Using stale %s list after error: %s", kind, exc)
                    return hit[1]
                raise self._guard(exc) from exc
            self._cache[kind] = (time.monotonic(), items)
            return items

    def invalidate(self) -> None:
        with self._lock:
            self._cache.clear()
            self._parsed.clear()
            self._messages.clear()

    # -- listing -----------------------------------------------------------
    def list_messages(self, address: str, folder: str, query: str = "", force: bool = False) -> list[Message]:
        address = address.lower()
        raw = self._scan("inbox" if folder == "inbox" else "sent", force)
        memo = self._parsed.get((address, folder))
        if memo and memo[0] is raw:  # same listing as last time: reuse the parsed, sorted messages
            msgs = memo[1]
        else:
            if folder == "inbox":
                mine = [r for r in raw if address in _recipients(r)]
            else:
                mine = [r for r in raw if addr_of(r.get("from", "")) == address]
            msgs = sorted((_to_message(r, folder) for r in mine), key=lambda m: m.created_at, reverse=True)
            self._parsed[(address, folder)] = (raw, msgs)
        q = query.strip().lower()
        if q:
            msgs = [m for m in msgs if q in m.subject.lower() or q in m.sender.lower() or any(q in t.lower() for t in m.to)]
        return list(msgs)

    # -- single message ----------------------------------------------------
    def get_message(self, address: str, folder: str, email_id: str) -> Message:
        self._require()
        address = address.lower()
        key = (folder, email_id)
        with self._lock:
            hit = self._messages.get(key)
            if hit and hit[0] > time.monotonic():
                self._messages.move_to_end(key)
                raw = hit[1]
            else:
                raw = None
        if raw is not None:  # a message never changes once sent or received; the ownership check still runs
            if not self._owns(raw, address, folder):
                raise NotFound("Message not found")
            return _to_message(raw, folder)
        try:
            if folder == "inbox":
                raw = resend.Emails.Receiving.get(email_id)
            else:
                raw = resend.Emails.get(email_id)
            allowed = self._owns(raw, address, folder)
        except Exception as exc:
            if isinstance(exc, ResendError) and str(getattr(exc, "code", "")) == "404":
                raise NotFound("Message not found") from exc
            raise self._guard(exc) from exc
        if not allowed:
            raise NotFound("Message not found")  # never reveal that it exists for someone else
        if folder != "inbox" and not raw.get("attachments"):
            # The sent-mail record does not carry its attachments; they come from their own endpoint.
            raw = {**raw, "attachments": self._sent_attachments(email_id)}
        with self._lock:
            self._messages[key] = (time.monotonic() + 300, raw)
            while len(self._messages) > 64:
                self._messages.popitem(last=False)
        return _to_message(raw, folder)

    @staticmethod
    def _owns(raw: dict[str, Any], address: str, folder: str) -> bool:
        if folder == "inbox":
            return address in _recipients(raw)
        return addr_of(raw.get("from", "")) == address

    def _sent_attachments(self, email_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        after: str | None = None
        try:
            while len(items) < 200:
                params: dict[str, Any] = {"limit": 100}
                if after:
                    params["after"] = after
                page = resend.Emails.Attachments.list(email_id, params)
                data = page.get("data", []) or []
                items.extend(data)
                if not page.get("has_more") or not data:
                    break
                after = data[-1]["id"]
        except Exception as exc:  # the message itself is still worth showing
            log.info("Could not list attachments of sent mail %s: %s", email_id, exc)
        return items

    def attachment_url(self, address: str, email_id: str, attachment_id: str, folder: str = "inbox") -> str:
        self.get_message(address, folder, email_id)  # ownership check
        try:
            if folder == "inbox":
                details = resend.Emails.Receiving.Attachments.get(email_id, attachment_id)
            else:
                details = resend.Emails.Attachments.get(email_id, attachment_id)
        except Exception as exc:
            raise self._guard(exc) from exc
        return details["download_url"]

    # -- sending -----------------------------------------------------------
    def send(
        self,
        sender: str,
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        attachments: list[tuple[str, bytes]] | None = None,
        in_reply_to: str = "",
        idempotency_key: str = "",
        html_body: str = "",
    ) -> str:
        self._require()
        params: dict[str, Any] = {
            "from": sender,
            "to": to,
            "subject": subject or "(no subject)",
            "text": body,
            "html": html_body
            or ('<div style="white-space:pre-wrap;font-family:Arial,sans-serif;font-size:14px">' + html.escape(body) + "</div>"),
        }
        if cc:
            params["cc"] = cc
        if bcc:
            params["bcc"] = bcc
        if in_reply_to:
            params["headers"] = {"In-Reply-To": in_reply_to, "References": in_reply_to}
        if attachments:
            # base64 text, not a JSON list of integers: that inflated every attachment about five-fold.
            params["attachments"] = [
                {"filename": name, "content": base64.b64encode(content).decode()} for name, content in attachments
            ]
        options: Any = {"idempotency_key": idempotency_key} if idempotency_key else None
        result = self._send_with_retry(params, options)
        self.invalidate()
        return result["id"]

    def _send_with_retry(self, params: dict[str, Any], options: Any) -> Any:
        for attempt in range(3):
            try:
                return resend.Emails.send(params, options)  # type: ignore[arg-type]
            except RateLimitError as exc:
                if attempt == 2:
                    raise self._guard(exc) from exc
                wait = 1.0
                try:
                    wait = min(5.0, float((exc.headers or {}).get("retry-after", 1)))
                except (TypeError, ValueError):
                    pass
                time.sleep(wait)
            except Exception as exc:
                raise self._guard(exc) from exc
        raise MailError("Could not send the message.")  # pragma: no cover

    # -- diagnostics ---------------------------------------------------------
    def domain_report(self) -> dict[str, Any]:
        """Describe the Resend domain for the dashboard. Never raises."""
        report: dict[str, Any] = {
            "state": "off",
            "detail": "No Resend API key yet",
            "records": [],
            "name": self.settings.mail_domain,
        }
        if not self.enabled:
            return report
        try:
            domains = resend.Domains.list().get("data", [])
        except Exception as exc:
            if "restricted" in str(exc).lower():
                report.update(state="ok", detail="API key accepted (it can only send, so the domain cannot be inspected)")
                return report
            log.warning("Resend domain check failed: %s", exc)
            report.update(state="error", detail=explain(exc, self.settings.mail_domain))
            return report
        match = next((d for d in domains if d.get("name", "").lower() == self.settings.mail_domain), None)
        if match is None:
            names = ", ".join(d.get("name", "?") for d in domains) or "none"
            report.update(
                state="warn",
                detail=f"{self.settings.mail_domain} is not in this Resend account (domains there: {names})",
            )
            return report
        status = match.get("status", "unknown")
        report.update(state="ok" if status == "verified" else "warn", detail=f"{match['name']} is {status}")
        try:
            full = resend.Domains.get(match["id"])
            report["records"] = [
                {
                    "record": r.get("record", ""),
                    "type": r.get("type", ""),
                    "name": r.get("name", ""),
                    "value": r.get("value", ""),
                    "status": r.get("status", ""),
                    "priority": r.get("priority"),
                }
                for r in full.get("records", [])
            ]
        except Exception as exc:  # records are a bonus; the status above is what matters
            log.info("Could not load DNS records: %s", exc)
        return report

    def send_test(self, sender: str, to: str) -> str:
        """Send a one-line message so an admin can see the real result of a send."""
        return self.send(sender, [to], "Ark Mail test message", "If you can read this, sending works.\n")
