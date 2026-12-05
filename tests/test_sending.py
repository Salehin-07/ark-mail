import base64

import pytest
import resend
from resend.exceptions import RateLimitError, ResendError, ValidationError

from arkmail.mail import MailError, explain
from tests.conftest import login

PW = "user-password-123"


@pytest.fixture
def alice(client):
    login(client)
    client.post("/admin/users", data={"local": "alice", "password": PW})
    client.post("/logout")
    login(client, "alice@example.com", PW)
    return client


def capture(monkeypatch):
    calls = []

    def send(cls, params, options=None):
        calls.append((params, options))
        return {"id": "new"}

    monkeypatch.setattr(resend.Emails, "send", classmethod(send))
    return calls


def test_send_uses_session_identity_and_escapes_html(alice, monkeypatch):
    calls = capture(monkeypatch)
    r = alice.post("/compose", data={"to": "friend@gmail.com", "subject": "Hi", "body": "<b>x</b>", "from": "admin@example.com"})
    assert r.status_code == 302 and "/mail/sent" in r.headers["Location"]
    params, options = calls[0]
    assert "alice@example.com" in params["from"] and params["to"] == ["friend@gmail.com"]
    assert "&lt;b&gt;" in params["html"] and options["idempotency_key"]


def test_double_submit_uses_one_idempotency_key(alice, monkeypatch):
    calls = capture(monkeypatch)
    data = {"to": "f@gmail.com", "body": "x", "token": "abc123"}
    alice.post("/compose", data=data)
    alice.post("/compose", data=data)
    assert calls[0][1] == calls[1][1]
    alice.post("/compose", data={**data, "token": "other"})
    assert calls[2][1] != calls[0][1]


def test_attachments_are_base64_text_not_integer_lists(alice, monkeypatch):
    import io

    calls = capture(monkeypatch)
    alice.post(
        "/compose",
        data={"to": "f@gmail.com", "body": "x", "attachments": (io.BytesIO(b"hello"), "a.txt")},
        content_type="multipart/form-data",
    )
    att = calls[0][0]["attachments"][0]
    assert att["filename"] == "a.txt" and base64.b64decode(att["content"]) == b"hello"


def test_validation_problems_are_shown_and_nothing_is_sent(alice, monkeypatch):
    calls = capture(monkeypatch)
    r = alice.post("/compose", data={"to": "not-an-address", "body": "x"})
    assert r.status_code == 400 and b"not a valid address" in r.data and not calls
    assert alice.post("/compose", data={"to": "", "body": "x"}).status_code == 400


def test_resend_failures_are_explained_and_the_draft_is_kept(alice, monkeypatch):
    def boom(cls, params, options=None):
        raise ValidationError(
            "The example.com domain is not verified. Please, add and verify your domain", "validation_error", 403
        )

    monkeypatch.setattr(resend.Emails, "send", classmethod(boom))
    r = alice.post("/compose", data={"to": "f@gmail.com", "subject": "Keep me", "body": "draft text"})
    assert r.status_code == 502 and b"not verified in Resend" in r.data and b"draft text" in r.data and b"Keep me" in r.data


def test_rate_limit_is_retried(app, monkeypatch):
    monkeypatch.setattr("arkmail.mail.time.sleep", lambda s: None)
    attempts = []

    def flaky(cls, params, options=None):
        attempts.append(1)
        if len(attempts) < 3:
            raise RateLimitError("slow down", "rate_limit_exceeded", 429, {"retry-after": "1"})
        return {"id": "ok"}

    monkeypatch.setattr(resend.Emails, "send", classmethod(flaky))
    assert app.extensions["mail"].send("a@example.com", ["b@x.com"], "s", "b") == "ok" and len(attempts) == 3


def test_rate_limit_gives_up_with_a_clear_message(app, monkeypatch):
    monkeypatch.setattr("arkmail.mail.time.sleep", lambda s: None)

    def always(cls, params, options=None):
        raise RateLimitError("slow down", "rate_limit_exceeded", 429, {})

    monkeypatch.setattr(resend.Emails, "send", classmethod(always))
    with pytest.raises(MailError, match="rate limiting"):
        app.extensions["mail"].send("a@example.com", ["b@x.com"], "s", "b")


def test_explain_covers_the_common_failures():
    assert "API key" in explain(ResendError(401, "invalid_api_key", "API key is invalid", ""))
    assert "not verified" in explain(ResendError(403, "validation_error", "domain is not verified", ""), "example.com")
    assert "Could not reach" in explain(RuntimeError("Request failed: boom"))
    assert "Resend: Invalid `to` field" in explain(ResendError(422, "validation_error", "Invalid `to` field", ""))


def test_send_without_a_key_says_what_to_do(app):
    app.extensions["mail"].enabled = False
    with pytest.raises(MailError, match="API key"):
        app.extensions["mail"].send("a@example.com", ["b@x.com"], "s", "b")


def test_changing_the_key_in_the_dashboard_reconfigures_resend(admin, app):
    admin.post("/admin/mail", data={"resend_api_key": "re_changed"})
    assert resend.api_key == "re_changed" and app.extensions["mail"].enabled


def test_test_message_reports_success_and_failure(admin, monkeypatch):
    calls = capture(monkeypatch)
    r = admin.post("/admin/mail/test", data={"to": "me@gmail.com"}, follow_redirects=True)
    assert b"Test message sent" in r.data and calls[0][0]["to"] == ["me@gmail.com"]

    def boom(cls, params, options=None):
        raise ResendError(403, "validation_error", "domain is not verified", "")

    monkeypatch.setattr(resend.Emails, "send", classmethod(boom))
    r = admin.post("/admin/mail/test", data={}, follow_redirects=True)
    assert b"Test failed" in r.data and b"not verified" in r.data


def test_domain_report_lists_dns_records(admin, monkeypatch):
    monkeypatch.setattr(
        resend.Domains,
        "list",
        classmethod(lambda c, p=None: {"data": [{"id": "d1", "name": "example.com", "status": "pending"}]}),
    )
    monkeypatch.setattr(
        resend.Domains,
        "get",
        classmethod(
            lambda c, i: {
                "records": [{"record": "SPF", "type": "TXT", "name": "send", "value": "v=spf1 x", "status": "not_started"}]
            }
        ),
    )
    page = admin.get("/admin/mail").data
    assert b"example.com is pending" in page and b"v=spf1 x" in page


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def test_profile_picture_is_added_to_outgoing_mail_and_served_publicly(alice, app, monkeypatch):
    app.extensions["settings"].update({"public_url": "https://mail.example.com"})
    users = app.extensions["users"]
    users.set_avatar("alice@example.com", raw=PNG, content_type="image/png")
    calls = capture(monkeypatch)
    page = alice.get("/compose").get_data(as_text=True)
    assert "Add my picture" in page
    alice.post("/compose", data={"to": "f@gmail.com", "body": "hello", "pic": "1"})
    html_out = calls[0][0]["html"]
    assert 'class="ark-pic"' in html_out and "https://mail.example.com/p/" in html_out
    assert "ark-pic" not in calls[0][0]["text"]
    url = html_out.split('src="')[1].split('"')[0].replace("https://mail.example.com", "")
    alice.post("/logout")
    r = alice.get(url)  # anyone can load it, no sign-in
    assert r.status_code == 200 and r.data == PNG and r.mimetype == "image/png"
    assert alice.get("/p/" + "0" * 24 + "/x").status_code == 404
    login(alice, "alice@example.com", PW)
    alice.post("/account", data={"action": "mail_avatar"})  # box unticked
    assert alice.get(url).status_code == 404
    calls.clear()
    alice.post("/compose", data={"to": "f@gmail.com", "body": "hello", "pic": "1"})
    assert "ark-pic" not in calls[0][0]["html"]


def test_no_picture_in_mail_without_a_public_https_address(alice, app, monkeypatch):
    users = app.extensions["users"]
    users.set_avatar("alice@example.com", raw=PNG, content_type="image/png")
    assert "Add my picture" not in alice.get("/compose").get_data(as_text=True)
