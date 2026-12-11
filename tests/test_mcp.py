import base64
import hashlib
import re
from urllib.parse import parse_qs, urlparse

import pytest
import resend

from tests.conftest import login

PW = "user-password-123"
RAW = {
    "id": "m1",
    "from": "Bob <bob@gmail.com>",
    "to": ["alice@example.com"],
    "subject": "Lunch?",
    "created_at": "2026-01-02T10:00:00Z",
    "text": "Are you free at noon?",
    "message_id": "<abc@gmail.com>",
}


@pytest.fixture(autouse=True)
def resend_mock(monkeypatch):
    sent = []
    monkeypatch.setattr(resend.Emails.Receiving, "list", classmethod(lambda c, p=None: {"data": [RAW], "has_more": False}))
    monkeypatch.setattr(resend.Emails.Receiving, "get", classmethod(lambda c, i: RAW))
    monkeypatch.setattr(resend.Emails, "list", classmethod(lambda c, p=None: {"data": [], "has_more": False}))
    monkeypatch.setattr(resend.Emails, "send", classmethod(lambda c, params, options=None: sent.append(params) or {"id": "out1"}))
    return sent


def add_user(client, local="alice"):
    login(client)
    assert client.post("/admin/users", data={"local": local, "password": PW}).status_code == 302
    client.post("/logout")


def make_token(admin, mailbox="alice@example.com", scopes=("mail:read",), label="test"):
    r = admin.post("/admin/connections/tokens", data={"label": label, "mailbox": mailbox, "scope": list(scopes)})
    assert r.status_code == 200
    return re.search(r"amt_[0-9a-f]+\.[\w-]+", r.get_data(as_text=True)).group(0)


def rpc(client, token, method, params=None, rid=1, **kw):
    body = {"jsonrpc": "2.0", "id": rid, "method": method, **({"params": params} if params is not None else {})}
    return client.post("/mcp", json=body, headers={"Authorization": f"Bearer {token}"}, **kw)


def call(client, token, name, args=None):
    r = rpc(client, token, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200
    return r.get_json()["result"]


def test_mcp_requires_a_token_and_points_to_oauth(client):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 401 and "resource_metadata" in r.headers["WWW-Authenticate"]
    assert rpc(client, "amt_nope.nope", "ping").status_code == 401


def test_only_admins_create_tokens(client):
    add_user(client)
    login(client, "alice@example.com", PW)
    assert client.get("/admin/connections").status_code == 403
    assert (
        client.post(
            "/admin/connections/tokens", data={"label": "x", "mailbox": "alice@example.com", "scope": "mail:read"}
        ).status_code
        == 403
    )


def test_token_lifecycle_read_and_send(client, admin, resend_mock):
    add_user(client)
    login(client)
    reader = make_token(admin, scopes=["mail:read"], label="reader")
    sender = make_token(admin, scopes=["mail:read", "mail:send"], label="sender")
    assert reader != sender and admin.get("/admin/connections").status_code == 200

    init = rpc(client, reader, "initialize", {"protocolVersion": "2025-06-18"}).get_json()["result"]
    assert (
        init["protocolVersion"] == "2025-06-18"
        and init["serverInfo"]["name"] == "ark-mail"
        and "alice@example.com" in init["instructions"]
    )
    names = {t["name"] for t in rpc(client, reader, "tools/list").get_json()["result"]["tools"]}
    assert "read_message" in names and "send_email" not in names
    all_names = {t["name"] for t in rpc(client, sender, "tools/list").get_json()["result"]["tools"]}
    assert {"send_email", "reply_to_message"} <= all_names

    listed = call(client, reader, "list_messages")["structuredContent"]
    assert listed["total"] == 1 and listed["messages"][0]["subject"] == "Lunch?"
    read = call(client, reader, "read_message", {"id": "m1"})["structuredContent"]
    assert "noon" in read["text"] and read["truncated"] is False
    assert call(client, reader, "search_messages", {"query": "lunch"})["structuredContent"]["total"] == 1
    assert call(client, reader, "whoami")["structuredContent"]["mailbox"] == "alice@example.com"

    denied = rpc(client, reader, "tools/call", {"name": "send_email", "arguments": {"to": "x@y.com", "body": "hi"}}).get_json()
    assert denied["error"]["code"] == -32602 and not resend_mock

    ok = call(client, sender, "send_email", {"to": ["friend@gmail.com"], "subject": "Hi", "body": "<b>x</b>"})
    assert ok["structuredContent"]["sent"] is True
    assert "alice@example.com" in resend_mock[0]["from"] and "&lt;b&gt;" in resend_mock[0]["html"]

    reply = call(client, sender, "reply_to_message", {"id": "m1", "body": "Yes!"})
    assert (
        not reply.get("isError") and resend_mock[1]["to"] == ["Bob <bob@gmail.com>"] and resend_mock[1]["subject"] == "Re: Lunch?"
    )
    assert resend_mock[1]["headers"]["In-Reply-To"] == "<abc@gmail.com>"


def test_tool_errors_are_results_not_crashes(client, admin):
    add_user(client)
    login(client)
    tok = make_token(admin, scopes=["mail:read", "mail:send"])
    assert call(client, tok, "send_email", {"to": ["not-an-address"], "body": "x"})["isError"] is True
    assert call(client, tok, "send_email", {"to": "a@b.com"})["isError"] is True  # no body
    assert call(client, tok, "read_message", {"id": "missing-for-me", "folder": "sent"})["isError"] is True


def test_cannot_read_someone_elses_mail(client, admin):
    login(client)
    tok = make_token(admin, mailbox="admin@example.com")
    assert call(client, tok, "list_messages")["structuredContent"]["total"] == 0
    assert call(client, tok, "read_message", {"id": "m1"})["isError"] is True


def test_batch_notifications_and_bad_input(client, admin):
    tok = make_token(admin, mailbox="admin@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=h).status_code == 202
    r = client.post(
        "/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "nope"}], headers=h
    )
    out = r.get_json()
    assert out[0]["result"] == {} and out[1]["error"]["code"] == -32601
    assert client.post("/mcp", data="not json", headers=h).status_code == 400
    assert client.get("/mcp", headers=h).status_code == 405


def test_revoke_and_demotion_cut_access(client, admin):
    add_user(client)
    login(client)
    assert client.post("/admin/users/alice@example.com/role", data={"role": "admin"}).status_code == 302
    client.post("/logout")
    login(client, "alice@example.com", PW)
    tok = make_token(client, mailbox="alice@example.com")
    client.post("/logout")
    assert rpc(client, tok, "ping").status_code == 200
    login(client)
    client.post("/admin/users/alice@example.com/role", data={"role": "user"})
    assert rpc(client, tok, "ping").status_code == 401  # its admin was demoted
    client.post("/admin/users/alice@example.com/role", data={"role": "admin"})
    assert rpc(client, tok, "ping").status_code == 200
    tid = tok[4:].split(".")[0]
    assert client.post(f"/admin/connections/tokens/{tid}/revoke").status_code == 302
    assert rpc(client, tok, "ping").status_code == 401


def test_switch_off_refuses_everything(client, admin):
    tok = make_token(admin, mailbox="admin@example.com")
    assert admin.post("/admin/security", data={"mcp_enabled": "0"}).status_code == 302
    assert rpc(client, tok, "ping").status_code == 404
    assert client.get("/.well-known/oauth-authorization-server").status_code == 404


def test_token_is_stored_hashed(client, admin, storage):
    tok = make_token(admin, mailbox="admin@example.com")
    assert tok.split(".")[1] not in storage.blob.decode()


# -- OAuth -----------------------------------------------------------------------------------------------
def verifier_pair():
    v = "v" * 50
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def register(client, **extra):
    r = client.post("/oauth/register", json={"client_name": "Test App", "redirect_uris": ["http://localhost:8123/cb"], **extra})
    assert r.status_code == 201
    return r.get_json()


def authorize_params(client_id, challenge, **extra):
    return {
        "response_type": "code", "client_id": client_id, "redirect_uri": "http://localhost:8123/cb", "state": "xyz",
        "code_challenge": challenge, "code_challenge_method": "S256", "scope": "mail:read mail:send", **extra,
    }  # fmt: skip


def test_discovery_documents(client):
    meta = client.get("/.well-known/oauth-authorization-server").get_json()
    assert meta["code_challenge_methods_supported"] == ["S256"] and meta["registration_endpoint"].endswith("/oauth/register")
    res = client.get("/.well-known/oauth-protected-resource").get_json()
    assert res["resource"].endswith("/mcp") and res["authorization_servers"]
    assert client.get("/.well-known/oauth-protected-resource/mcp").status_code == 200
    assert client.get("/.well-known/oauth-authorization-server").headers["Access-Control-Allow-Origin"] == "*"


def test_registration_rejects_unsafe_redirects(client):
    for bad in ("javascript:alert(1)", "http://evil.com/cb", "https://x.com/cb#frag", "data:text/html,x"):
        assert client.post("/oauth/register", json={"redirect_uris": [bad]}).status_code == 400
    assert (
        client.post("/oauth/register", json={"redirect_uris": ["cursor://anysphere.cursor-mcp/oauth/callback"]}).status_code
        == 201
    )


def test_authorize_is_admin_only(client):
    add_user(client)
    cid = register(client)["client_id"]
    _, ch = verifier_pair()
    url = "/oauth/authorize?" + "&".join(f"{k}={v}" for k, v in authorize_params(cid, ch).items()).replace(" ", "%20")
    assert client.get(url).status_code == 302 and "/login" in client.get(url).headers["Location"]
    login(client, "alice@example.com", PW)
    assert client.get(url).status_code == 403


def full_flow(client, auth_method="none"):
    reg = register(client, token_endpoint_auth_method=auth_method)
    cid = reg["client_id"]
    verifier, challenge = verifier_pair()
    login(client)
    page = client.get("/oauth/authorize", query_string=authorize_params(cid, challenge))
    assert (
        page.status_code == 200
        and b"Test App" in page.data
        and "form-action 'self' http://localhost:8123" in page.headers["Content-Security-Policy"]
    )
    approve = client.post(
        "/oauth/authorize",
        data={
            **authorize_params(cid, challenge),
            "mailbox": "admin@example.com",
            "scope": ["mail:read", "mail:send"],
            "decision": "approve",
        },
    )
    assert approve.status_code == 302
    loc = urlparse(approve.headers["Location"])
    q = parse_qs(loc.query)
    assert loc.netloc == "localhost:8123" and q["state"] == ["xyz"] and q["iss"]
    client.post("/logout")
    form = {
        "grant_type": "authorization_code",
        "code": q["code"][0],
        "redirect_uri": "http://localhost:8123/cb",
        "client_id": cid,
        "code_verifier": verifier,
    }
    if reg.get("client_secret"):
        form["client_secret"] = reg["client_secret"]
    return reg, form


def test_oauth_full_flow_refresh_and_revoke(client):
    reg, form = full_flow(client)
    tok = client.post("/oauth/token", data=form)
    assert tok.status_code == 200, tok.get_json()
    body = tok.get_json()
    assert body["token_type"] == "Bearer" and body["scope"] == "mail:read mail:send"
    assert call(client, body["access_token"], "whoami")["structuredContent"]["mailbox"] == "admin@example.com"
    assert client.post("/oauth/token", data=form).status_code == 400  # code is single use

    refreshed = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": body["refresh_token"], "client_id": reg["client_id"]},
    )
    assert refreshed.status_code == 200
    new = refreshed.get_json()
    assert new["refresh_token"] != body["refresh_token"] and rpc(client, new["access_token"], "ping").status_code == 200
    again = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": body["refresh_token"], "client_id": reg["client_id"]},
    )
    assert again.status_code == 200  # the previous token still works once, so a lost reply is harmless

    login(client)
    gid = client.get("/admin/connections").get_data(as_text=True).split("/grants/")[1].split("/revoke")[0]
    client.post(f"/admin/connections/grants/{gid}/revoke")
    assert rpc(client, body["access_token"], "ping").status_code == 401
    bad = client.post(
        "/oauth/token", data={"grant_type": "refresh_token", "refresh_token": new["refresh_token"], "client_id": reg["client_id"]}
    )
    assert bad.status_code == 400


def test_oauth_confidential_client_and_pkce(client):
    reg, form = full_flow(client, "client_secret_post")
    assert reg["client_secret"]
    assert client.post("/oauth/token", data={**form, "client_secret": "wrong"}).status_code == 401
    assert (
        client.post("/oauth/token", data={**form, "code_verifier": "w" * 50}).status_code == 400
    )  # wrong PKCE verifier burns nothing valid
    reg2, form2 = full_flow(client, "client_secret_post")
    assert client.post("/oauth/token", data=form2).status_code == 200


def test_authorize_rejects_unregistered_redirect_and_missing_pkce(client):
    cid = register(client)["client_id"]
    _, ch = verifier_pair()
    login(client)
    assert (
        client.get("/oauth/authorize", query_string=authorize_params(cid, ch, redirect_uri="https://evil.example/cb")).status_code
        == 400
    )
    no_pkce = client.get("/oauth/authorize", query_string=authorize_params(cid, "", code_challenge_method="plain"))
    assert no_pkce.status_code == 302 and "error=invalid_request" in no_pkce.headers["Location"]
    deny = client.post("/oauth/authorize", data={**authorize_params(cid, ch), "decision": "deny"})
    assert "error=access_denied" in deny.headers["Location"]
