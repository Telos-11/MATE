from uuid import uuid4

import pytest

from mate import skills
from mate.domain import Quota, RequestPlan
from mate.store import Store


def request(**kwargs):
    data = {
        "id": uuid4(),
        "prompt": "New full stack app",
        "mode": "custom",
        "members": [{"provider": "codex", "model": "lead"}]
        + [{"provider": "ollama", "model": f"local-{i}"} for i in range(6)],
        "limit": 14,
        "backups": True,
        "isolated_test": True,
        "protect_credits": True,
        "skill_pack": True,
    }
    return RequestPlan(**(data | kwargs))


def test_limit_isolated_and_local():
    request()
    with pytest.raises(ValueError):
        request(isolated_test=False)
    with pytest.raises(ValueError):
        request(mode="ask")
    team = request().model_dump()["members"]
    team[4]["provider"] = "claude"
    with pytest.raises(ValueError):
        request(members=team)


def test_paid_retry_does_not_spend_recovery_allowance(tmp_path):
    db = Store(tmp_path / "test.db")
    p = request()
    rid = str(p.id)
    db.submit(p)
    db.start(rid)
    step = db.reserve(rid, "Plan", 0, name="0/1/Plan", protect=True)
    db.result(step, "failed", "transport")
    with pytest.raises(Quota):
        db.reserve(rid, "Plan", 0, name="0/1/Plan", protect=True)
    assert db.conversation(rid)[0]["used"] == 1


def test_skills_are_specific():
    roles = [skills.for_slot(i) for i in range(1, 7)]
    assert all(roles) and len({next(iter(x)) for x in roles}) == 6
    assert "mate-responsive-design" in roles[1]
    assert all(sum(len(s.encode()) for s in r.values()) <= 1000 for r in roles)


def test_paid_retry_needs_one_explicit_approval_per_failed_step(tmp_path):
    from mate.domain import Problem

    db = Store(tmp_path / "test.db")
    p = request()
    rid = str(p.id)
    db.submit(p)
    for _ in range(2):
        db.start(rid)
        step = db.reserve(rid, "Plan", 0, name="0/1/Plan", protect=True)
        db.result(step, "failed", "transport")
        db.pause(rid, "transport")
        row = db.conversation(rid)[0]
        assert row["retry_online"] == step and not row["resume_at"]
        with pytest.raises(Problem):
            db.resume(rid, automatic=True)
        with pytest.raises(Problem):
            db.resume(rid, retry_online=step + 1)
        with pytest.raises(Problem):
            db.resume(rid)
        db.resume(rid, retry_online=step)
    db.start(rid)
    step = db.reserve(rid, "Plan", 0, name="0/1/Plan", protect=True)
    db.result(step, "done", "ok", reply="result")
    db.pause(rid, "local error")
    assert "retry_online" not in db.conversation(rid)[0]
    db.resume(rid)
    db.start(rid)
    db.reserve(rid, "Score", 0, name="0/2/Score", protect=True)
    with pytest.raises(Quota):
        db.reserve(rid, "Extra", 0, name="0/3/Extra", protect=True)


def test_skill_export_only_documentation_and_valid_integrity():
    import hashlib
    import io
    import json
    import zipfile

    from mate.domain import Problem

    all_names = set()
    for category, count in (("frontend", 15), ("engineering", 13), ("all", 28)):
        with zipfile.ZipFile(io.BytesIO(skills.archive(category))) as z:
            assert z.testzip() is None
            assert all(
                name.endswith((".txt", ".md", ".json")) and ".." not in name
                for name in z.namelist()
            )
            sources = json.loads(z.read("sources.json"))
            assert len(sources) == count
            names = set()
            for source in sources:
                slug = source["name"]
                names.add(slug)
                guide = z.read(slug + "/SKILL.md")
                assert guide.startswith(b"---") and b"description:" in guide
                if source["source"] != "MATE":
                    assert z.read(slug + "/LICENSE.txt")
                    assert hashlib.sha256(guide).hexdigest() == source["sha256"]
            if category == "all":
                assert names == all_names
            else:
                assert not names.intersection(all_names)
                all_names.update(names)
    with pytest.raises(Problem):
        skills.archive("../")


def test_skill_note_scope():
    note = {"slot": 3, "name": "example-guide", "text": "Careful"}
    request(skill_note=note)
    for bad in [
        {"name": "../test"},
        {"slot": 7},
        {"text": "x" * 601},
        {"tools": "run"},
    ]:
        with pytest.raises(ValueError):
            request(skill_note=note | bad)
