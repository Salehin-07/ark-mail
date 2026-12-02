import pytest

from arkmail import create_app
from arkmail.storage import StorageError


class MemoryStorage:
    description = "memory"

    def __init__(self):
        self.blob = None
        self.fail = False

    def read(self):
        return self.blob

    def write(self, data):
        if self.fail:
            raise StorageError("disk full")
        self.blob = data


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def env(tmp_path):
    return {"DATA_DIR": str(tmp_path), "MAIL_DOMAIN": "example.com", "RESEND_API_KEY": "re_test"}


@pytest.fixture
def app(env, storage):
    app = create_app(env, storage, start_background=False)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, RATELIMIT_ENABLED=False)
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, email="admin@example.com", password="ark"):
    return client.post("/login", data={"email": email, "password": password})


@pytest.fixture
def admin(client):
    assert login(client).status_code == 302
    return client
