"""``/avatar/<address>``: the picture shown next to a sender or recipient, or 404 (the page then shows an initial)."""

from __future__ import annotations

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
        found, done = ext["pictures"].lookup_soon(
            address, gravatar=s.avatars_gravatar, logos=s.avatars_logos, own_domain=s.mail_domain
        )
        if found is None:
            if not done:  # still being looked up in the background: show the initial now, the picture next time
                return Response(status=404, headers={"Cache-Control": "no-store"})
            abort(404)
        kind, body = found
    resp = Response(body, mimetype=kind)
    # Signed-in pages are no-store; a picture can be reused for an hour (its URL changes when it does).
    resp.headers["Cache-Control"] = "private, max-age=3600"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp
