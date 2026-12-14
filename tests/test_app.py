import json

import resend

from tests.conftest import login

PW = "user-password-123"


def make_user(client, local="alice"):
    login(client)
    r = client.post("/admin/users", data={"local": local, "password": PW})
    assert r.status_code == 302
    client.post("/logout")


def test_healthz_is_public(client):
    body = client.get("/healthz").get_json()
    assert body["status"] == "ok" and body["version"]


def test_requires_login_and_security_headers(client):
    r = client.get("/mail/inbox")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    h = client.get("/login").headers
    assert "frame-ancestors 'none'" in h["Content-Security-Policy"] and h["X-Content-Type-Options"] == "nosniff"


def test_login_flow_and_open_redirect_guard(client):
    make_user(client)
    assert login(client, "alice@example.com", "nope").status_code == 401
    r = client.post("/login?next=//evil.com", data={"email": "alice@example.com", "password": PW})
    assert r.status_code == 302 and "evil.com" not in r.headers["Location"]


def test_login_shows_no_success_noise(client, monkeypatch):
    monkeypatch.setattr(resend.Emails.Receiving, "list", classmethod(lambda c, p=None: {"data": [], "has_more": False}))
    r = client.post("/login", data={"email": "admin@example.com", "password": "ark"}, follow_redirects=True)
    assert b"flash" not in r.data and b"saved-pill" not in r.data


def test_non_admin_cannot_use_dashboard(client):
    make_user(client)
    login(client, "alice@example.com", PW)
    for url in ("/admin/", "/admin/users", "/admin/mail", "/admin/storage", "/admin/system"):
        assert client.get(url).status_code == 403
    assert client.post("/admin/users", data={"local": "x", "password": PW}).status_code == 403
    assert client.post("/admin/settings", data={"app_name": "Hacked"}).status_code == 403


def test_every_dashboard_page_renders(admin):
    for url in (
        "/admin/",
        "/admin/users",
        "/admin/settings",
        "/admin/security",
        "/admin/keepalive",
        "/admin/storage",
        "/admin/system",
        "/admin/mail?check=0",
    ):
        assert admin.get(url).status_code == 200, url


def test_settings_save_shows_real_values_and_applies_live(admin, app):
    page = admin.get("/admin/settings").data
    assert b'value="Ark Mail"' in page and b'value="25"' in page  # actual values, not a "default" placeholder
    r = admin.post(
        "/admin/settings", data={"app_name": "Postbox", "page_size": "30", "theme_color": "#ff0000"}, follow_redirects=True
    )
    assert b"Saved" in r.data and b"Postbox" in r.data
    assert app.extensions["settings"].page_size == 30
    assert b"#ff0000" in admin.get("/manifest.webmanifest").data


def test_invalid_setting_is_reported_inline_and_not_saved(admin, app):
    r = admin.post("/admin/security", data={"min_password_length": "3"})
    assert r.status_code == 200 and b"between 8 and 64" in r.data
    assert app.extensions["settings"].min_password_length == 8


def test_limits_update_flask_config_live(admin, app):
    admin.post("/admin/mail", data={"max_attachment_mb": "20"})
    assert app.config["MAX_CONTENT_LENGTH"] == 22 * 1024 * 1024
    admin.post("/admin/security", data={"session_days": "30"})
    assert app.config["PERMANENT_SESSION_LIFETIME"].days == 30


def test_checklist_flags_default_password_only_until_changed(admin):
    assert b"default password" in admin.get("/admin/").data
    admin.post("/account", data={"current": "ark", "new": "better-password", "confirm": "better-password"})
    assert b"default password" not in admin.get("/admin/").data


def test_secret_key_is_generated_and_stable(env, storage):
    from arkmail import create_app

    a = create_app(env, storage, start_background=False)
    b = create_app(env, storage, start_background=False)
    assert len(a.config["SECRET_KEY"]) >= 48 and a.config["SECRET_KEY"] == b.config["SECRET_KEY"]
    short = create_app({**env, "SECRET_KEY": "short"}, storage, start_background=False)
    assert short.config["SECRET_KEY"] == a.config["SECRET_KEY"]
    assert create_app({**env, "SECRET_KEY": "x" * 32}, storage, start_background=False).config["SECRET_KEY"] == "x" * 32


def test_regenerating_the_session_key_signs_everyone_out(admin, app):
    old = app.config["SECRET_KEY"]
    r = admin.post("/admin/system/secret")
    assert r.status_code == 302 and app.config["SECRET_KEY"] != old
    assert admin.get("/mail/inbox").status_code == 302


def test_two_step_delete_has_no_browser_dialog(admin):
    page = admin.get("/admin/users").data
    assert b"confirm(" not in page


# -- PWA ---------------------------------------------------------------------------------------------
def test_manifest_service_worker_and_icons(client):
    m = client.get("/manifest.webmanifest")
    data = json.loads(m.data)
    assert m.mimetype == "application/manifest+json" and data["display"] == "standalone"
    assert {i["sizes"] for i in data["icons"]} >= {"192x192", "512x512"} and data["share_target"]["action"] == "/compose"
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["Service-Worker-Allowed"] == "/" and "javascript" in sw.mimetype
    assert client.get("/offline").status_code == 200
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    assert b'rel="manifest"' in client.get("/login").data


# -- mail ----------------------------------------------------------------------------------------------
RECEIVED = [
    {
        "id": "r1",
        "from": "Zed <zed@gmail.com>",
        "to": ["alice@example.com"],
        "subject": "Hello",
        "created_at": "2026-01-02 10:00:00+00",
    },
    {"id": "r2", "from": "x@y.com", "to": ["bob@example.com"], "subject": "Secret", "created_at": "2026-01-03 10:00:00+00"},
]


def patch_resend(monkeypatch):
    monkeypatch.setattr(resend.Emails.Receiving, "list", classmethod(lambda c, p=None: {"data": RECEIVED, "has_more": False}))
    sent = [
        {"id": "s1", "from": "alice@example.com", "to": ["q@z.com"], "subject": "Mine", "created_at": "2026-01-01T09:00:00Z"},
        {"id": "s2", "from": "bob@example.com", "to": ["q@z.com"], "subject": "Bobs", "created_at": "2026-01-01T09:00:00Z"},
    ]
    monkeypatch.setattr(resend.Emails, "list", classmethod(lambda c, p=None: {"data": sent}))
    monkeypatch.setattr(
        resend.Emails.Receiving,
        "get",
        classmethod(
            lambda c, i, p=None: {
                **next(r for r in RECEIVED if r["id"] == i),
                "html": "<p>hi</p><script>alert(1)</script><img src='https://t.example/p.png'>",
                "text": "hi",
            }
        ),
    )


def test_mailboxes_are_isolated(client, monkeypatch):
    patch_resend(monkeypatch)
    make_user(client)
    login(client, "alice@example.com", PW)
    inbox = client.get("/mail/inbox").data
    assert b"Hello" in inbox and b"Secret" not in inbox
    sent = client.get("/mail/sent").data
    assert b"Mine" in sent and b"Bobs" not in sent
    assert client.get("/mail/inbox/r2").status_code == 404


def test_message_html_is_sanitised_and_images_show_without_asking(client, monkeypatch):
    patch_resend(monkeypatch)
    make_user(client)
    login(client, "alice@example.com", PW)
    r = client.get("/mail/inbox/r1")
    assert b"alert(1)" not in r.data and b"sandbox=" in r.data
    assert "https:" in r.headers["Content-Security-Policy"]
    assert b"hidden to protect" not in r.data and b"Display images" not in r.data


def test_html_email_keeps_its_layout(client, monkeypatch):
    patch_resend(monkeypatch)
    html = (
        '<html><head><style>.hero{color:#f00}</style></head><body bgcolor="#eeeeee">'
        '<center><table class="hero" width="600" bgcolor="#fff"><tr><td style="padding:8px">'
        '<font color="red">Sale</font> <a href="https://shop.example/x">Go</a> <a href="javascript:alert(2)">bad</a>'
        '<img src="http://cdn.example/a.png" width="10" onerror="alert(3)"></td></tr></table></center></body></html>'
    )
    monkeypatch.setattr(
        resend.Emails.Receiving, "get", classmethod(lambda c, i, p=None: {**RECEIVED[0], "html": html, "text": "x"})
    )
    make_user(client)
    login(client, "alice@example.com", PW)
    page = client.get("/mail/inbox/r1").get_data(as_text=True)
    assert ".hero{color:#f00}" in page  # <style> survives
    assert "background-color:#eeeeee" in page  # <body bgcolor> carried to the frame body
    assert "&lt;center&gt;" in page and "padding:8px" in page
    assert "javascript:" not in page and "onerror" not in page and "alert(" not in page
    assert "https://cdn.example/a.png" in page  # http images are upgraded
    assert "Content-Security-Policy" in page  # the frame carries its own CSP


def test_inline_cid_images_are_resolved(client, monkeypatch):
    patch_resend(monkeypatch)
    raw = {
        **RECEIVED[0],
        "html": '<p>Logo <img src="cid:logo123"></p>',
        "attachments": [
            {"id": "att1", "filename": "logo.png", "content_id": "logo123", "size": 2048},
            {"id": "att2", "filename": "report.pdf", "size": 4096},
        ],
    }
    monkeypatch.setattr(resend.Emails.Receiving, "get", classmethod(lambda c, i, p=None: raw))
    make_user(client)
    login(client, "alice@example.com", PW)
    page = client.get("/mail/inbox/r1").get_data(as_text=True)
    assert "cid:" not in page and "/attachments/att1" in page
    assert "report.pdf" in page and "logo.png" not in page  # the inline picture is not listed as a file


def test_plain_text_mail_links_are_clickable_and_escaped(client, monkeypatch):
    patch_resend(monkeypatch)
    raw = {**RECEIVED[0], "html": "", "text": "See https://example.org/a?b=1, <b>not bold</b>\n> quoted"}
    monkeypatch.setattr(resend.Emails.Receiving, "get", classmethod(lambda c, i, p=None: raw))
    make_user(client)
    login(client, "alice@example.com", PW)
    page = client.get("/mail/inbox/r1").get_data(as_text=True)
    assert 'href="https://example.org/a?b=1"' in page
    assert "&lt;b&gt;not bold" in page and "<b>not bold" not in page
    assert 'class="q"' in page


def test_mail_errors_stay_off_the_page_for_regular_users_but_are_explained(client, monkeypatch, app):
    app.extensions["settings"].update({"resend_api_key": "re_x"})
    app.extensions["mail"].enabled = False
    make_user(client)
    login(client, "alice@example.com", PW)
    r = client.get("/mail/inbox")
    assert b"Resend API key" in r.data and b"Open Mail settings" not in r.data


def test_no_connection_banner_on_mail_pages_for_admin(admin, app):
    app.extensions["settings"].update({}, reset={"resend_api_key"})
    page = admin.get("/mail/inbox").data
    assert b"RESEND_API_KEY" not in page


def test_any_user_can_set_a_signature_and_it_is_used(client):
    make_user(client)
    login(client, "alice@example.com", PW)
    r = client.post("/account", data={"action": "signature", "signature": "Alice\nSupport team"})
    assert r.status_code == 302
    page = client.get("/compose").get_data(as_text=True)
    assert "-- \nAlice\nSupport team" in page
    assert "Alice\nSupport team" in client.get("/account").get_data(as_text=True)


def test_personal_signature_beats_default_and_can_be_cleared(client, app):
    app.extensions["settings"].update({"signature": "Site default"})
    make_user(client)
    login(client, "alice@example.com", PW)
    assert "Site default" in client.get("/compose").get_data(as_text=True)
    client.post("/account", data={"action": "signature", "signature": "Mine"})
    page = client.get("/compose").get_data(as_text=True)
    assert "Mine" in page and "Site default" not in page
    client.post("/account", data={"action": "signature", "signature": ""})
    assert "Site default" in client.get("/compose").get_data(as_text=True)


def test_signature_has_no_length_limit(client, app):
    make_user(client)
    login(client, "alice@example.com", PW)
    for html in ("", "1"):
        long = "word " * 4000  # 20,000 characters
        r = client.post("/account", data={"action": "signature", "signature": long, "signature_html": html})
        assert r.status_code == 302
        assert len(app.extensions["users"].get("alice@example.com").signature) == len(long.strip())


def test_signature_does_not_make_plain_mail_look_designed():
    from arkmail.blueprints.mail import is_simple

    note = "<div>Thanks!</div>"
    sig = '<div class="ark-sig" style="margin:0 0 16px"><table><tr><td><img src="https://x/l.png"></td><td style="color:#333">Ann</td></tr></table></div>'
    assert is_simple(note) and is_simple(note + sig)
    assert is_simple(
        note + '<div class="gmail_signature"><div><img src="https://x/l.png"><table><tr><td>A</td></tr></table></div></div>'
    )
    assert is_simple(
        note + '<div style="margin:0 0 16px"><table><tr><td style="background:#eee">old</td></tr></table></div>'
    )  # sent before 1.0.4
    assert not is_simple("<table><tr><td>Newsletter</td></tr></table>" + sig)
    assert not is_simple("<div>Hi</div><img src='https://x/banner.png'>")
    # ordinary mail with attachments (Outlook/Apple Mail markup, pasted pictures, tracking pixel) stays plain
    assert is_simple('<style>p{margin:0}</style><font face="Arial"><p>See attached</p></font><hr>')
    assert is_simple('<div>See attached<br><img src="cid:img1"><img src="data:image/png;base64,AAAA"></div>')
    assert is_simple('<div>Hi</div><img src="https://t.example/p.gif" width="1" height="1">')


def test_attachments_of_sent_mail_are_listed_and_downloadable(client, monkeypatch):
    patch_resend(monkeypatch)
    atts = [{"id": "a1", "filename": "plan.pdf", "size": 2048, "content_type": "application/pdf"}]
    monkeypatch.setattr(
        resend.Emails,
        "get",
        classmethod(
            lambda c, i: {
                "id": i,
                "from": "alice@example.com" if i == "s1" else "bob@example.com",
                "to": ["q@z.com"],
                "subject": "Mine",
                "created_at": "2026-01-01T09:00:00Z",
                "html": "<p>hi</p>",
                "text": "hi",
            }
        ),
    )
    monkeypatch.setattr(resend.Emails.Attachments, "list", classmethod(lambda c, i, p=None: {"data": atts, "has_more": False}))
    monkeypatch.setattr(
        resend.Emails.Attachments, "get", classmethod(lambda c, i, a: {"download_url": "https://files.example/plan.pdf"})
    )
    make_user(client)
    login(client, "alice@example.com", PW)
    page = client.get("/mail/sent/s1").get_data(as_text=True)
    assert "plan.pdf" in page and "/mail/sent/s1/attachments/a1" in page
    r = client.get("/mail/sent/s1/attachments/a1")
    assert r.status_code == 302 and r.headers["Location"] == "https://files.example/plan.pdf"
    assert client.get("/mail/sent/s2/attachments/a1").status_code == 404  # someone else's mail


def test_signature_survives_password_and_role_changes(app):
    users = app.extensions["users"]
    users.create("carol@example.com", PW)
    users.set_signature("carol@example.com", "Carol")
    users.set_password("carol@example.com", "another-pass-9")
    users.set_role("carol@example.com", "admin")
    assert users.get("carol@example.com").signature == "Carol"


def test_reply_puts_signature_above_the_quote(client, monkeypatch):
    patch_resend(monkeypatch)
    make_user(client)
    login(client, "alice@example.com", PW)
    client.post("/account", data={"action": "signature", "signature": "Alice"})
    page = client.get("/compose?ref=r1&folder=inbox&mode=reply").get_data(as_text=True)
    assert page.index("-- \nAlice") < page.index("wrote:")


def test_simple_mail_blends_in_and_designed_mail_does_not(client, app, monkeypatch):
    patch_resend(monkeypatch)
    make_user(client)
    login(client, "alice@example.com", PW)
    simple = {**RECEIVED[0], "html": '<div dir="ltr">Helloo,<br><br>I am testing it.</div>', "text": "x"}
    monkeypatch.setattr(resend.Emails.Receiving, "get", classmethod(lambda c, i, p=None: simple))
    page = client.get("/mail/inbox/r1").get_data(as_text=True)
    assert 'class="mail-body simple"' in page and "color-scheme:light dark" in page  # transparent canvas in dark mode
    app.extensions["mail"].invalidate()  # messages are cached for a few minutes
    designed = {**RECEIVED[0], "html": '<table><tr><td><img src="https://x.example/a.png"></td></tr></table>', "text": "x"}
    monkeypatch.setattr(resend.Emails.Receiving, "get", classmethod(lambda c, i, p=None: designed))
    page = client.get("/mail/inbox/r1").get_data(as_text=True)
    assert 'class="mail-body"' in page and "mail-body simple" not in page and "color-scheme:light}" in page


def test_static_files_are_cached_for_a_year_and_pages_are_gzipped(client, app):
    from arkmail.app import ASSET_V

    login(client)
    css = client.get(f"/static/css/app.css?v={ASSET_V}", headers={"Accept-Encoding": "gzip"})
    assert css.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert css.headers["Content-Encoding"] == "gzip" and len(css.data) < 12000
    page = client.get("/account", headers={"Accept-Encoding": "gzip"})
    assert page.headers["Content-Encoding"] == "gzip" and page.headers["Cache-Control"] == "no-store"
    import gzip

    assert b"Account" in gzip.decompress(page.data)
    plain = client.get("/account")
    assert "Content-Encoding" not in plain.headers and b"Account" in plain.data


def test_a_message_is_fetched_once_but_ownership_is_always_checked(client, monkeypatch):
    patch_resend(monkeypatch)
    calls = []
    real = resend.Emails.Receiving.get

    def counting(cls, i, p=None):
        calls.append(i)
        return real(i)

    monkeypatch.setattr(resend.Emails.Receiving, "get", classmethod(counting))
    make_user(client)
    login(client, "alice@example.com", PW)
    assert client.get("/mail/inbox/r1").status_code == 200
    assert client.get("/mail/inbox/r1").status_code == 200
    assert calls == ["r1"]
    client.post("/logout")
    client.post("/login", data={"email": "admin@example.com", "password": "ark"})
    assert client.get("/mail/inbox/r1").status_code == 404  # cached, but not this mailbox's


def test_inline_reply_folds_quote_and_quotes_html_only_mail(client, monkeypatch):
    patch_resend(monkeypatch)
    make_user(client)
    login(client, "alice@example.com", PW)
    html_only = {**RECEIVED[0], "text": "", "html": "<p>Only in HTML</p>"}
    monkeypatch.setattr(resend.Emails.Receiving, "get", classmethod(lambda c, i, p=None: html_only))
    page = client.get("/compose?ref=r1&folder=inbox&mode=reply&partial=1").get_data(as_text=True)
    assert "<html" not in page and 'name="quote"' in page and "&gt; Only in HTML" in page


def test_quotes_are_marked_when_sent_and_folded_when_shown():
    from arkmail.quoting import fold_quotes, quote_html, split_reply, upgrade_old
    from arkmail.security import sanitize_html

    quoted = "On Mon, Zed wrote:\n> hi <b>\n> > older"
    new = fold_quotes(sanitize_html("<div>Thanks</div>" + quote_html(quoted)))
    assert new.index("Thanks") < new.index("<details") < new.index("hi &lt;b&gt;") and new.count("<details") == 1
    old = '<div style="white-space:pre-wrap;font-family:Arial,sans-serif;font-size:14px">Thanks\r\n\r\nOn Mon, Zed wrote:\r\n&gt; hi</div>'
    assert "<details" in fold_quotes(sanitize_html(upgrade_old(old)))
    assert "<details" not in fold_quotes(sanitize_html(quote_html(quoted)))  # only a quote: leave it open
    assert split_reply("Thanks\n\n" + quoted) == ("Thanks", quoted)
