from flask import Blueprint, jsonify

from arkmail.extensions import csrf, limiter
from arkmail.version import __version__

bp = Blueprint("health", __name__)


@bp.get("/healthz")
@limiter.exempt
@csrf.exempt
def healthz():
    """Unauthenticated liveness probe used by Render, Docker and the keep-alive loop."""
    return jsonify(status="ok", version=__version__)
