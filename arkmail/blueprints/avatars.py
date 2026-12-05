"""``/avatar/<address>``: the picture shown next to a sender or recipient, or 404 (the page then shows an initial)."""

from __future__ import annotations

import hashlib
import hmac
from urllib.parse import urlparse

from flask import Blueprint, Response, abort, current_app

from arkmail.avatars import plausible
from arkmail.mail import addr_of
from arkmail.security import login_required

bp = Blueprint("avatars", __name__)


@bp.get("/avatar/<path:address>")
@login_required
def avatar(address: str):
    address = addr_of(address) or address.strip().lower()
    if not plausible(address):
        abort(404)
    ext = current_app.extensions
    user = ext["users"].get(address)
    if user is not None and user.avatar:
        body, kind = user.avatar_bytes, user.avatar_type
    else:
        s = ext["settings"]
        if not (s.avatars_gravatar or s.avatars_logos):
            abort(404)
        found = ext["pictures"].lookup(address, gravatar=s.avatars_gravatar, logos=s.avatars_logos, own_domain=s.mail_domain)
        if found is None:
            abort(404)
        kind, body = found
    resp = Response(body, mimetype=kind)
    # Signed-in pages are no-store; a picture can be reused for an hour (its URL changes when it does).
    resp.headers["Cache-Control"] = "private, max-age=3600"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp


def pub_key(email: str) -> str:
    """Opaque id of a mailbox in the public picture link (an HMAC, so addresses cannot be guessed from it)."""
    secret = str(current_app.config["SECRET_KEY"]).encode()
    return hmac.new(secret, f"avatar:{email}".encode(), hashlib.sha256).hexdigest()[:24]


def public_avatar_url(user, base: str) -> str:
    """Link that mail apps can load for this user's picture; "" unless ``base`` is a real public https address."""
    parsed = urlparse(base or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or host == "localhost" or host.endswith(".local") or host.replace(".", "").isdigit():
        return ""
    return f"https://{parsed.netloc}/p/{pub_key(user.email)}/{user.avatar_v}"


@bp.get("/p/<key>/<v>")
def public_avatar(key: str, v: str):
    """The picture of a user who chose to add it to their outgoing mail. No sign-in: the recipient's mail app
    (or its image proxy) fetches it."""
    for user in current_app.extensions["users"].all():
        if user.avatar and user.mail_avatar and hmac.compare_digest(pub_key(user.email), key):
            resp = Response(user.avatar_bytes, mimetype=user.avatar_type)
            resp.headers["Cache-Control"] = "public, max-age=86400"
            resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
            resp.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
            return resp
    abort(404)
