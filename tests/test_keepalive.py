import threading

import httpx

import arkmail.keepalive as mod
from arkmail.keepalive import KeepAlive


def test_keepalive_loop_pings_and_records(monkeypatch):
    hit = threading.Event()
    transport = httpx.MockTransport(lambda r: (hit.set(), httpx.Response(200))[1])
    real = httpx.Client
    monkeypatch.setattr(mod.httpx, "Client", lambda **kw: real(transport=transport, **kw))
    ka = KeepAlive()
    ka.configure(True, "https://x.example", 0.05)
    try:
        assert hit.wait(2) and ka.running
        assert ka.url == "https://x.example/healthz"
    finally:
        ka.stop()


def test_reconfigure_turns_it_off_and_on():
    ka = KeepAlive()
    ka.configure(True, "https://x.example", 600)
    assert ka.running
    ka.configure(False, "https://x.example", 600)
    assert not ka.running
    ka.configure(True, "", 600)
    assert not ka.running  # nothing to ping


def test_ping_now_reports_failure(monkeypatch):
    transport = httpx.MockTransport(lambda r: httpx.Response(503))
    real = httpx.Client
    monkeypatch.setattr(mod.httpx, "Client", lambda **kw: real(transport=transport, **kw))
    ka = KeepAlive()
    ka.configure(False, "https://x.example", 600)
    ka.url = "https://x.example/healthz"
    assert ka.ping_now().startswith("Failed")
