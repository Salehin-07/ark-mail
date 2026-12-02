import base64
import json

import httpx
import pytest

from arkmail import create_app
from arkmail.config import ConfigError
from arkmail.storage import GitHubStorage, LocalFileStorage, PassphraseStorage, StorageError
from arkmail.storage.build import build_storage
from tests.conftest import MemoryStorage


class FakeGitHub:
    """Just enough of the GitHub API: one repo, one file."""

    def __init__(self, private=True, push=True):
        self.private, self.push, self.content, self.sha, self.writes, self.status = private, push, None, "s0", 0, None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.status:
            return httpx.Response(self.status, json={})
        path = request.url.path
        if path == "/repos/me/data":
            return httpx.Response(200, json={"private": self.private, "permissions": {"push": self.push}})
        if path == "/repos/me/missing":
            return httpx.Response(404, json={})
        if request.method == "GET":
            if self.content is None:
                return httpx.Response(404, json={})
            return httpx.Response(
                200, json={"sha": self.sha, "encoding": "base64", "content": base64.b64encode(self.content).decode()}
            )
        body = json.loads(request.content)
        if self.content is not None and body.get("sha") != self.sha:
            return httpx.Response(409, json={})
        self.content, self.writes = base64.b64decode(body["content"]), self.writes + 1
        self.sha = f"s{self.writes}"
        return httpx.Response(200, json={"content": {"sha": self.sha}})


def gh(fake, repo="me/data"):
    return GitHubStorage(repo, "tok", "main", "x.json", transport=httpx.MockTransport(fake))


def test_local_storage_roundtrip(tmp_path):
    s = LocalFileStorage(str(tmp_path))
    assert s.read() is None
    s.write(b"{}")
    assert s.read() == b"{}" and (tmp_path / "state.json").stat().st_mode & 0o777 == 0o600


def test_github_roundtrip_and_stale_sha_retry():
    fake = FakeGitHub()
    s = gh(fake)
    assert s.read() is None
    s.write(b"one")
    s.write(b"two")
    fake.sha, fake.content = "elsewhere", b"changed"  # somebody else wrote: our sha is stale
    s.write(b"three")
    assert fake.content == b"three"


def test_github_errors_are_human():
    for status, text in ((401, "rejected"), (403, "not allowed")):
        fake = FakeGitHub()
        fake.status = status
        with pytest.raises(StorageError, match=text):
            gh(fake).read()
    with pytest.raises(StorageError, match="not found"):
        gh(FakeGitHub(), "me/missing").inspect()
    with pytest.raises(StorageError, match="not write"):
        gh(FakeGitHub(push=False)).inspect()


def test_encryption_roundtrip_wrong_passphrase_and_mode_switching():
    inner = MemoryStorage()
    on = {"v": True}
    store = PassphraseStorage(inner, "correct horse", lambda: on["v"])
    store.write(b'{"a":1}')
    assert inner.blob.startswith(b"ARKENC1") and b"a" not in inner.blob[23:30] and store.read() == b'{"a":1}'
    assert "(encrypted)" in store.description
    with pytest.raises(StorageError, match="STORAGE_PASSPHRASE"):
        PassphraseStorage(inner, "wrong", lambda: True).read()
    on["v"] = False  # admin switches encryption off: next write is plain, and both formats stay readable
    store.write(b'{"a":2}')
    assert inner.blob == b'{"a":2}' and store.read() == b'{"a":2}' and "(encrypted)" not in store.description
    on["v"] = True
    store.write(b'{"a":3}')
    assert PassphraseStorage(inner, "correct horse").read() == b'{"a":3}'


def test_no_passphrase_means_no_encryption_layer(tmp_path):
    assert isinstance(build_storage(backend="file", data_dir=str(tmp_path)), LocalFileStorage)
    assert isinstance(build_storage(backend="file", data_dir=str(tmp_path), passphrase="x"), PassphraseStorage)


def test_public_repo_is_not_force_encrypted(monkeypatch):
    fake = FakeGitHub(private=False)
    monkeypatch.setattr("arkmail.storage.build.GitHubStorage", lambda *a, **k: gh(fake))
    storage = build_storage(backend="github", data_dir=".", repo="me/data", token="t")
    assert isinstance(storage, GitHubStorage) and storage.private is False


def test_encrypted_data_without_a_passphrase_locks_with_an_explanation(tmp_path):
    inner = MemoryStorage()
    PassphraseStorage(inner, "pw").write(b'{"users":{}}')
    app = create_app({"DATA_DIR": str(tmp_path)}, inner, start_background=False)
    r = app.test_client().get("/")
    assert r.status_code == 503 and b"STORAGE_PASSPHRASE" in r.data


def test_passphrase_in_env_encrypts_everything_and_the_toggle_works(tmp_path):
    env = {"DATA_DIR": str(tmp_path), "MAIL_DOMAIN": "example.com", "STORAGE_PASSPHRASE": "pw"}
    app = create_app(env, start_background=False)  # real wiring: local file + passphrase layer + live toggle
    app.config.update(WTF_CSRF_ENABLED=False, RATELIMIT_ENABLED=False)
    c = app.test_client()
    c.post("/login", data={"email": "admin@example.com", "password": "ark"})
    blob = lambda: (tmp_path / "state.json").read_bytes()  # noqa: E731
    assert blob().startswith(b"ARKENC1")  # on by default once a passphrase exists
    c.post("/admin/storage", data={"storage_backend": "file", "storage_encrypt": ["0"], "action": "save"})
    assert blob().startswith(b"{")
    c.post("/admin/storage", data={"storage_backend": "file", "storage_encrypt": ["0", "1"], "action": "save"})
    assert blob().startswith(b"ARKENC1")
    assert create_app(env, start_background=False).extensions["users"].root().email == "admin@example.com"
    assert (
        create_app({k: v for k, v in env.items() if k != "STORAGE_PASSPHRASE"}, start_background=False)
        .test_client()
        .get("/")
        .status_code
        == 503
    )


def test_toggle_is_disabled_without_a_passphrase(admin):
    page = admin.get("/admin/storage").data
    assert b"STORAGE_PASSPHRASE" in page and b"disabled" in page


def test_github_backend_without_credentials_is_a_config_error():
    with pytest.raises(ConfigError):
        build_storage(backend="github", data_dir=".")


def test_missing_github_credentials_fall_back_to_the_file_backend(tmp_path):
    env = {"DATA_DIR": str(tmp_path), "GITHUB_STORAGE_REPO": "me/data"}  # no token
    assert create_app(env, start_background=False).test_client().get("/healthz").status_code == 200


def test_locked_app_serves_503_and_healthz(tmp_path, monkeypatch):
    def broken(**kw):
        raise StorageError("The stored data is encrypted, but STORAGE_PASSPHRASE is missing or wrong.")

    monkeypatch.setattr("arkmail.app.build_storage", broken)
    c = create_app({"DATA_DIR": str(tmp_path)}, start_background=False).test_client()
    r = c.get("/")
    assert r.status_code == 503 and b"STORAGE_PASSPHRASE" in r.data
    assert c.get("/healthz").status_code == 200


def test_ignore_bootstrap_recovers_from_a_bad_saved_connection(tmp_path):
    (tmp_path / "bootstrap.json").write_text(
        json.dumps({"storage_backend": "github", "github_repo": "me/data", "github_token": "t"})
    )
    app = create_app({"DATA_DIR": str(tmp_path), "IGNORE_BOOTSTRAP": "1"}, start_background=False)
    assert app.test_client().get("/login").status_code == 200


# -- dashboard: switching storage --------------------------------------------------------------------
def patch_github(monkeypatch, fake):
    monkeypatch.setattr("arkmail.storage.build.GitHubStorage", lambda repo, *a, **k: gh(fake, repo))


FORM = {
    "storage_backend": "github",
    "github_repo": "me/data",
    "github_token": "tok",
    "github_branch": "main",
    "github_path": "x.json",
    "action": "save",
}


def test_switching_to_an_empty_repo_copies_data_there(admin, app, monkeypatch, tmp_path):
    fake = FakeGitHub(private=True)
    patch_github(monkeypatch, fake)
    app.extensions["users"].create("bob@example.com", "bob-password-1")
    r = admin.post("/admin/storage", data=FORM)
    assert r.status_code == 302
    assert b"bob@example.com" in fake.content and "me/data" in app.extensions["storage"].description
    assert app.extensions["settings"].storage_backend == "github"
    assert json.loads((tmp_path / "bootstrap.json").read_text())["github_repo"] == "me/data"


def test_test_button_changes_nothing(admin, app, monkeypatch):
    fake = FakeGitHub()
    patch_github(monkeypatch, fake)
    r = admin.post("/admin/storage", data={**FORM, "action": "test"}, follow_redirects=True)
    assert b"Connected" in r.data and fake.writes == 0 and app.extensions["settings"].storage_backend == "file"


def test_existing_data_requires_an_explicit_choice(admin, app, monkeypatch):
    fake = FakeGitHub()
    fake.content = json.dumps(
        {"version": 2, "users": {"old@example.com": {"password_hash": "x", "role": "admin", "root": True}}}
    ).encode()
    patch_github(monkeypatch, fake)
    r = admin.post("/admin/storage", data=FORM)
    assert (
        r.status_code == 200 and b"already has Ark Mail data" in r.data and app.extensions["settings"].storage_backend == "file"
    )
    admin.post("/admin/storage", data={**FORM, "existing": "replace"})
    assert b"admin@example.com" in fake.content


def test_adopting_remote_data_replaces_local_and_signs_out(admin, app, monkeypatch):
    fake = FakeGitHub()
    fake.content = json.dumps(
        {"version": 2, "users": {"old@example.com": {"password_hash": "x", "role": "admin", "root": True}}}
    ).encode()
    patch_github(monkeypatch, fake)
    r = admin.post("/admin/storage", data={**FORM, "existing": "use"})
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert app.extensions["users"].get("old@example.com")


def test_bad_repo_is_reported_and_nothing_changes(admin, app, monkeypatch):
    patch_github(monkeypatch, FakeGitHub())
    r = admin.post("/admin/storage", data={**FORM, "github_repo": "me/missing"})
    assert r.status_code == 200 and b"was not found" in r.data and app.extensions["settings"].storage_backend == "file"


def test_failed_write_leaves_state_unchanged(admin, app, storage):
    storage.fail = True
    r = admin.post("/admin/users", data={"local": "carol", "password": "carol-password-1"})
    assert r.status_code == 302 and app.extensions["users"].get("carol@example.com") is None
