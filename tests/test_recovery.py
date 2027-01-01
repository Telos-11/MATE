"""Save model replies and resume only unfinished work within the agreed allowance."""

import asyncio
import json
import time
from uuid import uuid4

import pytest

from mate.domain import (
    BadOutput,
    ConnectionFailed,
    Member,
    Problem,
    RateLimited,
    RequestPlan,
)
from mate.engine import Engine
from mate.store import Store


class Hub:
    def __init__(self, root):
        self.work = self.tools = root
        self.called = []
        self.errors = {}

    def check(self, m):
        pass

    async def call(self, m, prompt, **kw):
        data = json.loads(prompt.rsplit("\n\n", 1)[-1])
        title = (
            "plan"
            if "specialists" in data
            else "score"
            if "draft_sha256" in data
            else data["assignment"]
        )
        self.called.append((m.model, title))
        if self.errors.get(title):
            raise self.errors.pop(title)
        if title == "plan":
            return json.dumps(
                {
                    "contract": "Short advice",
                    "criteria": ["price", "quality"],
                    "tasks": [
                        {"slot": i, "prompt": text, "reason": "Fits", "owns": []}
                        for i, text in enumerate(["price", "quality"], 1)
                    ],
                }
            )
        if title == "score":
            return json.dumps(
                {
                    "scores": [
                        {"criterion": t, "score": 80, "evidence": "In reply"}
                        for t in ("price", "quality")
                    ],
                    "suggestions": [],
                }
            )
        return "private work " + title


def setup(tmp_path, limit=5):
    hub = Hub(tmp_path)
    plan = RequestPlan(
        id=uuid4(),
        mode="ask",
        prompt="Compare them",
        backups=True,
        limit=limit,
        members=[
            Member(provider=p, model=m)
            for p, m in (("codex", "lead"), ("ollama", "a"), ("ollama", "b"))
        ],
    )
    return Engine(Store(tmp_path / "test.db"), hub), plan


async def run(e, p):
    rid = e.submit(p)
    await e.tasks[rid]
    return e.db.conversation(rid)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "problem", [BadOutput("hit output limit"), ConnectionFailed("offline")]
)
async def test_same_team_backup_preserves_all_other_assignments(tmp_path, problem):
    e, p = setup(tmp_path)
    e.hub.errors["price"] = problem
    row = await run(e, p)
    assert row["state"] == "done", row["error"]
    assert row["used"] == 5
    assert ("b", "price") in e.hub.called and ("b", "quality") in e.hub.called
    assert row["review"]["actors"]["1"] == 2
    assert e.db.progress(row["id"])[0] == {}
    assert [i["state"] for i in row["steps"]].count("failed") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["plan", "quality", "score"])
async def test_quota_resumes_same_request_after_restart(tmp_path, title):
    e, p = setup(tmp_path)
    reset = time.time() + 1800
    e.hub.errors[title] = RateLimited("Credits", reset)
    row = await run(e, p)
    rid = row["id"]
    assert row["state"] == "paused" and row["resume_at"] == reset, row
    assert "private work" not in json.dumps(row)
    assert not e.db.due()
    e = Engine(Store(e.db.path), e.hub)
    with pytest.raises(Problem):
        e.resume(rid, automatic=True)
    with e.db.tx() as c:
        c.execute("UPDATE recovery SET wake=1")
    assert e.db.due() == [rid]
    e.resume(rid, automatic=True)
    with pytest.raises(Problem):
        e.resume(rid)
    await e.tasks[rid]
    done = e.db.conversation(rid)
    assert len(done) == 1 and done[0]["state"] == "done", done
    assert done[0]["used"] == 5
    assert sorted(x[1] for x in e.hub.called) == sorted(
        ["plan", "price", "quality", "score", title]
    )
    assert not e.db.due() and not e.db.progress(rid)[0]


@pytest.mark.asyncio
async def test_no_unapproved_spend_or_new_chat_when_out_of_calls(tmp_path):
    e, p = setup(tmp_path, limit=4)
    e.hub.errors["price"] = Problem("offline")
    row = await run(e, p)
    rid = row["id"]
    assert row["state"] == "paused" and row["extra"] == 1 and row["saved_steps"] == 2, (
        row
    )
    assert len(e.hub.called) == 3
    with pytest.raises(Problem):
        e.resume(rid)
    with pytest.raises(Problem):
        e.resume(rid, 2)
    with pytest.raises(Problem):
        e.submit(p.model_copy(update={"chat": p.id, "id": uuid4()}))
    e.resume(rid, 1)
    await e.tasks[rid]
    row = e.db.conversation(rid)[0]
    assert row["state"] == "done" and row["budget"] == row["used"] == 5, row
    assert e.hub.called[-2:] == [("b", "price"), ("lead", "score")]
    assert not e.db.submit(p)


@pytest.mark.asyncio
async def test_cancel_discards_checkpoints_and_prevents_wake(tmp_path):
    e, p = setup(tmp_path)
    e.hub.errors["score"] = RateLimited("Limited", 1)
    row = await run(e, p)
    rid = row["id"]
    assert len(e.db.progress(rid)[0]) == 3
    e.stop(rid)
    assert not e.db.due() and not e.db.progress(rid)[0]
    with pytest.raises(Problem):
        e.resume(rid)
    e.db.delete(rid)
    with e.db.tx(False) as c:
        for table in ["recovery", "attempts", "steps", "checkpoints"]:
            assert not c.execute("SELECT 1 FROM " + table).fetchone()


def test_only_failed_test_evidence_can_reach_next_builder(tmp_path):
    e, p = setup(tmp_path)
    db = e.db
    rid = str(p.id)
    db.submit(p)
    db.start(rid)
    for key, note, member in [
        ("a", "Private provider message", 1),
        (
            "b",
            "Browser test failed. Filter by each field and clear the search did not complete.",
            2,
        ),
        (
            "c",
            "The isolated server could not return an empty JSON list on the collection GET.",
            2,
        ),
        (
            "c",
            "The isolated server could not keep saved rows after restarting the server.",
            1,
        ),
    ]:
        step = db.reserve(rid, key, member, name=key)
        db.result(step, "failed", note)
    assert db.last_check(rid, "a") == ""
    assert "Filter by each field" in db.last_check(rid, "b")
    assert db.backend_progress(rid, "c") == {1: 5, 2: 1}


@pytest.mark.asyncio
async def test_monitor_automatically_continues_only_due_jobs(tmp_path, monkeypatch):
    e, p = setup(tmp_path)
    e.hub.errors["score"] = RateLimited("Limited", time.time() - 1)
    row = await run(e, p)
    assert row["state"] == "paused"
    sleep = asyncio.sleep
    monkeypatch.setattr("mate.engine.asyncio.sleep", lambda _: sleep(0.01))
    task = asyncio.create_task(e.monitor())
    try:
        async with asyncio.timeout(4):
            while e.db.conversation(row["id"])[0]["state"] != "done":
                await sleep(0.02)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(e.hub.called) == 5
