"""The dashboard: every option, accounts, storage and diagnostics."""

from __future__ import annotations

import json
import platform
import secrets
import time
from typing import Any

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for

from arkmail import logbuffer
from arkmail.app import STARTED
from arkmail.blueprints.mcp import public_base
from arkmail.config import ConfigError
from arkmail.connections import SCOPES, ConnectionError_, normalize_scopes
from arkmail.security import admin_required
from arkmail.settings import BY_KEY, FIELDS, GROUPS, Settings, SettingsError, cast
from arkmail.state import StateStore
from arkmail.storage import StorageError, location_of
from arkmail.storage.build import build_storage
from arkmail.users import UserError
from arkmail.version import __version__

bp = Blueprint("admin", __name__, url_prefix="/admin")

NAV = (
    ("admin.overview", "Overview"),
    ("admin.users", "Accounts"),
    ("admin.mail", "Mail"),
    ("admin.settings", "General"),
    ("admin.security", "Security"),
    ("admin.connections", "Connections"),
    ("admin.keepalive", "Keep-alive"),
    ("admin.storage", "Storage"),
    ("admin.system", "System"),
)


def _ext(name: str):
    return current_app.extensions[name]


def _render(template: str, **ctx: Any):
    return render_template(template, nav=NAV, **ctx)


def _form_values(group: str) -> dict[str, str]:
    return {f.key: request.form.getlist(f.key)[-1] for f in FIELDS if f.group == group and f.key in request.form}


def _after_save(changed: set[str]):
    """Apply live changes; returns a redirect if the current session no longer exists (domain rename)."""
    users = _ext("users")
    if changed & {"mail_domain"}:
        users.ensure_domain()
        if users.get(g.user.email) is None:
            session.clear()
            return redirect(url_for("auth.login"))
    _ext("apply_runtime")()
    return None


def _save_group(group: str, endpoint: str, template: str, **extra: Any):
    """Shared GET/POST handler for a settings page."""
    settings: Settings = _ext("settings")
    errors: dict[str, str] = {}
    saved = False
    if request.method == "POST":
        try:
            changed = settings.update(
                _form_values(group), reset=set(request.form.getlist("reset")), clear=set(request.form.getlist("clear"))
            )
        except SettingsError as exc:
            errors = exc.errors
        except StorageError as exc:  # the write failed: nothing was applied
            errors = {"_": f"Could not save: {exc}"}
        else:
            redirect_to = _after_save(changed)
            if redirect_to:
                return redirect_to
            flash("Saved", "saved")
            return redirect(url_for(endpoint))
    return _render(
        template,
        group=group,
        title=GROUPS[group],
        rows=settings.view(group, errors, _form_values(group) if errors else None),
        errors=errors,
        saved=saved,
        endpoint=endpoint,
        **extra,
    )


# -- overview ---------------------------------------------------------------------------------------
def _checklist() -> list[dict[str, str]]:
    s: Settings = _ext("settings")
    env = _ext("env")
    items: list[dict[str, str]] = []

    def add(level: str, text: str, link: str = "", label: str = "") -> None:
        items.append({"level": level, "text": text, "link": link, "label": label})

    if g.user.default_password:
        add("error", "The admin account still uses the default password.", url_for("auth.account"), "Change it")
    if not s.resend_api_key:
        add("warn", "Mail is not connected: add your Resend API key.", url_for("admin.mail"), "Open Mail")
    domain = s.mail_domain
    if domain == "localhost" or domain.endswith((".onrender.com", ".local", ".internal")):
        add("warn", f"The mail domain is {domain}. Set the domain you verified in Resend.", url_for("admin.mail"), "Set domain")
    backend = s.storage_backend
    if backend == "file" and (env.get("RENDER") or env.get("RENDER_EXTERNAL_URL")):
        add(
            "warn",
            "Accounts and settings are stored on this server's disk, which is wiped on every redeploy.",
            url_for("admin.storage"),
            "Use GitHub",
        )
    if backend == "github":
        base = getattr(_ext("storage"), "inner", _ext("storage"))
        encrypting = bool(getattr(_ext("storage"), "last_encrypted", False))
        if getattr(base, "private", None) is False and not encrypting:
            add(
                "error",
                "The data repository is public and the data is not encrypted: anyone can read the accounts and the Resend key. "
                "Make the repo private, or set STORAGE_PASSPHRASE in your host's environment.",
                url_for("admin.storage"),
                "Storage",
            )
        if not env.get("GITHUB_STORAGE_REPO") or not env.get("GITHUB_STORAGE_TOKEN"):
            add(
                "warn",
                "The GitHub connection is saved only on this server. Also set GITHUB_STORAGE_REPO and GITHUB_STORAGE_TOKEN in your host's environment so a redeploy finds your data.",
                url_for("admin.storage"),
                "See values",
            )
    if s.keepalive_enabled and not s.keepalive_url:
        add("warn", "Keep-alive is on but no public URL is set.", url_for("admin.keepalive"), "Set URL")
    return items


@bp.get("/")
@admin_required
def overview():
    users = _ext("users").all()
    return _render(
        "admin/overview.html",
        title="Overview",
        checklist=_checklist(),
        user_count=len(users),
        admins=sum(1 for u in users if u.is_admin),
        version=__version__,
        uptime=int(time.time() - STARTED),
        storage_desc=_ext("storage").description,
        mail_enabled=_ext("mail").enabled,
    )


# -- accounts ---------------------------------------------------------------------------------------
@bp.get("/users")
@admin_required
def users():
    return _render(
        "admin/users.html",
        title="Accounts",
        users=_ext("users").all(),
        admin_count=_ext("users").admin_count(),
        min_length=max(8, _ext("settings").min_password_length),
    )


@bp.post("/users")
@admin_required
def create_user():
    local = request.form.get("local", "").strip().lower().split("@")[0]
    store = _ext("users")
    role = "admin" if request.form.get("admin") == "1" else "user"
    try:
        store.create(f"{local}@{store.domain}", request.form.get("password", ""), role)
    except (UserError, StorageError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.users"))


def _target(email: str):
    target = _ext("users").get(email)
    if target is None:
        raise UserError("No such user")
    return target


@bp.post("/users/<path:email>/password")
@admin_required
def reset_password(email: str):
    try:
        target = _target(email)
        if target.root and not g.user.root:
            raise UserError("Only the root account can change the root password")
        _ext("users").set_password(email, request.form.get("password", ""))
        if target.email == g.user.email:
            return redirect(url_for("auth.login"))
    except (UserError, StorageError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.users"))


@bp.post("/users/<path:email>/role")
@admin_required
def change_role(email: str):
    try:
        _ext("users").set_role(email, "admin" if request.form.get("role") == "admin" else "user")
        if email.lower() == g.user.email:
            return redirect(url_for("auth.login"))
    except (UserError, StorageError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.users"))


@bp.post("/users/<path:email>/delete")
@admin_required
def delete_user(email: str):
    try:
        _ext("users").delete(email)
    except (UserError, StorageError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin.users"))
    if email.strip().lower() == g.user.email:  # deleted yourself: the session is gone
        session.clear()
        return redirect(url_for("auth.login"))
    return redirect(url_for("admin.users"))


# -- connections (MCP) ------------------------------------------------------------------------------
def _connections_page(new_token: str = "", new_label: str = "", status: int = 200):
    conns = _ext("connections")
    last = conns.last_used

    def used(prefix: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for r in rows:
            ts = last.get(f"{prefix}:{r['id']}")
            r["last_used"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts)) if ts else ""
        return rows

    base = public_base()
    return _render(
        "admin/connections.html",
        title="Connections",
        enabled=bool(_ext("settings").mcp_enabled),
        mcp_url=f"{base}/mcp",
        tokens=used("token", conns.tokens()),
        grants=used("grant", conns.grants()),
        mailboxes=_ext("users").all(),
        scopes=SCOPES,
        new_token=new_token,
        new_label=new_label,
    ), status


@bp.get("/connections")
@admin_required
def connections():
    return _connections_page()


@bp.post("/connections/tokens")
@admin_required
def create_token():
    try:
        _, token = _ext("connections").create_token(
            g.user.email,
            request.form.get("label", ""),
            request.form.get("mailbox", g.user.email),
            normalize_scopes(request.form.getlist("scope")),
        )
    except (ConnectionError_, StorageError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin.connections"))
    return _connections_page(token, request.form.get("label", "").strip()[:60] or "Unnamed")


@bp.post("/connections/tokens/<tid>/revoke")
@admin_required
def revoke_token(tid: str):
    try:
        _ext("connections").revoke_token(tid)
    except StorageError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.connections"))


@bp.post("/connections/grants/<gid>/revoke")
@admin_required
def revoke_grant(gid: str):
    try:
        _ext("connections").revoke_grant(gid)
    except StorageError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.connections"))


# -- settings pages ---------------------------------------------------------------------------------
@bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    return _save_group("general", "admin.settings", "admin/settings.html")


@bp.route("/security", methods=["GET", "POST"])
@admin_required
def security():
    return _save_group("security", "admin.security", "admin/settings.html")


@bp.route("/keepalive", methods=["GET", "POST"])
@admin_required
def keepalive():
    return _save_group("keepalive", "admin.keepalive", "admin/settings.html", keepalive=_ext("keepalive"))


@bp.post("/keepalive/ping")
@admin_required
def keepalive_ping():
    flash(_ext("keepalive").ping_now(), "saved")
    return redirect(url_for("admin.keepalive"))


# -- mail -------------------------------------------------------------------------------------------
@bp.route("/mail", methods=["GET", "POST"])
@admin_required
def mail():
    report = _ext("mail").domain_report() if request.method == "GET" and request.args.get("check") != "0" else None
    return _save_group("mail", "admin.mail", "admin/mail.html", report=report)


@bp.post("/mail/test")
@admin_required
def mail_test():
    to = request.form.get("to", "").strip() or g.user.email
    from email.utils import formataddr

    from arkmail.mail import MailError

    try:
        _ext("mail").send_test(formataddr((g.user.name, g.user.email)), to)
    except MailError as exc:
        flash(f"Test failed: {exc}", "error")
    else:
        flash(f"Test message sent to {to}", "saved")
    return redirect(url_for("admin.mail"))


# -- storage ----------------------------------------------------------------------------------------
STORAGE_KEYS = ("storage_backend", "github_repo", "github_token", "github_branch", "github_path")


def _candidate() -> tuple[dict[str, Any], dict[str, str]]:
    """The submitted storage form merged over what is in effect (blank secrets keep their value)."""
    settings: Settings = _ext("settings")
    out: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for key in STORAGE_KEYS:
        f = BY_KEY[key]
        raw = request.form.get(key)
        if key in request.form.getlist("clear"):
            raw = ""
        elif raw is None or (f.kind == "secret" and raw.strip() == ""):
            out[key] = settings.get(key)
            continue
        try:
            out[key] = cast(f, raw)
        except ValueError as exc:
            errors[key] = str(exc)
    return out, errors


def _try_build(c: dict[str, Any]):
    storage = build_storage(
        backend=c["storage_backend"],
        data_dir=_ext("settings").data_dir,
        repo=c["github_repo"],
        token=c["github_token"],
        branch=c["github_branch"],
        path=c["github_path"],
        passphrase=_ext("env").get("STORAGE_PASSPHRASE", ""),
        encrypt=lambda: _ext("settings").storage_encrypt,
    )
    blob = storage.read()
    if blob:
        StateStore._migrate(json.loads(blob))  # raises if it is not our document
    return storage, bool(blob)


@bp.route("/storage", methods=["GET", "POST"])
@admin_required
def storage():
    settings: Settings = _ext("settings")
    env = _ext("env")
    errors: dict[str, str] = {}
    choice = False
    if request.method == "POST":
        cand, errors = _candidate()
        if not errors:
            try:
                new_storage, has_data = _try_build(cand)
            except (StorageError, ConfigError, ValueError) as exc:
                errors["_"] = f"Could not use these settings: {exc}"
            else:
                state: StateStore = _ext("state")
                same_place = location_of(new_storage) == location_of(state.storage)
                mode = request.form.get("existing", "")
                try:
                    if request.form.get("action") == "test":
                        flash(
                            "Connected. " + ("It already holds Ark Mail data." if has_data else "It is empty and ready."), "saved"
                        )
                        return redirect(url_for("admin.storage"))
                    if has_data and not same_place and mode not in {"use", "replace"}:
                        choice = True
                    else:
                        if "storage_encrypt" in request.form and _ext("passphrase_set"):
                            settings.update({"storage_encrypt": request.form.getlist("storage_encrypt")[-1]})
                        if has_data and not same_place and mode == "use":
                            state.adopt(new_storage)
                        else:
                            state.rebind(new_storage)
                        settings.update(
                            {k: v for k, v in cand.items() if k in STORAGE_KEYS}, clear=set(request.form.getlist("clear"))
                        )
                        current_app.extensions["storage"] = new_storage
                        _ext("users").ensure_domain()
                        _ext("users").ensure_root()
                        _ext("apply_runtime")()
                        if mode == "use":
                            session.clear()
                            return redirect(url_for("auth.login"))
                        flash("Saved", "saved")
                        return redirect(url_for("admin.storage"))
                except (StorageError, SettingsError, OSError) as exc:
                    errors["_"] = f"Could not switch storage: {exc}"
    rows = settings.view("storage", errors, request.form if errors or choice else None)
    return _render(
        "admin/storage.html",
        group="storage",
        title="Storage",
        rows=rows,
        errors=errors,
        choice=choice,
        description=_ext("storage").description,
        passphrase_set=_ext("passphrase_set"),
        encrypted_now=bool(getattr(_ext("storage"), "last_encrypted", False)),
        saved=False,
        endpoint="admin.storage",
        env_repo=env.get("GITHUB_STORAGE_REPO", ""),
        env_token=bool(env.get("GITHUB_STORAGE_TOKEN")),
        backend=settings.storage_backend,
        last_saved=_ext("state").last_saved,
        last_error=_ext("state").last_error,
    )


# -- system -----------------------------------------------------------------------------------------
@bp.get("/system")
@admin_required
def system():
    env = _ext("env")
    return _render(
        "admin/system.html",
        title="System",
        version=__version__,
        python=platform.python_version(),
        uptime=int(time.time() - STARTED),
        storage_desc=_ext("storage").description,
        last_saved=_ext("state").last_saved,
        last_error=_ext("state").last_error,
        keepalive=_ext("keepalive"),
        key_from_env=len(env.get("SECRET_KEY") or "") >= 16,
        logs=list(logbuffer._handler.lines)[-200:][::-1],
    )


@bp.post("/system/secret")
@admin_required
def regenerate_secret():
    if len(_ext("env").get("SECRET_KEY") or "") >= 16:
        flash("SECRET_KEY is set in the environment; change it there.", "error")
        return redirect(url_for("admin.system"))
    key = secrets.token_urlsafe(48)
    with _ext("state").mutate() as data:
        data["meta"]["secret_key"] = key
    current_app.config["SECRET_KEY"] = key
    session.clear()
    return redirect(url_for("auth.login"))
