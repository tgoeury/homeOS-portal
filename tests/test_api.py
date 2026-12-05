import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.prober import probe_one

R = "homeos-registry"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("PORTAL_DATA_DIR", str(tmp_path))
    return create_app(Settings(), start_background=False)


def feed(app, sid, state, **info):
    reg = app.state.registry
    reg.handle_message(f"{R}/{sid}/info", json.dumps({"name": sid, **info}).encode())
    reg.handle_message(f"{R}/{sid}/state", state.encode())


def test_index_and_static(app):
    with TestClient(app) as c:
        r = c.get("/")
        assert r.status_code == 200 and "HomeOS" in r.text
        assert c.get("/static/portal.js").status_code == 200
        for path in ("homeos/homeos-tokens.css", "homeos/homeos-base.css",
                     "homeos/fonts/rajdhani-600.woff2"):
            assert c.get(f"/static/{path}").status_code == 200, path


def test_health_reports_broker(app):
    with TestClient(app) as c:
        assert c.get("/health").json()["status"] == "degraded"
        app.state.registry.broker_connected = True
        assert c.get("/health").json()["status"] == "ok"


def test_services_listing(app):
    feed(app, "main_dashboard", "online", port=8050, category="dashboard")
    with TestClient(app) as c:
        body = c.get("/api/services").json()
    assert body["host_label"] == "rpi"
    assert [s["id"] for s in body["services"]] == ["main_dashboard"]
    assert body["services"][0]["status"] == "online"


def test_forget_rules(app):
    feed(app, "up", "online")
    feed(app, "down", "offline")
    published = []

    async def fake_forget(sid):
        published.append(sid)

    app.state.bridge.forget = fake_forget
    with TestClient(app) as c:
        assert c.delete("/api/services/nope").status_code == 404
        assert c.delete("/api/services/up").status_code == 409
        assert c.delete("/api/services/down").status_code == 200
    assert published == ["down"]
    assert "down" not in app.state.registry.services


def test_forget_without_broker_is_503(app):
    feed(app, "down", "offline")
    with TestClient(app) as c:
        assert c.delete("/api/services/down").status_code == 503
    assert "down" in app.state.registry.services


def test_hub_keeps_only_latest_snapshot(app):
    hub = app.state.hub
    q = asyncio.Queue()
    hub.listeners.add(q)
    feed(app, "a", "online")
    hub.notify()
    feed(app, "b", "online")
    hub.notify()
    assert q.qsize() == 1
    assert len(json.loads(q.get_nowait())["services"]) == 2


@pytest.mark.parametrize("status,body,ok,degraded", [
    (200, {"status": "ok"}, True, False),
    (200, {"status": "degraded", "detail": "mqtt"}, True, True),
    (200, "plain text", True, False),
    (503, {"status": "ok"}, False, False),
])
def test_probe_one(status, body, ok, degraded):
    def handler(request):
        if isinstance(body, dict):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await probe_one(c, "http://x/health")

    r = asyncio.run(run())
    assert (r.ok, r.degraded) == (ok, degraded)


def test_probe_one_timeout():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await probe_one(c, "http://x/health")

    r = asyncio.run(run())
    assert not r.ok and r.detail == "timeout"
