from __future__ import annotations

import hashlib
import logging
import secrets
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask, g, jsonify, render_template_string
from werkzeug.middleware.proxy_fix import ProxyFix

from arkmail import logbuffer
from arkmail.avatars import AvatarCache, plausible
from arkmail.config import BootstrapFile, ConfigError, load_env
from arkmail.connections import Connections
from arkmail.extensions import csrf, limiter
from arkmail.keepalive import KeepAlive
from arkmail.mail import MailService, addr_of
from arkmail.security import AutoSecureSession, apply_headers, load_user
from arkmail.settings import Settings
from arkmail.state import StateStore
from arkmail.storage import Storage, StorageError
from arkmail.storage.build import build_storage
from arkmail.users import UserStore
from arkmail.version import __version__


def _asset_version() -> str:
    """Cache-buster for static files: the release plus a hash of the files, so a fix always reaches the browser
    (and the service worker) even when the release number has not changed."""
    digest = hashlib.sha256()
    static = Path(__file__).parent / "static"
    for name in ("css/app.css", "js/app.js"):
        try:
            digest.update((static / name).read_bytes())
        except OSError:
            pass
    return f"{__version__}-{digest.hexdigest()[:8]}"


log = logging.getLogger(__name__)
STARTED = time.time()

_LOCKED = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>Ark Mail</title>
<body style="font:16px/1.5 system-ui,sans-serif;max-width:560px;margin:12vh auto;padding:0 20px">
<h1 style="font-size:22px">Ark Mail can't open its data</h1><p>{{ reason }}</p>
<p style="color:#555">Check the storage settings in your host's environment (<code>GITHUB_STORAGE_REPO</code>,
<code>GITHUB_STORAGE_TOKEN</code>, <code>STORAGE_PASSPHRASE</code>) and redeploy. If a connection you saved in the
dashboard stopped working, set <code>IGNORE_BOOTSTRAP=1</code> once to ignore it.</p></body>"""


def _locked_app(reason: str) -> Flask:
    """Serve a plain explanation instead of crash-looping, so the problem is visible in the browser."""
    app = Flask(__name__)
    log.error("Starting in locked mode: %s", reason)

    @app.get("/healthz")
    def healthz():
        return jsonify(status="locked")

    @app.route("/", defaults={"path": ""})
    @app.route("/<path:path>")
    def locked(path: str):
        return render_template_string(_LOCKED, reason=reason), 503

    return app


def _secret_key(env: Mapping[str, str], state: StateStore) -> str:
    given = (env.get("SECRET_KEY") or "").strip()
    if len(given) >= 16:
        return given
    if given:
        log.warning("SECRET_KEY is shorter than 16 characters; using a generated one instead.")
    stored = state.meta.get("secret_key")
    if stored:
        return stored
    key = secrets.token_urlsafe(48)
    try:
        with state.mutate() as data:
            data["meta"]["secret_key"] = key
    except Exception as exc:  # a read-only store must not stop the app; sessions just won't survive a restart
        log.warning("Could not save the generated secret key: %s", exc)
    return key


ASSET_V = _asset_version()


def create_app(
    env: Mapping[str, str] | None = None,
    storage: Storage | None = None,
    *,
    start_background: bool = True,
) -> Flask:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logbuffer.install()
    env = load_env(env)
    boot = BootstrapFile(env.get("DATA_DIR", "data") or "data", disabled=env.get("IGNORE_BOOTSTRAP", "") in {"1", "true"})
    settings = Settings(env, boot)

    try:
        if storage is None:
            storage = build_storage(
                backend=settings.storage_backend,
                data_dir=settings.data_dir,
                repo=settings.github_repo,
                token=settings.github_token,
                branch=settings.github_branch,
                path=settings.github_path,
                passphrase=env.get("STORAGE_PASSPHRASE", ""),
                encrypt=lambda: settings.storage_encrypt,
            )
        state = StateStore(storage)
    except (StorageError, ConfigError) as exc:
        return _locked_app(str(exc))

    settings.bind_state(state)
    users = UserStore(state, settings)
    users.ensure_domain()
    users.ensure_root(env.get("ADMIN_EMAIL", ""), env.get("ADMIN_PASSWORD", ""))
    reset = env.get("RESET_ADMIN_PASSWORD", "")
    if reset:
        users.reset_root_password(reset)
        log.warning("The root password was reset from RESET_ADMIN_PASSWORD. Remove that variable now.")

    app = Flask(__name__)
    debug = env.get("FLASK_DEBUG", "") in {"1", "true"}
    app.debug = debug
    app.config.update(
        SECRET_KEY=_secret_key(env, state),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_NAME="arkmail_session",
        WTF_CSRF_TIME_LIMIT=None,
        TEMPLATES_AUTO_RELOAD=debug,
        JSON_SORT_KEYS=False,
    )
    app.session_interface = AutoSecureSession()
    # Render and most hosts terminate TLS in front of us; trust exactly one proxy hop.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]

    mail = MailService(settings)
    keepalive = KeepAlive()
    app.extensions.update(
        settings=settings,
        state=state,
        storage=storage,
        users=users,
        mail=mail,
        keepalive=keepalive,
        env=env,
        boot_debug=debug,
        pictures=AvatarCache(),
        connections=Connections(state, users, lambda: app.config["SECRET_KEY"]),
    )

    def apply_runtime() -> None:
        """Push dashboard changes into live objects. Called at start-up and after every save."""
        app.config["MAX_CONTENT_LENGTH"] = (settings.max_attachment_mb + 2) * 1024 * 1024
        app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=settings.session_days)
        mail.configure()
        if start_background and not debug:
            keepalive.configure(settings.keepalive_enabled, settings.keepalive_url, settings.keepalive_interval)

    app.extensions["passphrase_set"] = bool(env.get("STORAGE_PASSPHRASE"))
    app.extensions["apply_runtime"] = apply_runtime
    apply_runtime()

    csrf.init_app(app)
    limiter.init_app(app)
    app.before_request(load_user)
    app.after_request(apply_headers)

    from arkmail.blueprints import admin, auth, avatars, health, oauth, pwa
    from arkmail.blueprints import mail as mail_bp
    from arkmail.blueprints import mcp as mcp_bp

    for bp in (health.bp, pwa.bp, auth.bp, avatars.bp, mail_bp.bp, mcp_bp.bp, oauth.bp, admin.bp):
        app.register_blueprint(bp)

    @app.context_processor
    def inject_globals():
        user = g.get("user")
        return {
            "app_name": settings.app_name,
            "mail_domain": settings.mail_domain,
            "theme_color": settings.theme_color,
            "asset_v": ASSET_V,
            "user": user,
            "default_pw": bool(user and user.root and user.default_password),
        }

    @app.template_filter("initial")
    def initial(value: str) -> str:
        value = (value or "?").strip().strip('"')
        return (value[:1] or "?").upper()

    @app.template_filter("avatar_url")
    def avatar_url(value: str) -> str:
        """URL of the picture for an address, or "" when none can exist (the page then shows the initial)."""
        from flask import url_for

        address = addr_of(value) or (value or "").strip().lower()
        if not plausible(address):
            return ""
        owner = users.get(address)
        if owner is not None and owner.avatar:
            return url_for("avatars.avatar", address=address, v=owner.avatar_v)
        return url_for("avatars.avatar", address=address) if (settings.avatars_gravatar or settings.avatars_logos) else ""

    @app.template_filter("hue")
    def hue(value: str) -> int:
        return sum(ord(c) for c in (value or "x")) * 37 % 360

    @app.template_filter("utc_iso")
    def utc_iso(value: str) -> str:
        """Normalise Resend timestamps to ISO-8601 so the browser can localise them."""
        value = (value or "").strip().replace(" ", "T", 1)
        if value.endswith("+00"):
            value += ":00"
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
        except ValueError:
            return ""

    from flask import render_template

    for code, title in ((403, "Not allowed"), (404, "Page not found"), (413, "Upload too large"), (429, "Slow down")):
        app.register_error_handler(
            code, lambda e, c=code, t=title: (render_template("error.html", code=c, title=t, detail=e.description), c)
        )

    @app.errorhandler(500)
    def server_error(_):
        return render_template("error.html", code=500, title="Something went wrong", detail=""), 500

    log.info("Ark Mail %s ready (domain %s, storage: %s)", __version__, settings.mail_domain, storage.description)
    return app
