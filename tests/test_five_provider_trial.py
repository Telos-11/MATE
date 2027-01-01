"""Exercise MATE's complete five-member handoff with deterministic provider doubles."""

import asyncio
import io
import json
import zipfile
from uuid import uuid4

import httpx
import pytest

from mate.domain import Member, Problem, RequestPlan
from mate.server import Access, make_app
from team_trial import DELIVERABLES, TEAM, all_contributed


@pytest.mark.asyncio
@pytest.mark.parametrize("hybrid", [False, True])
@pytest.mark.parametrize("unavailable", [None, 2, 3])
async def test_one_request_and_handoffs(tmp_path, monkeypatch, unavailable, hybrid):
    team = TEAM
    if hybrid:
        team = [
            *TEAM[:2],
            Member(provider="ollama", model="glm4:9b", specialty="Engineering"),
            Member(provider="ollama", model="deepseek-r1:8b", specialty="Quality"),
            TEAM[4],
        ]
        assert len({member.model for member in team[2:]}) == 3
    assert team[0].provider == "codex"
    access = Access()
    app = make_app(tmp_path, tmp_path, "http://127.0.0.1:11434", 7420, access)
    engine = app.state.engine
    plan = RequestPlan(
        id=uuid4(),
        prompt="Create a minimal project for a test.",
        mode="code",
        members=team,
        limit=6,
        brief={"Audience": "Small creative studios"},
    )
    requests = []
    arrived = asyncio.Event()
    results = {
        "index.html": "<html></html>",
        "app.py": "print(1)",
        "test_app.py": "assert 1",
        "README.md": "Test only",
    }
    assert set(results) == DELIVERABLES
    layout = {
        "contract": "Use /api/tasks",
        "criteria": ["Project structure", "Coverage"],
        "tasks": [
            {
                "slot": slot,
                "prompt": f"Produce {name}",
                "reason": f"Matches {team[slot].specialty}",
                "owns": [name],
            }
            for slot, name in enumerate(results, 1)
        ],
    }

    async def reply(member, prompt, **kw):
        slot = team.index(member)
        requests.append(slot)
        assert kw.get("workspace") is None and kw["structured"]
        payload = json.loads(prompt.rsplit("\n\n", 1)[1])
        assert payload["brief"] == plan.brief
        if len(requests) == 1:
            assert slot == 0
            assert [s["model"] for s in payload["specialists"]] == [
                m.model for m in team[1:]
            ]
            return json.dumps(layout)
        assert payload["contract"] == layout["contract"]
        if slot:
            task = layout["tasks"][slot - 1]
            assert payload["assignment"] == task["prompt"]
            assert payload["owns"] == task["owns"]
            if len(requests) == len(team):
                arrived.set()
            await asyncio.wait_for(arrived.wait(), 2)
            if slot == unavailable:
                raise Problem("Provider unavailable")
            filename = task["owns"][0]
            return json.dumps({filename: results[filename]})
        assert unavailable is None
        assert payload["files"] == results
        assert payload["criteria"] == layout["criteria"]
        return json.dumps(
            {
                "scores": [
                    {
                        "criterion": "Project structure",
                        "score": 90,
                        "evidence": "All four files exist.",
                    },
                    {
                        "criterion": "Coverage",
                        "score": 10,
                        "evidence": "Only one assertion.",
                    },
                ],
                "suggestions": ["Add tests for errors."],
            }
        )

    monkeypatch.setattr(engine.hub, "check", lambda _: None)
    monkeypatch.setattr(engine.hub, "call", reply)
    url = "http://127.0.0.1:7420"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=url,
        headers={"Origin": url, "X-Mate": "1"},
    ) as client:
        assert (
            await client.post("/api/unlock", json={"code": access.issue()})
        ).is_success
        response = await client.post("/api/runs", json=plan.model_dump(mode="json"))
        response.raise_for_status()
        rid = response.json()["chat"]
        assert rid == str(plan.id)
        await asyncio.gather(*list(engine.tasks.values()))
        turns = (await client.get("/api/chats/" + rid)).json()
        assert len(turns) == 1
        turn = turns[0]
        assert requests[0] == 0 and sorted(requests[1:5]) == [1, 2, 3, 4]
        assert all_contributed(turn) == (unavailable is None)
        download = await client.get("/api/runs/" + rid + "/download")
        if unavailable is not None:
            assert "review" not in turn
            assert turn["state"] == "failed" and turn["used"] == len(requests) == 5
            assert "Provider unavailable" in turn["error"]
            assert [s["member"] for s in turn["steps"] if s["state"] == "failed"] == [
                unavailable
            ]
            assert not turn["files"] and not turn["answer"]
            assert download.status_code == 409
            assert not (await client.get("/api/library")).json()
            return
        assert turn["state"] == "done" and turn["used"] == len(requests) == 6
        assert requests[-1] == 0
        assert turn["review"]["overall"] == 50
        assert turn["review"]["tasks"] == layout["tasks"]
        assert turn["review"]["digest"] in turn["answer"]
        assert turn["review"]["scores"][1]["evidence"] == "Only one assertion."
        assert "50/100" in turn["answer"] and "Add tests for errors." in turn["answer"]
        assert not all_contributed({**turn, "steps": turn["steps"][:-1]})
        download.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
            assert {
                name: archive.read(name).decode() for name in archive.namelist()
            } == results
        assert (await client.delete("/api/chats/" + rid)).is_success
        with engine.db.tx(False) as conn:
            assert not conn.execute("SELECT * FROM reviews").fetchall()
