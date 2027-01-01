"""Saved team preferences are independent of browser sessions and run approval."""

import json
from uuid import uuid4

import httpx
import pytest

from mate.domain import RequestPlan
from mate.server import Access, make_app
from mate.store import Store

pytestmark = pytest.mark.asyncio
TEAM = {
    "members": [
        {"provider": provider, "model": model, "effort": effort, "specialty": specialty}
        for provider, model, effort, specialty in (
            ("codex", "custom-lead", "xhigh", "Auto"),
            ("agy", "design", "low", "Design"),
            ("ollama", "absent:7b", "default", "Engineering"),
            ("codex", "custom-lead", "medium", "Research"),
            ("claude_local", "gemma3:4b", "default", "Auto"),
            ("copilot_local", "gemma3:4b", "default", "Quality"),
        )
    ],
    "limit": 7,
}


def client(home, access, port=7420):
    app = make_app(home, home, "http://127.0.0.1:11434", port, access)
    origin = f"http://127.0.0.1:{port}"
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=origin,
        headers={"Origin": origin, "X-Mate": "1"},
    )


async def test_saved_team_survives_new_service_and_browser(tmp_path):
    access = Access()
    async with client(tmp_path, access) as c:
        assert (await c.get("/api/team")).status_code == 401
        assert (await c.get("/api/skills")).status_code == 401
        assert (await c.get("/api/skills/download/all")).status_code == 401
        assert (await c.put("/api/team", json=TEAM)).status_code == 401
        (await c.post("/api/unlock", json={"code": access.issue()})).raise_for_status()
        for header in ({"Origin": "null"}, {"X-Mate": "0"}):
            assert (
                await c.put("/api/team", json=TEAM, headers=header)
            ).status_code == 403
        assert (await c.get("/api/team")).json() == {"team": None}
        assert len((await c.get("/api/skills")).json()) == 28
        assert (await c.get("/api/skills/download/all")).content.startswith(b"PK")
        assert (await c.get("/api/skills/download/unknown")).status_code == 409
        assert (await c.put("/api/team", json=TEAM)).json() == {"team": TEAM}
        assert (await c.get("/api/chats")).json() == []
        await c.post("/api/lock")
        assert (await c.get("/api/team")).status_code == 401

    assert json.loads(Store(tmp_path / "mate.sqlite3").setting("team/v1")) == TEAM
    new_access = Access()
    async with client(tmp_path, new_access, 7499) as c:
        (
            await c.post("/api/unlock", json={"code": new_access.issue()})
        ).raise_for_status()
        response = await c.get("/api/team")
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"team": TEAM}
        replacement = {"members": TEAM["members"][:1], "limit": 1}
        (await c.put("/api/team", json=replacement)).raise_for_status()
        assert (await c.get("/api/team")).json() == {"team": replacement}


async def test_delete_chat_preserves_active_and_other_chats_and_team(tmp_path):
    access = Access()
    async with client(tmp_path, access) as c:
        (await c.post("/api/unlock", json={"code": access.issue()})).raise_for_status()
        (await c.put("/api/team", json=TEAM)).raise_for_status()
        db = Store(tmp_path / "mate.sqlite3")
        sample = {"members": TEAM["members"][:3], "limit": 4}
        target, follow_up, kept, active = (uuid4() for _ in range(4))
        for rid, chat in ((target, None), (follow_up, target), (kept, None)):
            db.submit(RequestPlan(id=rid, chat=chat, prompt="Example", **sample))
            db.finish(str(rid), "done", "Reply")
        db.submit(RequestPlan(id=active, prompt="Still working", **sample))

        assert len((await c.get(f"/api/chats/{target}")).json()) == 2
        original = (await c.get(f"/api/chats/{kept}")).json()
        assert (await c.delete(f"/api/chats/{active}")).status_code == 409
        assert db.start(str(active))
        assert (await c.delete(f"/api/chats/{active}")).status_code == 409

        (await c.delete(f"/api/chats/{target}")).raise_for_status()
        assert (await c.get(f"/api/chats/{target}")).json() == []
        assert (await c.get(f"/api/chats/{kept}")).json() == original
        history = (await c.get("/api/chats")).json()
        assert {row["chat"]: row["state"] for row in history} == {
            str(kept): "done",
            str(active): "running",
        }
        assert (await c.get("/api/team")).json() == {"team": TEAM}


async def test_bad_team_does_not_overwrite_previous_selection(tmp_path):
    access = Access()
    async with client(tmp_path, access) as c:
        (await c.post("/api/unlock", json={"code": access.issue()})).raise_for_status()
        (await c.put("/api/team", json=TEAM)).raise_for_status()
        lead = TEAM["members"][0]
        for invalid in (
            {"members": []},
            {"members": [lead, lead]},
            {"members": TEAM["members"] + [{"provider": "agy", "model": "extra"}]},
            {"members": [{"provider": "claude_local", "model": "auto"}]},
            {"members": [dict(lead, key="secret")]},
            {"members": [dict(lead, model="invalid model")]},
            {"members": [dict(lead, provider="invalid")]},
            {"members": [dict(lead, effort="unsupported")]},
            {"members": [dict(lead, specialty="unsupported")]},
            {"limit": 6},
            {"limit": 19},
            {"prompt": "secret"},
            {"native": True},
        ):
            response = await c.put("/api/team", json=TEAM | invalid)
            assert response.status_code == 422
            assert "secret" not in response.text
        assert (await c.get("/api/team")).json() == {"team": TEAM}


async def test_eight_specialists_can_be_saved_and_used_but_nine_cannot(tmp_path):
    members = [TEAM["members"][0]] + [
        {
            "provider": "ollama",
            "model": f"model:{n}",
            "effort": "default",
            "specialty": "Auto",
        }
        for n in range(1, 10)
    ]
    full = {"members": members[:9], "limit": 10}
    excess = {"members": members, "limit": 11}
    access = Access()
    async with client(tmp_path, access) as c:
        (await c.post("/api/unlock", json={"code": access.issue()})).raise_for_status()
        assert (await c.put("/api/team", json=full)).json() == {"team": full}
        assert (await c.put("/api/team", json=excess)).status_code == 422
        assert (await c.get("/api/team")).json() == {"team": full}
        plan = RequestPlan(id=uuid4(), prompt="Plan", **full)
        assert len(plan.members) == 9
        request = dict(id=str(uuid4()), prompt="Plan", **excess)
        assert (await c.post("/api/runs", json=request)).status_code == 422
        assert (await c.get("/api/chats")).json() == []


@pytest.mark.parametrize("bad", [b"\xff", b'{"members":[],"limit":1}', b"{}", b"null"])
async def test_malformed_setting_is_ignored_and_replaceable(tmp_path, bad):
    Store(tmp_path / "mate.sqlite3").save("team/v1", bad)
    access = Access()
    async with client(tmp_path, access) as c:
        (await c.post("/api/unlock", json={"code": access.issue()})).raise_for_status()
        assert (await c.get("/api/team")).json() == {"team": None}
        (await c.put("/api/team", json=TEAM)).raise_for_status()
        assert (await c.get("/api/team")).json() == {"team": TEAM}
