import pytest

from arkmail import create_app
from arkmail.users import UserError
from tests.conftest import login


def test_default_admin_is_created_with_the_default_password(app):
    root = app.extensions["users"].root()
    assert root.email == "admin@example.com" and root.is_admin and root.default_password
    assert app.extensions["users"].authenticate("admin@example.com", "ark")


def test_env_seeds_the_first_admin_only(env, storage):
    env = {**env, "ADMIN_EMAIL": "boss@example.com", "ADMIN_PASSWORD": "a-strong-pass"}
    app = create_app(env, storage, start_background=False)
    root = app.extensions["users"].root()
    assert root.email == "boss@example.com" and not root.default_password
    app.extensions["users"].set_password(root.email, "changed-in-dashboard")
    again = create_app(env, storage, start_background=False)  # restart must not undo the change
    assert again.extensions["users"].authenticate("boss@example.com", "changed-in-dashboard")


def test_min_eight_characters_everywhere(app):
    users = app.extensions["users"]
    with pytest.raises(UserError, match="at least 8"):
        users.create("bob@example.com", "short12")
    with pytest.raises(UserError, match="at least 8"):
        users.set_password("admin@example.com", "1234567")
    users.create("bob@example.com", "12345678")


def test_policy_can_be_raised_but_never_below_eight(app):
    from arkmail.settings import SettingsError

    s = app.extensions["settings"]
    with pytest.raises(SettingsError):
        s.update({"min_password_length": "6"})
    s.update({"min_password_length": "12"})
    with pytest.raises(UserError, match="at least 12"):
        app.extensions["users"].create("bob@example.com", "only-ten-ch")


def test_default_password_flag_clears_on_change(admin, app):
    admin.post("/account", data={"current": "ark", "new": "new-password-1", "confirm": "new-password-1"})
    assert not app.extensions["users"].root().default_password


def test_reset_env_changes_the_root_password(env, storage):
    create_app(env, storage, start_background=False)
    app = create_app({**env, "RESET_ADMIN_PASSWORD": "recovered-pass"}, storage, start_background=False)
    assert app.extensions["users"].authenticate("admin@example.com", "recovered-pass")


def test_domain_change_renames_every_account(admin, app, client):
    app.extensions["users"].create("bob@example.com", "bob-password-1")
    r = admin.post("/admin/mail", data={"mail_domain": "newdomain.org"})
    assert r.status_code == 302 and "/login" in r.headers["Location"]  # session no longer valid
    assert login(client, "bob@newdomain.org", "bob-password-1").status_code == 302
    assert app.extensions["users"].root().email == "admin@newdomain.org"


def test_roles_root_protection_and_delete(admin, app):
    users = app.extensions["users"]
    users.create("bob@example.com", "bob-password-1")
    admin.post("/admin/users/bob@example.com/role", data={"role": "admin"})
    assert users.get("bob@example.com").is_admin
    with pytest.raises(UserError):
        users.set_role("admin@example.com", "user")
    admin.post("/admin/users/bob@example.com/delete")
    assert users.get("bob@example.com") is None


def test_session_dies_after_password_change(client, app):
    login(client)
    app.extensions["users"].set_password("admin@example.com", "changed-password-1")
    assert client.get("/mail/inbox").status_code == 302


def test_old_v1_user_file_is_adopted(env, storage):
    import json

    storage.blob = json.dumps(
        {"version": 1, "users": {"root@example.com": {"password_hash": "x", "role": "admin", "created_at": "t"}}}
    ).encode()
    app = create_app(env, storage, start_background=False)
    assert app.extensions["users"].root().email == "root@example.com"


def test_root_admin_can_be_deleted_when_another_admin_exists(admin, app):
    users = app.extensions["users"]
    users.create("bob@example.com", "bob-password-1", "admin")
    r = admin.post("/admin/users/admin@example.com/delete")  # deleting yourself signs you out
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert users.get("admin@example.com") is None
    assert users.root().email == "bob@example.com"
    assert users.admin_count() == 1


def test_last_admin_cannot_be_deleted_and_is_not_recreated(env, storage, app):
    users = app.extensions["users"]
    with pytest.raises(UserError, match="only admin"):
        users.delete("admin@example.com")
    users.create("bob@example.com", "bob-password-1", "admin")
    users.delete("admin@example.com")
    again = create_app(env, storage, start_background=False)  # restart must not bring admin@ back
    assert again.extensions["users"].get("admin@example.com") is None
    assert again.extensions["users"].root().email == "bob@example.com"


PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x9aV\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_profile_picture_upload_validation_and_serving(admin, app):
    import base64

    users = app.extensions["users"]
    with pytest.raises(UserError):
        users.set_avatar("admin@example.com", "data:image/png;base64," + base64.b64encode(b"not a png").decode())
    with pytest.raises(UserError, match="too large"):
        users.set_avatar("admin@example.com", raw=PNG + b"0" * 50_000, content_type="image/png")
    admin.post("/account", data={"action": "avatar", "avatar_data": "data:image/png;base64," + base64.b64encode(PNG).decode()})
    assert users.get("admin@example.com").avatar_bytes == PNG
    r = admin.get("/avatar/admin@example.com")
    assert r.status_code == 200 and r.data == PNG and r.mimetype == "image/png"
    assert "max-age" in r.headers["Cache-Control"]
    assert 'class="photo"' in admin.get("/account").get_data(as_text=True)
    admin.post("/account", data={"action": "avatar_remove"})
    assert not users.get("admin@example.com").avatar


LOGO = PNG + b"0" * 200  # big enough not to look like a blank placeholder


def test_avatar_endpoint_falls_back_gravatar_then_company_logo(admin, app):
    from arkmail.avatars import AvatarCache, logo_domains

    calls = []

    class Fake(AvatarCache):
        def _get(self, url, params):
            calls.append(url)
            if "gravatar.com" in url:
                return (("image/png", PNG), 60) if "friend" in url or False else (None, 60)
            if "github.com" in url:
                return ("image/x-icon", LOGO), 60
            return None, 60

    fake = Fake()
    app.extensions["pictures"] = fake
    # No Gravatar for this one, but a company logo exists.
    r = admin.get("/avatar/noreply@github.com")
    assert r.status_code == 200 and r.mimetype == "image/x-icon" and r.data == LOGO
    assert admin.get("/avatar/other@github.com").status_code == 200  # domain logo is cached across addresses
    assert sum("duckduckgo" in c for c in calls) == 1
    # Personal providers get no logo: the initial letter is shown instead.
    assert admin.get("/avatar/someone@gmail.com").status_code == 404
    assert not any("gmail.com" in c and "duckduckgo" in c for c in calls)
    assert admin.get("/avatar/not-an-address").status_code == 404
    # Switches
    app.extensions["settings"].update({"avatars_logos": "off", "avatars_gravatar": "off"})
    assert admin.get("/avatar/new@github.com").status_code == 404
    assert logo_domains("a@mail.shop.co.uk") == ["mail.shop.co.uk", "shop.co.uk"]
    assert logo_domains("a@gmail.com") == [] and logo_domains("a@example.com", own_domain="example.com") == []


def test_html_signature_is_sanitised_and_sent_in_both_parts(admin, app):
    from arkmail.blueprints.mail import _with_html_signature
    from arkmail.security import html_to_text, sanitize_signature

    clean = sanitize_signature(
        '<b>Ann</b><script>x()</script><style>*{display:none}</style><a href="https://a.io" onclick="x()">site</a>'
    )
    assert "<script" not in clean and "<style" not in clean and "onclick" not in clean and "<b>Ann</b>" in clean
    assert html_to_text(clean) == "Ann" + "site (https://a.io)"
    text, html_out = _with_html_signature("Hi\n\nOn 2026-01-01 10:00 UTC, bob wrote:\n> yo", clean)
    assert text.index("-- \nAnn") < text.index("On 2026-01-01")
    assert html_out.index("<b>Ann</b>") < html_out.index("On 2026-01-01")
    app.extensions["users"].set_signature("admin@example.com", "<b>Ann</b>", True)
    assert app.extensions["users"].get("admin@example.com").signature_html
    page = admin.get("/compose").get_data(as_text=True)
    assert "Add my signature" in page and "<b>Ann</b>" in page
    assert "<b>Ann</b>" not in page.split("<textarea", 1)[1].split("</textarea>")[0]


def test_slow_picture_lookup_does_not_hold_the_request(app, admin):
    import threading
    import time

    from arkmail.avatars import AvatarCache

    release = threading.Event()

    class Slow(AvatarCache):
        def _get(self, url, params):
            release.wait(5)
            return ("image/png", PNG), 60

    app.extensions["pictures"] = slow = Slow()
    started = time.monotonic()
    r = admin.get("/avatar/new@someshop.com")
    assert time.monotonic() - started < 3 and r.status_code == 404 and r.headers["Cache-Control"] == "no-store"
    release.set()
    for _ in range(50):  # the background lookup finishes and the next request is served from the cache
        r = admin.get("/avatar/new@someshop.com")
        if r.status_code == 200:
            break
        time.sleep(0.1)
    assert r.status_code == 200 and slow
