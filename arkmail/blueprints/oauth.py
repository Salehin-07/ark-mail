"""OAuth 2.1 for MCP clients: discovery, dynamic client registration, authorization (admins only) and tokens.

Clients are stateless (the client id is a signed description of the app), authorization needs an admin to be signed in
and to choose the mailbox and permissions, and PKCE (S256) is always required.
"""

from __future__ import annotations

import base64
import hmac
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request

from arkmail.blueprints.mcp import enabled, public_base
from arkmail.connections import ACCESS_TTL, SCOPES, ConnectionError_, normalize_scopes, pkce_matches, valid_redirect
from arkmail.extensions import csrf, limiter
from arkmail.security import login_required

bp = Blueprint("oauth", __name__)
_METHODS = {"none", "client_secret_post", "client_secret_basic"}


def _conn():
    return current_app.extensions["connections"]


def _off():
    resp = jsonify(error="disabled", error_description="MCP is switched off by an admin.")
    resp.status_code = 404
    return resp


def _error(code: str, description: str, status: int = 400):
    resp = jsonify(error=code, error_description=description)
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    if status == 401:
        resp.headers["WWW-Authenticate"] = 'Basic realm="ark-mail"'
    return resp


# -- discovery ----------------------------------------------------------------------------------------
@bp.get("/.well-known/oauth-protected-resource")
@bp.get("/.well-known/oauth-protected-resource/<path:rest>")
@limiter.exempt
def protected_resource(rest: str = ""):
    if not enabled():
        return _off()
    base = public_base()
    return jsonify(
        resource=f"{base}/mcp",
        authorization_servers=[base],
        bearer_methods_supported=["header"],
        scopes_supported=sorted(SCOPES),
        resource_name=current_app.extensions["settings"].app_name,
    )


@bp.get("/.well-known/oauth-authorization-server")
@bp.get("/.well-known/oauth-authorization-server/<path:rest>")
@bp.get("/.well-known/openid-configuration")
@bp.get("/.well-known/openid-configuration/<path:rest>")
@limiter.exempt
def server_metadata(rest: str = ""):
    if not enabled():
        return _off()
    base = public_base()
    return jsonify(
        issuer=base,
        authorization_endpoint=f"{base}/oauth/authorize",
        token_endpoint=f"{base}/oauth/token",
        registration_endpoint=f"{base}/oauth/register",
        scopes_supported=sorted(SCOPES),
        response_types_supported=["code"],
        grant_types_supported=["authorization_code", "refresh_token"],
        code_challenge_methods_supported=["S256"],
        token_endpoint_auth_methods_supported=sorted(_METHODS),
        authorization_response_iss_parameter_supported=True,
    )


# -- dynamic client registration (stores nothing) -------------------------------------------------------
@bp.post("/oauth/register")
@csrf.exempt
@limiter.limit("20 per minute")
def register():
    if not enabled():
        return _off()
    body = request.get_json(silent=True, force=True)
    if not isinstance(body, dict):
        return _error("invalid_client_metadata", "Send a JSON object.")
    uris = body.get("redirect_uris")
    if (
        not isinstance(uris, list)
        or not (1 <= len(uris) <= 10)
        or not all(isinstance(u, str) and valid_redirect(u) for u in uris)
    ):
        return _error(
            "invalid_redirect_uri", "redirect_uris must be 1-10 https, loopback http or app-scheme URLs without a fragment."
        )
    method = body.get("token_endpoint_auth_method") or "none"
    if method not in _METHODS:
        return _error("invalid_client_metadata", f"token_endpoint_auth_method must be one of {', '.join(sorted(_METHODS))}.")
    name = str(body.get("client_name") or "MCP client").strip()[:80] or "MCP client"
    client_id, secret = _conn().make_client(name, uris, method)
    out: dict[str, Any] = {
        "client_id": client_id,
        "client_name": name,
        "redirect_uris": uris,
        "token_endpoint_auth_method": method,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    if secret:
        out.update(client_secret=secret, client_secret_expires_at=0)
    resp = jsonify(out)
    resp.status_code = 201
    resp.headers["Cache-Control"] = "no-store"
    return resp


# -- authorization (admins only) --------------------------------------------------------------------------
class _Bad(Exception):
    pass


def _redirect_with(uri: str, **params: str):
    parts = urlparse(uri)
    query = parse_qsl(parts.query, keep_blank_values=True) + [(k, v) for k, v in params.items() if v != ""]
    return redirect(urlunparse(parts._replace(query=urlencode(query))), 302)


def _validated(values) -> tuple[dict[str, Any], dict[str, str]]:
    client = _conn().parse_client(values.get("client_id", ""))
    uri = values.get("redirect_uri", "")
    if client is None:
        raise _Bad("This app is not registered here. Add the server again in your app.")
    if uri not in client["r"]:
        raise _Bad("The app asked to return to an address it did not register.")
    keep = {
        k: values.get(k, "")
        for k in ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method", "scope", "resource")
    }
    return client, keep


@bp.route("/oauth/authorize", methods=["GET", "POST"])
@login_required
def authorize():
    if not enabled():
        abort(404)
    if not g.user.is_admin:
        abort(403, description="Only an admin can connect an app to a mailbox. Ask an admin to approve it.")
    values = request.values
    try:
        client, keep = _validated(values)
    except _Bad as exc:
        return render_template("error.html", code=400, title="Cannot connect this app", detail=str(exc)), 400
    uri, state = keep["redirect_uri"], keep["state"]
    iss = public_base()
    if values.get("response_type") != "code":
        return _redirect_with(uri, error="unsupported_response_type", state=state, iss=iss)
    if not keep["code_challenge"] or keep["code_challenge_method"] != "S256":
        return _redirect_with(uri, error="invalid_request", error_description="PKCE with S256 is required", state=state, iss=iss)
    wanted = normalize_scopes(keep["scope"]) or frozenset(SCOPES)
    users = current_app.extensions["users"]
    problem = ""
    if request.method == "POST":
        if request.form.get("decision") != "approve":
            return _redirect_with(uri, error="access_denied", state=state, iss=iss)
        mailbox = users.get(request.form.get("mailbox", ""))
        chosen = normalize_scopes(request.form.getlist("scope"))
        if mailbox is None:
            problem = "Choose a mailbox."
        elif not chosen:
            problem = "Choose at least one permission."
        else:
            code = _conn().put_code(
                {
                    "client_id": keep["client_id"],
                    "client_name": client["n"],
                    "redirect_uri": uri,
                    "challenge": keep["code_challenge"],
                    "mailbox": mailbox.email,
                    "scopes": sorted(chosen),
                    "admin": g.user.email,
                }
            )
            return _redirect_with(uri, code=code, state=state, iss=iss)
    target = urlparse(uri)
    page = render_template(
        "oauth/authorize.html",
        client_name=client["n"],
        where=target.netloc or f"{target.scheme}:// app",
        keep=keep,
        mailboxes=users.all(),
        chosen_mailbox=request.form.get("mailbox", g.user.email),
        scopes=SCOPES,
        wanted=normalize_scopes(request.form.getlist("scope")) or wanted,
        problem=problem,
    )
    resp = current_app.make_response((page, 400 if problem else 200))
    # The consent form hands the browser on to the app's own address, which a plain 'self' form-action would block.
    origin = f"{target.scheme}://{target.netloc}" if target.netloc else f"{target.scheme}:"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; "
        f"form-action 'self' {origin}; base-uri 'self'; object-src 'none'"
    )
    return resp


# -- tokens ---------------------------------------------------------------------------------------------
def _client_from_request():
    """(client record, client id) when the caller proved who it is, else an error response."""
    cid, secret = request.form.get("client_id", ""), request.form.get("client_secret", "")
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("basic "):
        try:
            from urllib.parse import unquote

            user, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
            cid, secret = unquote(user), unquote(pw)
        except (ValueError, UnicodeDecodeError):
            return _error("invalid_client", "Bad Basic credentials.", 401), ""
    client = _conn().parse_client(cid)
    if client is None:
        return _error("invalid_client", "Unknown client.", 401), ""
    if client["m"] != "none" and not hmac.compare_digest(secret, _conn().client_secret(cid)):
        return _error("invalid_client", "Wrong client secret.", 401), ""
    return client, cid


def _tokens(gid: str, refresh: str, scopes) -> Any:
    resp = jsonify(
        access_token=_conn().access_token(gid),
        token_type="Bearer",
        expires_in=ACCESS_TTL,
        refresh_token=refresh,
        scope=" ".join(sorted(scopes)),
    )
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Pragma"] = "no-cache"
    return resp


@bp.post("/oauth/token")
@csrf.exempt
@limiter.limit("60 per minute")
def token():
    if not enabled():
        return _off()
    client, cid = _client_from_request()
    if isinstance(client, tuple) or not isinstance(client, dict):
        return client
    kind = request.form.get("grant_type", "")
    if kind == "authorization_code":
        data = _conn().take_code(request.form.get("code", ""))
        if (
            not data
            or data["client_id"] != cid
            or data["redirect_uri"] != request.form.get("redirect_uri", "")
            or not pkce_matches(request.form.get("code_verifier", ""), data["challenge"])
        ):
            return _error("invalid_grant", "The code is wrong, expired or already used.")
        try:
            gid, refresh = _conn().create_grant(cid, data["client_name"], data["mailbox"], data["scopes"], data["admin"])
        except ConnectionError_ as exc:
            return _error("invalid_grant", str(exc))
        return _tokens(gid, refresh, data["scopes"])
    if kind == "refresh_token":
        result = _conn().refresh(request.form.get("refresh_token", ""), cid)
        if result is None:
            return _error("invalid_grant", "The refresh token is wrong or the connection was revoked.")
        gid, refresh, scopes = result
        return _tokens(gid, refresh, scopes)
    return _error("unsupported_grant_type", "Use authorization_code or refresh_token.")
