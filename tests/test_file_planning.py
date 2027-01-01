import json
from uuid import uuid4

import pytest

from mate import manager
from mate.domain import BadOutput, Problem, RateLimited, RequestPlan
from mate.engine import Engine
from mate.store import Store


def plan():
    return {
        "contract": "A uses a numeric id, B uses the same column",
        "criteria": ["works", "simple"],
        "tasks": [
            {
                "slot": 1,
                "prompt": "Build both files",
                "reason": "Data owner",
                "owns": ["a.py", "b.sql"],
            }
        ],
    }


class Local:
    def __init__(self, root):
        self.tools = self.work = root
        self.sent = []
        self.fail = True

    def check(self, member):
        pass

    async def call(self, m, prompt, **kw):
        data = json.loads(prompt.rsplit("\n\n", 1)[1])
        if "specialists" in data:
            self.sent.append("plan")
            return json.dumps(plan())
        if "draft_sha256" in data:
            self.sent.append("score")
            assert sorted(data["files"]) == ["a.py", "b.sql"]
            return json.dumps(
                {
                    "scores": [
                        {"criterion": c, "score": 88, "evidence": "Present"}
                        for c in plan()["criteria"]
                    ],
                    "suggestions": [],
                }
            )
        [name] = data["owns"]
        manager.measure({"prompt_eval_count": 221, "eval_count": 87})
        assert kw["structured"]["required"] == [name]
        self.sent.append(name)
        if self.fail and name == "b.sql":
            self.fail = False
            raise BadOutput(
                "The local model reached its output limit before finishing."
            )
        return json.dumps({name: "x=1" if name == "a.py" else "select 1;"})


@pytest.mark.asyncio
async def test_plan_and_individual_files_survive_budget_and_truncation(tmp_path):
    hub = Local(tmp_path)
    db = Store(tmp_path / "test.db")
    engine = Engine(db, hub)
    p = RequestPlan(
        id=uuid4(),
        mode="code",
        prompt="Build a small two file example",
        backups=True,
        protect_credits=True,
        skill_pack=True,
        limit=3,
        members=[
            {"provider": "codex", "model": "lead"},
            {"provider": "ollama", "model": "local"},
        ],
    )
    rid = engine.submit(p)
    await engine.tasks[rid]
    r = db.conversation(rid)[0]
    assert r["state"] == "paused" and r["extra"] == 1 and r["file_count"] == 2
    assert hub.sent == ["plan"]
    engine.resume(rid, 1)
    await engine.tasks[rid]
    r = db.conversation(rid)[0]
    assert r["state"] == "paused" and r["saved_steps"] == 2 and r["extra"] == 1
    assert hub.sent == ["plan", "a.py", "b.sql"]
    engine.resume(rid, 1)
    await engine.tasks[rid]
    r = db.conversation(rid)[0]
    assert r["state"] == "done", r["error"]
    assert hub.sent == ["plan", "a.py", "b.sql", "b.sql", "score"]
    assert db.local_history()["local"]["code"]["limits"] == 1
    assert r["steps"][1]["generated_tokens"] == 87
    assert r["steps"][2]["prompt_tokens"] == 221
    db.delete(rid)
    with db.tx(False) as c:
        assert not c.execute("SELECT * FROM step_metrics").fetchall()


def test_saved_legacy_groups_and_remote_slots_stay_intact():
    team = [{"provider": "codex"}, {"provider": "ollama"}, {"provider": "claude"}]
    tasks = [*plan()["tasks"], {"slot": 2, "owns": ["one", "two"]}]
    assert manager.file_plan(team, tasks, {}) == {1: ["a.py", "b.sql"]}
    assert manager.file_plan(team, tasks, {"1/1/a.py, b.sql"}) == {}


@pytest.mark.asyncio
async def test_window_fills_between_planning_and_scoring(tmp_path):
    hub = Local(tmp_path)
    hub.fail = False
    checks = []

    async def usage():
        checks.append(True)
        if len(checks) == 2:
            raise RateLimited("At capacity", 1)

    hub.check_usage = usage
    db = Store(tmp_path / "test.db")
    engine = Engine(db, hub)
    p = RequestPlan(
        id=uuid4(),
        mode="code",
        prompt="Two files",
        backups=True,
        protect_credits=True,
        limit=4,
        members=[
            {"provider": "codex", "model": "lead"},
            {"provider": "ollama", "model": "local"},
        ],
    )
    rid = engine.submit(p)
    await engine.tasks[rid]
    r = db.conversation(rid)[0]
    assert r["state"] == "paused" and r["used"] == 3 and r["saved_steps"] == 3
    assert db.due() == [rid]
    engine.resume(rid, automatic=True)
    await engine.tasks[rid]
    r = db.conversation(rid)[0]
    assert r["state"] == "done" and r["used"] == 4 and len(checks) == 3
    assert hub.sent == ["plan", "a.py", "b.sql", "score"]


@pytest.mark.asyncio
async def test_legacy_group_failure_routes_only_missing_files_to_approved_backup(
    tmp_path,
):
    hub = Local(tmp_path)
    hub.fail = False
    db = Store(tmp_path / "test.db")
    engine = Engine(db, hub)
    p = RequestPlan(
        id=uuid4(),
        mode="code",
        prompt="Two files and a review",
        backups=True,
        limit=5,
        members=[
            {"provider": "codex", "model": "lead"},
            {"provider": "ollama", "model": "deepseek-r1:8b"},
            {"provider": "ollama", "model": "qwen2.5-coder:7b"},
        ],
    )
    rid = str(p.id)
    db.submit(p)
    db.start(rid)
    old = plan()
    old["tasks"].append(
        {"slot": 2, "prompt": "Check data types", "reason": "reviewer", "owns": []}
    )
    db.result(
        db.reserve(rid, "Assign specialist work", 0, name="0/1/Assign specialist work"),
        "done",
        "OK",
        reply=json.dumps(old),
    )
    db.result(
        db.reserve(rid, "Requirements review", 2, name="2/1/Requirements review"),
        "done",
        "OK",
        reply="Checked",
    )
    db.result(
        db.reserve(rid, "a.py, b.sql", 1, name="1/1/a.py, b.sql"),
        "failed",
        "output limit",
    )
    db.pause(rid, "output limit")
    assert db.conversation(rid)[0]["extra"] == 1
    engine.resume(rid, 1)
    await engine.tasks[rid]
    r = db.conversation(rid)[0]
    assert r["state"] == "done", r["error"]
    assert hub.sent == ["a.py", "b.sql", "score"]
    assert r["review"]["file_actors"] == {"a.py": 2, "b.sql": 2}


@pytest.mark.asyncio
async def test_legacy_syntax_failure_needs_approval_preserves_other_work(tmp_path):
    hub = Local(tmp_path)
    hub.fail = False
    db = Store(tmp_path / "test.db")
    engine = Engine(db, hub)
    p = RequestPlan(
        id=uuid4(),
        mode="code",
        prompt="Two files",
        backups=True,
        limit=3,
        members=[
            {"provider": "codex", "model": "lead"},
            {"provider": "ollama", "model": "local"},
        ],
    )
    rid = str(p.id)
    db.submit(p)
    db.start(rid)
    db.result(
        db.reserve(rid, "Assign specialist work", 0, name="0/1/Assign specialist work"),
        "done",
        "OK",
        reply=json.dumps(plan()),
    )
    db.result(
        db.reserve(rid, "a.py, b.sql", 1, name="1/1/a.py, b.sql"),
        "done",
        "OK",
        reply=json.dumps({"a.py": "x =", "b.sql": "select 7;"}),
    )
    db.pause(rid, "stopped", wake=1)
    row = db.conversation(rid)[0]
    assert (
        row["repair_files"] == ["a.py"]
        and row["extra"] == 1
        and row["resume_at"] is None
    )
    with pytest.raises(Problem):
        engine.resume(rid, 1)
    assert "1/1/a.py, b.sql" in db.progress(rid)[0]
    engine.resume(rid, 1, repair_files=["a.py"])
    await engine.tasks[rid]
    r = db.conversation(rid)[0]
    assert r["state"] == "done", r["error"]
    assert hub.sent == ["a.py", "score"]
    assert db.artifact(rid)[1]["b.sql"] == "select 7;"
