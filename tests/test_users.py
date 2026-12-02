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
    with pytest.raises(UserError):
        users.delete("admin@example.com")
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
