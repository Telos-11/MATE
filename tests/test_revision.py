from uuid import uuid4

import pytest
from pydantic import ValidationError

from mate.domain import Member, Problem, RequestPlan
from mate.store import Store


def plan(**kw):
    values = {
        "id": uuid4(),
        "prompt": "Draft",
        "mode": "build",
        "members": [
            Member(provider="codex", model="director"),
            Member(provider="ollama", model="local"),
        ],
        "limit": 3,
    }
    return RequestPlan(**(values | kw))


def test_codex_never_writes_or_builds_alone():
    team = plan().members
    for overrides in (
        {"native": True},
        {"members": team[:1]},
        {"members": team[::-1]},
        {"brief": {"Title": "x" * 1201}},
        {"brief": {"Target": 42}},
        {"revise_from": uuid4()},
    ):
        with pytest.raises(ValidationError):
            plan(**overrides)


def test_version_binding_is_atomic_and_discussion_leaves_files(tmp_path):
    db = Store(tmp_path / "test.db")
    v1 = plan(brief={"Mood": "Editorial"})
    db.submit(v1)
    db.finish(str(v1.id), "done", "original", {"index.html": "old"})
    for previous in (None, uuid4()):
        with pytest.raises(Problem, match="latest"):
            db.submit(plan(chat=v1.id, revise_from=previous))
    follow = plan(chat=v1.id, mode="ask")
    db.submit(follow)
    db.finish(str(follow.id), "done", "Advice")
    history, source = db.context(str(v1.id))
    assert history[0]["brief"] == v1.brief
    assert source == {"index.html": "old"}
    v2 = plan(chat=v1.id, revise_from=v1.id)
    db.submit(v2)
    db.finish(str(v2.id), "done", "revised", {"index.html": "new"})
    assert db.artifact(str(v1.id))[1] == source
    assert db.artifact(str(v2.id))[1] != source
    with pytest.raises(Problem, match="latest"):
        db.submit(plan(chat=v1.id, revise_from=v1.id))
