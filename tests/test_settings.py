import pytest

from arkmail import create_app
from arkmail.config import BootstrapFile
from arkmail.settings import BOOT_VARS, FIELDS, Settings, SettingsError
from arkmail.storage import StorageError


def make(env=None, tmp=None):
    return Settings(env or {}, BootstrapFile(str(tmp), disabled=tmp is None))


def test_defaults_and_env_layering(tmp_path):
    s = make({"PAGE_SIZE": "40", "KEEPALIVE_INTERVAL_SECONDS": "300"}, tmp_path)
    assert s.page_size == 40 and s.keepalive_interval == 300
    assert s.resolve("page_size")[1] == "env" and s.resolve("session_days") == (7, "default")
    assert s.min_password_length == 8


def test_domain_is_derived_from_the_public_url(tmp_path):
    assert make({"RENDER_EXTERNAL_URL": "https://ark-mail.onrender.com"}, tmp_path).mail_domain == "ark-mail.onrender.com"
    assert make({}, tmp_path).mail_domain == "localhost"
    assert make({"MAIL_DOMAIN": "@Example.COM"}, tmp_path).mail_domain == "example.com"


def test_storage_defaults_to_github_once_repo_and_token_exist(tmp_path):
    assert make({}, tmp_path).storage_backend == "file"
    s = make({"GITHUB_STORAGE_REPO": "https://github.com/me/data.git", "GITHUB_STORAGE_TOKEN": "t"}, tmp_path)
    assert s.storage_backend == "github" and s.github_repo == "me/data"


def test_dashboard_value_wins_over_env_and_untouched_fields_stay_on_env(app):
    s = app.extensions["settings"]
    assert s.update({"page_size": "50", "app_name": s.app_name}) == {"page_size"}
    assert s.page_size == 50 and s.resolve("app_name")[1] == "default"
    s.update({}, reset={"page_size"})
    assert s.resolve("page_size") == (25, "default")


def test_validation_rejects_bad_values(app):
    s = app.extensions["settings"]
    with pytest.raises(SettingsError) as exc:
        s.update({"min_password_length": "4", "theme_color": "blue", "public_url": "nope", "mail_domain": "not a domain"})
    assert set(exc.value.errors) == {"min_password_length", "theme_color", "public_url", "mail_domain"}
    assert s.min_password_length == 8


def test_blank_secret_keeps_value_and_clear_removes_it(app):
    s = app.extensions["settings"]
    s.update({"resend_api_key": "re_new"})
    s.update({"resend_api_key": ""})
    assert s.resend_api_key == "re_new"
    s.update({"resend_api_key": ""}, clear={"resend_api_key"})
    assert s.resolve("resend_api_key")[1] == "env"  # falls back to the environment value


def test_failed_save_rolls_back(app, storage):
    s = app.extensions["settings"]
    storage.fail = True
    with pytest.raises(StorageError):
        s.update({"page_size": "60"})
    assert s.page_size == 25


def test_bootstrap_fields_are_kept_locally(app, tmp_path):
    s = app.extensions["settings"]
    s.update({"github_branch": "data"})
    assert s.github_branch == "data"
    assert "github_branch" not in app.extensions["state"].data["settings"]
    assert (tmp_path / "bootstrap.json").exists()


def test_every_field_and_boot_var_is_documented():
    doc = open("docs/CONFIGURATION.md", encoding="utf-8").read()
    for f in FIELDS:
        assert f"`{f.env_name}`" in doc, f.env_name
    for name, _ in BOOT_VARS:
        assert f"`{name}`" in doc, name


def test_settings_survive_a_restart(env, storage):
    first = create_app(env, storage, start_background=False)
    first.extensions["settings"].update({"app_name": "Postbox"})
    second = create_app(env, storage, start_background=False)
    assert second.extensions["settings"].app_name == "Postbox"


def test_configuration_doc_is_up_to_date():
    import importlib.util
    import pathlib

    spec = importlib.util.spec_from_file_location("build_docs", pathlib.Path("scripts/build_docs.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert open("docs/CONFIGURATION.md", encoding="utf-8").read() == mod.build(), "run: uv run python scripts/build_docs.py"
