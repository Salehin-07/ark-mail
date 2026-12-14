from __future__ import annotations

import hashlib
import html as _html
import math
import re
from email.utils import formataddr, parseaddr
from html.parser import HTMLParser

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from markupsafe import Markup

from arkmail.extensions import limiter, user_or_ip
from arkmail.mail import MailError, NotFound, addr_of, split_addresses
from arkmail.quoting import QUOTE_START, fold_quotes, quote_html, split_reply, upgrade_old
from arkmail.security import body_attrs, html_to_text, login_required, sanitize_html, sanitize_signature

bp = Blueprint("mail", __name__)
FOLDERS = {"inbox": "Inbox", "sent": "Sent"}
_FRAME_CSS = (
    "html{-webkit-text-size-adjust:100%;overflow:hidden}"
    "body{margin:0;padding:0;font:14px/1.5 -apple-system,'Segoe UI',Roboto,Arial,Helvetica,sans-serif;color:#202124;"
    "background:#fff;overflow-wrap:anywhere;word-break:normal}"
    "#ark-wrap{display:block;width:100%;box-sizing:border-box}"
    "img{max-width:100%;height:auto;border:0}table{max-width:100%}pre{white-space:pre-wrap}"
    "a{color:#1a73e8}blockquote{margin:8px 0 8px 4px;padding-left:12px;border-left:3px solid #8884}"
    "html,body{height:auto!important;min-height:0!important}"
    "body.simple{background:transparent;color:inherit;font-size:16px;line-height:1.6}"
    ".ark-fold>summary{list-style:none;display:inline-block;cursor:pointer;margin:8px 0;padding:0 10px;"
    "border:1px solid #8886;border-radius:9px;font:700 12px/18px Arial,sans-serif;letter-spacing:1px}"
    ".ark-fold>summary::-webkit-details-marker{display:none}"
)
# A frame that says "light" gets an opaque white canvas in a dark browser. Plain mail says "light dark" instead,
# so it stays transparent and takes the app's colours; designed mail keeps its own light canvas.
_SIMPLE_CSS = (
    "html{color-scheme:light dark}@media (prefers-color-scheme:dark){html{color:#e8eaed}a{color:#8ab4f8}"
    "body.simple *:not(a){color:inherit!important;background:transparent!important}}"
)
_DESIGNED_CSS = "html{color-scheme:light}"
_FRAME_META = (
    '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><base target="_blank">'
    "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src https: data: 'self'; "
    "style-src 'unsafe-inline'\">"
)
_URL = re.compile(r"(https?://[^\s<>\"']+|www\.[^\s<>\"']+)", re.I)
_CID = re.compile(r"""(src\s*=\s*["']?)cid:([^"'\s>]+)""", re.I)
_HTTP_IMG = re.compile(r"""(<(?:img|td|th|table)\b[^>]*?\b(?:src|background)=")http://""", re.I)


# What marks a message as a designed newsletter rather than a hand-typed note: layout tables, background
# colours/images, or pictures loaded from the web. <style>, <font>, <center> and <hr> are not enough (Outlook, Apple
# Mail and others add them to ordinary mail), and neither are attached pictures (cid:/data:) or 1-pixel trackers.
_DESIGNED = re.compile(r"<(?:table|td|th)\b|bgcolor|background", re.I)
_IMG = re.compile(r"<img\b[^>]*>", re.I)
_IMG_SRC = re.compile(r"""\bsrc\s*=\s*["']?\s*(?:https?:)?//""", re.I)
_TINY = re.compile(r"""\b(?:width|height)\s*[=:]\s*["']?\s*[01](?:px)?\b""", re.I)


def _has_web_picture(raw_html: str) -> bool:
    return any(_IMG_SRC.search(tag) and not _TINY.search(tag) for tag in _IMG.findall(raw_html))


_SIG_MARK = re.compile(r"gmail_signature|moz-signature|ark-sig|outlooksignature|^signature$|^x_signature$", re.I)
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


class _WithoutSignature(HTMLParser):
    """Keeps the markup of a message except for signature blocks (our own, Gmail's, Thunderbird's, Outlook's)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self._skip = ""  # tag name of the signature block being skipped
        self._depth = 0

    def _is_signature(self, tag: str, attrs) -> bool:
        a = {k: (v or "") for k, v in attrs}
        if _SIG_MARK.search(a.get("class", "")) or _SIG_MARK.search(a.get("id", "")):
            return True
        # mail sent by Ark Mail before 1.0.4 marked its signature only by this exact style
        return tag == "div" and a.get("style", "").replace(" ", "") == "margin:0016px"

    def handle_starttag(self, tag, attrs):
        if self._skip:
            if tag == self._skip and tag not in _VOID:
                self._depth += 1
            return
        if self._is_signature(tag, attrs) and tag not in _VOID:
            self._skip, self._depth = tag, 1
            return
        self.out.append(self.get_starttag_text() or "")

    def handle_startendtag(self, tag, attrs):
        if not self._skip:
            self.out.append(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        if self._skip:
            if tag == self._skip:
                self._depth -= 1
                if self._depth == 0:
                    self._skip = ""
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def without_signature(raw_html: str) -> str:
    parser = _WithoutSignature()
    try:
        parser.feed(raw_html or "")
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup: judge the whole message instead
        return raw_html or ""
    return "".join(parser.out)


def is_simple(raw_html: str) -> bool:
    """Plain, hand-typed mail (what Gmail/Outlook send for a short note): no tables, images or colours, so it
    can blend into the app's own theme instead of sitting in a white box. A signature (logo, table, colours)
    does not make a note "designed"."""
    body = without_signature(raw_html)
    return not (_DESIGNED.search(body) or _has_web_picture(body))


def build_frame(body_html: str, raw_html: str, simple: bool = False) -> str:
    """The full document shown inside the sandboxed iframe."""
    style = _html.escape(body_attrs(raw_html), quote=True)
    return (
        f"<!doctype html><html><head>{_FRAME_META}<style>{_FRAME_CSS}{_SIMPLE_CSS if simple else _DESIGNED_CSS}</style></head>"
        f'<body class="{"simple" if simple else ""}" style="{style}"><div id="ark-wrap">{body_html}</div></body></html>'
    )


def _inline_images(raw: str, msg) -> tuple[str, set[str]]:
    """Point cid: images at the message's attachments so inline pictures display."""
    by_cid = {(a.get("content_id") or "").strip("<> "): a.get("id") for a in msg.attachments if a.get("content_id")}
    used: set[str] = set()

    def swap(m):
        aid = by_cid.get(m.group(2).strip("<> "))
        if not aid:
            return m.group(0)
        used.add(aid)
        quote = '"' if not m.group(1).endswith(("'", '"')) else ""
        return f"{m.group(1)}{quote}{url_for('mail.attachment', name=msg.folder, email_id=msg.id, attachment_id=aid)}{quote}"

    return _CID.sub(swap, raw), used


@bp.app_template_filter("linkify")
def linkify(text: str) -> Markup:
    """Plain-text mail: escape everything, make links clickable, dim the quoted reply lines."""

    def link(m):
        url = m.group(0)
        trail = ""
        while url and url[-1] in ".,;:!?)]}'\"":
            trail = url[-1] + trail
            url = url[:-1]
        href = url if url.lower().startswith("http") else "https://" + url
        return f'<a href="{_html.escape(href, quote=True)}" target="_blank" rel="noopener noreferrer nofollow">{_html.escape(url)}</a>{_html.escape(trail)}'

    out = []
    for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        pieces, last = [], 0
        for m in _URL.finditer(line):
            pieces.append(_html.escape(line[last : m.start()]))
            pieces.append(link(m))
            last = m.end()
        pieces.append(_html.escape(line[last:]))
        html_line = "".join(pieces)
        out.append(f'<span class="q">{html_line}</span>' if line.lstrip().startswith(">") else html_line)
    return Markup("\n".join(out))  # noqa: S704 - every fragment above is escaped


def _svc():
    return current_app.extensions["mail"]


def _settings():
    return current_app.extensions["settings"]


def _folder(name: str) -> str:
    if name not in FOLDERS:
        abort(404)
    return name


def _send_minute() -> str:
    return f"{_settings().send_per_minute} per minute"


def _send_day() -> str:
    return f"{_settings().send_per_day} per day"


@bp.get("/")
@login_required
def index():
    return redirect(url_for("mail.folder", name="inbox"))


@bp.get("/mail/<name>")
@login_required
def folder(name: str):
    name = _folder(name)
    size = _settings().page_size
    q = request.args.get("q", "")[:200]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    messages, error = [], None
    try:
        messages = _svc().list_messages(g.user.email, name, q, force=bool(request.args.get("refresh")))
    except MailError as exc:
        error = str(exc)
    pages = max(1, math.ceil(len(messages) / size))
    page = min(page, pages)
    shown = messages[(page - 1) * size : page * size]
    return render_template(
        "mail/folder.html",
        folder=name,
        title=FOLDERS[name],
        messages=shown,
        total=len(messages),
        start=(page - 1) * size + 1,
        end=(page - 1) * size + len(shown),
        page=page,
        pages=pages,
        q=q,
        error=error,
    )


@bp.get("/mail/<name>/<email_id>")
@login_required
def view(name: str, email_id: str):
    name = _folder(name)
    try:
        msg = _svc().get_message(g.user.email, name, email_id)
    except NotFound:
        abort(404)
    except MailError as exc:
        flash(str(exc), "error")
        return redirect(url_for("mail.folder", name=name))
    doc, used, simple = "", set(), False
    if msg.html.strip():
        raw, used = _inline_images(msg.html, msg)
        body_html = _HTTP_IMG.sub(r"\1https://", sanitize_html(upgrade_old(raw))).strip()
        if body_html:
            simple = is_simple(msg.html)
            doc = build_frame(fold_quotes(body_html), msg.html, simple)
    text, quoted = split_reply((msg.text or "").replace("\r\n", "\n"))
    files = [a for a in msg.attachments if a.get("id") not in used]
    return render_template(
        "mail/view.html",
        folder=name,
        title=FOLDERS[name],
        msg=msg,
        doc=doc,
        text=text,
        quoted=quoted,
        simple=simple,
        files=files,
    )


@bp.get("/mail/<name>/<email_id>/attachments/<attachment_id>")
@login_required
def attachment(name: str, email_id: str, attachment_id: str):
    name = _folder(name)
    try:
        url = _svc().attachment_url(g.user.email, email_id, attachment_id, name)
    except NotFound:
        abort(404)
    except MailError as exc:
        flash(str(exc), "error")
        return redirect(url_for("mail.view", name=name, email_id=email_id))
    return redirect(url)


def _signature() -> tuple[str, str]:
    """(plain-text signature to type into the body, sanitised HTML signature to add when sending); one is empty."""
    if g.user.signature:
        raw, is_html = g.user.signature, g.user.signature_html
    else:
        raw, is_html = (_settings().signature or ""), bool(_settings().signature_html)
    raw = raw.strip("\n")
    if is_html:
        return "", sanitize_signature(raw)
    return raw, ""


def _with_html_signature(body: str, sig_html: str) -> tuple[str, str]:
    """Text and HTML versions of the message with the HTML signature placed above any quoted
    reply/forward."""
    m = QUOTE_START.search(body)
    mine, quoted = (body[: m.start()], body[m.start() :]) if m else (body, "")
    sig_text = html_to_text(sig_html)
    text = mine.rstrip()
    if sig_text:
        text += ("\n\n" if text else "") + "-- \n" + sig_text
    if quoted:
        text += "\n\n" + quoted.strip("\n")
    pre = "white-space:pre-wrap;margin:0 0 16px"
    parts = ['<div style="font-family:Arial,sans-serif;font-size:14px">']
    if mine.strip():
        parts.append(f'<div style="{pre}">{_html.escape(mine.rstrip())}</div>')
    parts.append(f'<div class="ark-sig" style="margin:0 0 16px">{sig_html}</div>')
    if quoted:
        parts.append(quote_html(quoted))
    parts.append("</div>")
    return text, "".join(parts)


def _text_of(msg) -> str:
    """The message as plain text; HTML-only mail has no text part, so make one."""
    return (msg.text or "").strip("\r\n") or html_to_text(sanitize_html(msg.html or "")).strip()


def _quote(msg) -> str:
    when = msg.created_at[:16].replace("T", " ")
    quoted = "\n".join("> " + line for line in _text_of(msg).splitlines())
    return f"\n\nOn {when} UTC, {msg.sender} wrote:\n{quoted}"


def _blank_form() -> dict[str, str]:
    import secrets

    return {
        "to": "",
        "cc": "",
        "bcc": "",
        "subject": "",
        "body": "",
        "in_reply_to": "",
        "quote": "",
        "mode": "",
        "token": secrets.token_hex(16),
    }


@bp.route("/compose", methods=["GET", "POST"])
@login_required
@limiter.limit(_send_minute, methods=["POST"], key_func=user_or_ip)
@limiter.limit(_send_day, methods=["POST"], key_func=user_or_ip)
def compose():
    form = _blank_form()
    sig, sig_html = _signature()
    if request.method == "GET":
        ref, mode = request.args.get("ref"), request.args.get("mode", "reply")
        if ref:
            src_folder = _folder(request.args.get("folder", "inbox"))
            try:
                src = _svc().get_message(g.user.email, src_folder, ref)
            except (NotFound, MailError):
                abort(404)
            subject = src.subject
            mode = mode if mode in ("reply", "replyall", "forward") else "reply"
            form["mode"] = mode
            if mode == "forward":
                form["subject"] = subject if subject.lower().startswith("fwd:") else f"Fwd: {subject}"
                form["quote"] = (
                    f"---------- Forwarded message ----------\nFrom: {src.sender}\nSubject: {subject}\n\n{_text_of(src)}"
                )
            else:
                form["subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
                form["to"] = (src.reply_to[0] if src.reply_to else src.sender) if src_folder == "inbox" else ", ".join(src.to)
                if mode == "replyall" and src_folder == "inbox":
                    seen = {g.user.email} | {addr_of(a) for a in split_addresses(form["to"])}
                    others = []
                    for a in src.to + src.cc:
                        if addr_of(a) not in seen:
                            seen.add(addr_of(a))
                            others.append(a)
                    form["cc"] = ", ".join(others)
                form["quote"] = _quote(src).lstrip("\n")
                form["in_reply_to"] = src.message_id
        else:  # also the target of mailto: links and the installed app's Share action
            form["to"] = request.args.get("to", "")[:500]
            form["subject"] = request.args.get("subject", "")[:300]
            form["body"] = request.args.get("body", "")[:5000]
        if sig:
            block = "\n\n-- \n" + sig
            if ref:  # leave room to type above the signature; the quote has its own field
                form["body"] = block
            else:
                form["body"] = (form["body"] + block) if form["body"] else block
        inline = bool(ref) and request.args.get("partial") == "1"
        template = "mail/_compose_form.html" if inline else "mail/compose.html"
        return render_template(template, form=form, sig_html=sig_html, use_sig=True, inline=inline)

    use_sig = bool(sig_html) and request.form.get("sig") == "1"
    for key in form:
        value = request.form.get(key, "")
        # browsers submit CRLF line ends
        form[key] = value.replace("\r\n", "\n") if key in ("body", "quote") else value.strip()
    form["token"] = form["token"] or _blank_form()["token"]
    to, cc, bcc = split_addresses(form["to"]), split_addresses(form["cc"]), split_addresses(form["bcc"])
    problems = []
    if not to:
        problems.append("Add at least one recipient.")
    for a in to + cc + bcc:
        addr = parseaddr(a)[1]
        if "@" not in addr or "." not in addr.split("@")[-1]:
            problems.append(f"'{a}' is not a valid address.")
            break
    if len(to) + len(cc) + len(bcc) > 50:
        problems.append("Too many recipients (max 50).")
    limit_mb = _settings().max_attachment_mb
    files, total = [], 0
    for f in request.files.getlist("attachments"):
        if not f.filename:
            continue
        data = f.read()
        total += len(data)
        files.append((f.filename.replace("/", "_").replace("\\", "_")[:150], data))
    if total > limit_mb * 1024 * 1024:
        problems.append(f"Attachments exceed {limit_mb} MB.")
    if problems:
        for p in problems:
            flash(p, "error")
        return render_template("mail/compose.html", form=form, sig_html=sig_html, use_sig=use_sig), 400
    mine, quoted = form["body"], form["quote"].strip("\n")
    if not quoted.strip():  # a quote typed or pasted into the message itself
        mine, quoted = split_reply(mine)
    full = mine.rstrip() + "\n\n" + quoted if quoted else mine
    if use_sig:
        text_body, html_body = _with_html_signature(full, sig_html)
    elif quoted:
        text_body = full
        html_body = (
            '<div style="font-family:Arial,sans-serif;font-size:14px">'
            f'<div style="white-space:pre-wrap">{_html.escape(mine.rstrip())}</div><br>{quote_html(quoted)}</div>'
        )
    else:
        text_body, html_body = full, ""
    try:
        _svc().send(
            sender=formataddr((g.user.name, g.user.email)),
            to=to,
            cc=cc,
            bcc=bcc,
            subject=form["subject"],
            body=text_body,
            html_body=html_body,
            attachments=files,
            in_reply_to=form["in_reply_to"],
            idempotency_key=hashlib.sha256(f"{g.user.email}:{form['token']}".encode()).hexdigest(),
        )
    except MailError as exc:
        flash(str(exc), "error")
        return render_template("mail/compose.html", form=form, sig_html=sig_html, use_sig=use_sig), 502
    return redirect(url_for("mail.folder", name="sent"))
