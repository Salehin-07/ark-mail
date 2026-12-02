from __future__ import annotations

import hashlib
import math
from email.utils import formataddr, parseaddr

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from arkmail.extensions import limiter, user_or_ip
from arkmail.mail import MailError, NotFound, addr_of, split_addresses
from arkmail.security import login_required, sanitize_html

bp = Blueprint("mail", __name__)
FOLDERS = {"inbox": "Inbox", "sent": "Sent"}
_FRAME_HEAD = (
    "<base target=_blank><style>html{color-scheme:light}"
    "body{margin:0;font:14px/1.5 Arial,Helvetica,sans-serif;color:#202124;overflow-wrap:anywhere}"
    "img{max-width:100%;height:auto}table{max-width:100%}a{color:#1a73e8}</style>"
)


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
    show_images = request.args.get("images") == "1"
    g.allow_remote_images = show_images
    try:
        msg = _svc().get_message(g.user.email, name, email_id)
    except NotFound:
        abort(404)
    except MailError as exc:
        flash(str(exc), "error")
        return redirect(url_for("mail.folder", name=name))
    body_html = sanitize_html(msg.html) if msg.html else ""
    doc = _FRAME_HEAD + body_html if body_html else ""
    return render_template(
        "mail/view.html",
        folder=name,
        title=FOLDERS[name],
        msg=msg,
        doc=doc,
        has_images=bool(body_html) and "<img" in body_html,
        show_images=show_images,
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
    sig = _settings().signature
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
        if sig and not ref:
            form["body"] = (form["body"] + "\n\n-- \n" + sig) if form["body"] else "\n\n-- \n" + sig
        return render_template("mail/compose.html", form=form)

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
        return render_template("mail/compose.html", form=form), 400
    try:
        _svc().send(
            sender=formataddr((g.user.name, g.user.email)),
            to=to,
            cc=cc,
            bcc=bcc,
            subject=form["subject"],
            body=form["body"],
            attachments=files,
            in_reply_to=form["in_reply_to"],
            idempotency_key=hashlib.sha256(f"{g.user.email}:{form['token']}".encode()).hexdigest(),
        )
    except MailError as exc:
        flash(str(exc), "error")
        return render_template("mail/compose.html", form=form), 502
    return redirect(url_for("mail.folder", name="sent"))
