"""Installable-app plumbing: web manifest, service worker and the offline page."""

from __future__ import annotations

import json

from flask import Blueprint, Response, current_app, render_template, send_from_directory, url_for

from arkmail.extensions import csrf, limiter
from arkmail.version import __version__

bp = Blueprint("pwa", __name__)


@bp.get("/manifest.webmanifest")
@limiter.exempt
def manifest():
    s = current_app.extensions["settings"]
    name = s.app_name
    data = {
        "id": "/",
        "name": name,
        "short_name": name[:12],
        "description": f"Web mail for {s.mail_domain}",
        "start_url": "/?source=pwa",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#ffffff",
        "theme_color": s.theme_color,
        "categories": ["productivity", "communication"],
        "icons": [
            {
                "src": url_for("static", filename="icons/icon-192.png", v=__version__),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": url_for("static", filename="icons/icon-512.png", v=__version__),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": url_for("static", filename="icons/maskable-512.png", v=__version__),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
        "shortcuts": [
            {
                "name": "Compose",
                "url": "/compose?source=shortcut",
                "icons": [{"src": url_for("static", filename="icons/icon-192.png"), "sizes": "192x192"}],
            },
            {
                "name": "Inbox",
                "url": "/mail/inbox?source=shortcut",
                "icons": [{"src": url_for("static", filename="icons/icon-192.png"), "sizes": "192x192"}],
            },
        ],
        "share_target": {"action": "/compose", "method": "GET", "params": {"title": "subject", "text": "body", "url": "body"}},
    }
    resp = Response(json.dumps(data), mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.get("/sw.js")
@limiter.exempt
@csrf.exempt
def service_worker():
    resp = send_from_directory(current_app.static_folder, "sw.js", mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@bp.get("/offline")
@limiter.exempt
def offline():
    return render_template("offline.html")
