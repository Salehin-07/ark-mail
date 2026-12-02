"""Auth helpers, security headers and HTML sanitising."""

from __future__ import annotations

from functools import wraps
from urllib.parse import urlparse

import nh3
from flask import abort, current_app, g, redirect, request, session, url_for
from flask.sessions import SecureCookieSessionInterface

from arkmail.users import User


class AutoSecureSession(SecureCookieSessionInterface):
    """Mark the cookie Secure whenever the request really arrived over HTTPS (works behind Render's proxy
    and still lets http://localhost work for local Docker runs)."""

    def get_cookie_secure(self, app) -> bool:
        return request.is_secure


def current_user() -> User | None:
    return g.get("user")


def load_user() -> None:
    """before_request: resolve the session to a live user, invalidating stale sessions."""
    g.user = None
    email = session.get("uid")
    if not email:
        return
    user = current_app.extensions["users"].get(email)
    if user is None or session.get("fp") != user.fingerprint:
        session.clear()
        return
    g.user = user


def login_user(user: User) -> None:
    session.clear()  # prevents session fixation
    session["uid"] = user.email
    session["fp"] = user.fingerprint
    session.permanent = True


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.get("user") is None:
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapper


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        if not g.user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapper


def safe_next(target: str | None) -> str:
    """Only allow same-site relative redirects."""
    if not target:
        return url_for("mail.index")
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith("/") or target.startswith("//"):
        return url_for("mail.index")
    return target


_CSP = (
    "default-src 'self'; img-src {img}; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "frame-ancestors 'none'; form-action 'self'; base-uri 'self'; object-src 'none'; manifest-src 'self'; worker-src 'self'"
)


def apply_headers(response):
    img = "'self' data: https:" if getattr(g, "allow_remote_images", False) else "'self' data:"
    response.headers.setdefault("Content-Security-Policy", _CSP.format(img=img))
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if g.get("user") is not None:
        response.headers["Cache-Control"] = "no-store"
    return response


_ALLOWED_ATTRS = {"*": {"style", "class", "align", "width", "height", "dir"}}


def sanitize_html(raw: str) -> str:
    """Strip scripts, forms, event handlers and non-http(s)/mailto links from received HTML."""
    return nh3.clean(
        raw,
        attributes={
            **nh3.ALLOWED_ATTRIBUTES,
            "*": _ALLOWED_ATTRS["*"],
            "a": {"href", "title"},
            "img": {"src", "alt", "width", "height"},
            "td": {"colspan", "rowspan", "bgcolor", "valign"},
            "th": {"colspan", "rowspan", "bgcolor", "valign"},
            "table": {"border", "cellpadding", "cellspacing", "bgcolor"},
        },
        url_schemes={"http", "https", "mailto"},
        link_rel="noopener noreferrer nofollow",
    )
