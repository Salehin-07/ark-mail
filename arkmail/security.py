"""Auth helpers, security headers and HTML sanitising."""

from __future__ import annotations

import gzip
import html as _html
import re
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


_COMPRESSIBLE = {"application/json", "application/javascript", "text/javascript", "image/svg+xml", "application/manifest+json"}


def _compress(response) -> None:
    """gzip text responses (pages, CSS, JS, JSON, SVG): a message page or the stylesheet shrinks about 4-6x."""
    if (
        response.status_code != 200
        or response.headers.get("Content-Encoding")
        or request.method == "HEAD"
        or "gzip" not in request.headers.get("Accept-Encoding", "").lower()
        or not (response.mimetype.startswith("text/") or response.mimetype in _COMPRESSIBLE)
    ):
        return
    response.direct_passthrough = False
    data = response.get_data()
    if len(data) < 600:
        return
    response.set_data(gzip.compress(data, compresslevel=5, mtime=0))
    response.headers["Content-Encoding"] = "gzip"
    response.headers.add("Vary", "Accept-Encoding")
    response.headers.pop("ETag", None)  # the weak/strong tag described the uncompressed bytes


def apply_headers(response):
    if request.endpoint == "static" and "v" in request.args and response.status_code == 200:
        # Static URLs carry ?v=<hash of the files>, so a changed file always has a new URL: cache for a year.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    _compress(response)
    img = "'self' data: https:"
    response.headers.setdefault("Content-Security-Policy", _CSP.format(img=img))
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if g.get("user") is not None and request.endpoint not in {"avatars.avatar", "static"}:
        response.headers["Cache-Control"] = "no-store"
    return response


_TAGS = set(nh3.ALLOWED_TAGS) | {"style", "font", "center", "big", "colgroup", "col", "s", "strike", "u"}
_COMMON = {"style", "class", "id", "align", "width", "height", "dir", "lang", "title", "valign", "bgcolor"}
_ATTRS = {
    **{t: set(a) for t, a in nh3.ALLOWED_ATTRIBUTES.items()},
    "*": _COMMON,
    "a": {"href", "title", "name"},
    "img": {"src", "alt", "width", "height", "border", "hspace", "vspace"},
    "font": {"color", "face", "size"},
    "td": {"colspan", "rowspan", "nowrap", "background"},
    "th": {"colspan", "rowspan", "nowrap", "background"},
    "table": {"border", "cellpadding", "cellspacing", "background"},
    "col": {"span"},
    "colgroup": {"span"},
    "ol": {"start", "type"},
    "ul": {"type"},
    "li": {"value"},
}
_BODY = re.compile(r"<body\b([^>]*)>", re.I)
_ATTR = re.compile(r"""([a-z-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
_SAFE_CSS = re.compile(r"^[\w\s#%.,:;()!\-'\"/+]*$")


def body_attrs(raw: str) -> str:
    """Carry the <body> background/colour over to the wrapper, because the <body> tag itself is stripped."""
    m = _BODY.search(raw or "")
    if not m:
        return ""
    attrs = {k.lower(): (a or b) for k, a, b in _ATTR.findall(m.group(1))}
    css = []
    if attrs.get("bgcolor"):
        css.append(f"background-color:{attrs['bgcolor']}")
    if attrs.get("text"):
        css.append(f"color:{attrs['text']}")
    if attrs.get("style"):
        css.append(attrs["style"])
    value = ";".join(css)
    return value if _SAFE_CSS.match(value) and "url(" not in value.lower() and "expression" not in value.lower() else ""


def sanitize_html(raw: str) -> str:
    """Make received HTML safe to show: no scripts, forms, event handlers, embeds or odd link schemes.

    Layout is kept: <style> blocks, inline styles, classes, tables and fonts survive, because real-world mail
    depends on them. The result is only ever displayed inside a script-less sandboxed iframe with a strict CSP.
    """
    return nh3.clean(
        raw,
        tags=_TAGS,
        attributes=_ATTRS,
        clean_content_tags={"script", "noscript", "template", "title"},
        url_schemes={"http", "https", "mailto", "tel"},
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
    )


_SIG_TAGS = _TAGS - {"style"}
_BREAKS = re.compile(r"(?i)<br\s*/?>|</(?:p|div|tr|li|h[1-6]|table)>")
_LINK = re.compile(r'<a href="([^"]*)"[^>]*>(.*?)</a>', re.I | re.S)


def sanitize_signature(raw: str) -> str:
    """An HTML signature made safe to show in the app and to send: like received mail, but no <style> block
    (it could restyle the whole page) and no scripts, forms or event handlers."""
    return nh3.clean(
        raw or "",
        tags=_SIG_TAGS,
        attributes=_ATTRS,
        clean_content_tags={"script", "noscript", "template", "title", "style"},
        url_schemes={"http", "https", "mailto", "tel"},
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
    ).strip()


def html_to_text(clean_html: str) -> str:
    """Plain-text version of already sanitised HTML, for the text part of a message."""
    text = _LINK.sub(lambda m: m.group(2) if m.group(2).strip() == m.group(1) else f"{m.group(2)} ({m.group(1)})", clean_html)
    text = nh3.clean(_BREAKS.sub("\n", text), tags=set())
    text = _html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in text.splitlines())).strip()
