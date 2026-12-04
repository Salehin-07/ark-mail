from __future__ import annotations

import hashlib
import html as _html
import math
import re
from email.utils import formataddr, parseaddr

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from markupsafe import Markup

from arkmail.extensions import limiter, user_or_ip
from arkmail.mail import MailError, NotFound, addr_of, split_addresses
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
)
# A frame that says "light" gets an opaque white canvas in a dark browser. Plain mail says "light dark" instead,
# so it stays transparent and takes the app's colours; designed mail keeps its own light canvas.
_SIMPLE_CSS = "html{color-scheme:light dark}@media (prefers-color-scheme:dark){html{color:#e8eaed}a{color:#8ab4f8}}"
_DESIGNED_CSS = "html{color-scheme:light}"
_FRAME_META = (
    '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><base target="_blank">'
    "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src https: data: 'self'; "
    "style-src 'unsafe-inline'\">"
)
_URL = re.compile(r"(https?://[^\s<>\"']+|www\.[^\s<>\"']+)", re.I)
_CID = re.compile(r"""(src\s*=\s*["']?)cid:([^"'\s>]+)""", re.I)
_HTTP_IMG = re.compile(r"""(<(?:img|td|th|table)\b[^>]*?\b(?:src|background)=")http://""", re.I)


_DESIGNED = re.compile(r"<(?:table|style|img|center|font|td|th|hr)\b|bgcolor|background", re.I)


def is_simple(raw_html: str) -> bool:
    """Plain, hand-typed mail (what Gmail/Outlook send for a short note): no tables, images or colours, so it
    can blend into the app's own theme instead of sitting in a white box."""
    return not _DESIGNED.search(raw_html or "")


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
        return f"{m.group(1)}{quote}{url_for('mail.attachment', email_id=msg.id, attachment_id=aid)}{quote}"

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
        body_html = _HTTP_IMG.sub(r"\1https://", sanitize_html(raw)).strip()
        if body_html:
            simple = is_simple(msg.html)
            doc = build_frame(body_html, msg.html, simple)
    files = [a for a in msg.attachments if a.get("id") not in used]
    return render_template(
        "mail/view.html",
        folder=name,
        title=FOLDERS[name],
        msg=msg,
        doc=doc,
        simple=simple,
        files=files,
    )


@bp.get("/mail/inbox/<email_id>/attachments/<attachment_id>")
@login_required
def attachment(email_id: str, attachment_id: str):
    try:
        url = _svc().attachment_url(g.user.email, email_id, attachment_id)
    except NotFound:
        abort(404)
    except MailError as exc:
        flash(str(exc), "error")
        return redirect(url_for("mail.view", name="inbox", email_id=email_id))
    return redirect(url)


_QUOTE_START = re.compile(r"(?m)^(?:On .{1,200} wrote:|-{5,} Forwarded message -{5,})[ \t]*$")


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
    """Text and HTML versions of the message with the HTML signature placed above any quoted reply/forward."""
    m = _QUOTE_START.search(body)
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
    parts.append(f'<div style="margin:0 0 16px">{sig_html}</div>')
    if quoted:
        parts.append(f'<div style="{pre}">{_html.escape(quoted.strip(chr(10)))}</div>')
    parts.append("</div>")
    return text, "".join(parts)


def _quote(msg) -> str:
    when = msg.created_at[:16].replace("T", " ")
    quoted = "\n".join("> " + line for line in (msg.text or "").splitlines())
    return f"\n\nOn {when} UTC, {msg.sender} wrote:\n{quoted}"


def _blank_form() -> dict[str, str]:
    import secrets

    return {"to": "", "cc": "", "bcc": "", "subject": "", "body": "", "in_reply_to": "", "token": secrets.token_hex(16)}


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
            if mode == "forward":
                form["subject"] = subject if subject.lower().startswith("fwd:") else f"Fwd: {subject}"
                form["body"] = (
                    f"\n\n---------- Forwarded message ----------\nFrom: {src.sender}\nSubject: {subject}\n\n{src.text}"
                )
            else:
                form["subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
                form["to"] = (src.reply_to[0] if src.reply_to else src.sender) if src_folder == "inbox" else ", ".join(src.to)
                if mode == "replyall" and src_folder == "inbox":
                    form["cc"] = ", ".join(a for a in src.to + src.cc if addr_of(a) != g.user.email)
                form["body"] = _quote(src)
                form["in_reply_to"] = src.message_id
        else:  # also the target of mailto: links and the installed app's Share action
            form["to"] = request.args.get("to", "")[:500]
            form["subject"] = request.args.get("subject", "")[:300]
            form["body"] = request.args.get("body", "")[:5000]
        if sig:
            block = "\n\n-- \n" + sig
            if ref:  # replies and forwards: signature above the quoted text
                form["body"] = block + form["body"]
            else:
                form["body"] = (form["body"] + block) if form["body"] else block
        return render_template("mail/compose.html", form=form, sig_html=sig_html, use_sig=True)

    use_sig = bool(sig_html) and request.form.get("sig") == "1"
    for key in form:
        value = request.form.get(key, "")
        form[key] = value if key == "body" else value.strip()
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
    text_body, html_body = _with_html_signature(form["body"], sig_html) if use_sig else (form["body"], "")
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
