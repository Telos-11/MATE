"""Loopback access, cancellation and launcher integration for the guided sign-in API."""

from unittest.mock import AsyncMock

import httpx
import pytest

import launch
from mate.server import Access, make_app


@pytest.mark.asyncio
async def test_login_session_boundaries(tmp_path, monkeypatch):
    origin = "http://127.0.0.1:7766"
    auth = Access()
    app = make_app(tmp_path, tmp_path, "http://127.0.0.1:11434", 7766, auth)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=origin,
        headers={"Origin": origin, "X-Mate": "1"},
    ) as c:
        route = "/api/providers/copilot/login"
        assert (await c.get(route)).status_code == 401
        assert (await c.post(route)).status_code == 401
        assert (await c.post("/api/unlock", json={"code": auth.issue()})).is_success
        assert (await c.post(route, headers={"Origin": "null"})).status_code == 403
        assert (await c.get(route, headers={"X-Mate": "0"})).status_code == 403
        assert (await c.get("/api/providers/ollama/login")).status_code == 409
        assert (await c.post("/api/providers/ollama/login/cancel")).status_code == 409
        assert (await c.get(route)).json()["state"] == "idle"
        states = {"copilot": {"state": "idle"}, "claude": {"state": "idle"}}

        async def begin(provider):
            states[provider] = {
                "state": "waiting",
                "code": "ABCD-1234" if provider == "copilot" else "",
            }
            return states[provider]

        async def cancel(provider):
            states[provider] = {"state": "cancelled"}

        signin = app.state.signins
        start = AsyncMock(side_effect=begin)
        monkeypatch.setattr(signin, "start", start)
        monkeypatch.setattr(signin, "snapshot", lambda p: states[p])
        monkeypatch.setattr(signin, "cancel", cancel)
        assert (await c.post(route)).json()["state"] == "waiting"
        assert (await c.post(route)).json()["code"] == "ABCD-1234"
        start.assert_awaited_once()
        assert (await c.post("/api/providers/claude/login")).json()[
            "state"
        ] == "waiting"
        assert (await c.get(route)).headers["cache-control"] == "no-store"
        assert "ABCD-1234" not in (await c.get("/api/providers")).text
        assert (
            await c.post("/api/test", json={"provider": "copilot", "model": "auto"})
        ).status_code == 409
        assert (await c.post(route + "/cancel")).json() == {"state": "cancelled"}
        assert (await c.get("/api/providers/claude/login")).json()["state"] == "waiting"
        await c.post("/api/lock")
        assert (await c.get(route)).status_code == 401


def test_direct_connections_launcher(monkeypatch):
    opened = []
    monkeypatch.setattr(launch, "SILENT", False)
    monkeypatch.setattr(launch.sys, "argv", ["MATE.exe", "--connections"])
    monkeypatch.setattr(
        launch.webbrowser, "open", lambda url: opened.append(url) or True
    )
    launch.show(7420, "test-code")
    assert opened == ["http://127.0.0.1:7420/#pair=test-code&connections=1"]
