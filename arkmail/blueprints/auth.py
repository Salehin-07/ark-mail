from __future__ import annotations

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for

from arkmail.extensions import limiter
from arkmail.security import login_required, login_user, safe_next, sanitize_signature
from arkmail.users import MAX_AVATAR, UserError

bp = Blueprint("auth", __name__)


def _login_limit() -> str:
    n = current_app.extensions["settings"].login_attempts_per_minute
    return f"{n} per minute; {n * 6} per hour"


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit(_login_limit, methods=["POST"])
def login():
    if g.get("user"):
        return redirect(url_for("mail.index"))
    if request.method == "POST":
        users = current_app.extensions["users"]
        user = users.authenticate(request.form.get("email", ""), request.form.get("password", ""))
        if user:
            login_user(user)
            return redirect(safe_next(request.args.get("next")))
        flash("Wrong email or password.", "error")
        return render_template("login.html", email=request.form.get("email", "")), 401
    return render_template("login.html", email="")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    users = current_app.extensions["users"]
    settings = current_app.extensions["settings"]
    if request.method == "POST":
        action = request.form.get("action")
        if action == "avatar":
            try:
                upload = request.files.get("avatar_file")
                if not request.form.get("avatar_data") and not (upload and upload.filename):
                    raise UserError("Choose a picture first")
                users.set_avatar(
                    g.user.email,
                    request.form.get("avatar_data", ""),
                    raw=upload.read(MAX_AVATAR + 1) if upload and upload.filename else b"",
                    content_type=(upload.mimetype if upload else ""),
                )
            except UserError as exc:
                flash(str(exc), "error")
            else:
                return redirect(url_for("auth.account"))
        elif action == "avatar_remove":
            users.clear_avatar(g.user.email)
            return redirect(url_for("auth.account"))
        elif action == "mail_avatar":
            users.set_mail_avatar(g.user.email, request.form.get("mail_avatar") == "1")
            return redirect(url_for("auth.account"))
        elif action == "signature":
            try:
                users.set_signature(g.user.email, request.form.get("signature", ""), request.form.get("signature_html") == "1")
            except UserError as exc:
                flash(str(exc), "error")
            else:
                return redirect(url_for("auth.account"))
        elif not users.authenticate(g.user.email, request.form.get("current", "")):
            flash("Current password is incorrect.", "error")
        elif request.form.get("new") != request.form.get("confirm"):
            flash("New passwords do not match.", "error")
        else:
            try:
                users.set_password(g.user.email, request.form.get("new", ""))
            except UserError as exc:
                flash(str(exc), "error")
            else:
                login_user(users.get(g.user.email))
                flash("Saved", "saved")
                return redirect(url_for("auth.account"))
    return render_template(
        "account.html",
        min_length=max(8, settings.min_password_length),
        default_signature=settings.signature,
        sig_preview=sanitize_signature(g.user.signature) if g.user.signature_html else "",
        max_avatar_kb=MAX_AVATAR // 1000,
    )
