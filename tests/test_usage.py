import time
from uuid import uuid4

import pytest

from mate import providers
from mate.domain import RateLimited, RequestPlan
from mate.engine import Engine
from mate.store import Store


def snapshot(used=100, seconds=90):
    return {
        "rateLimits": {
            "limitId": "codex",
            "primary": {
                "usedPercent": used,
                "resetsAt": int(time.time()) + seconds,
                "windowDurationMins": 300,
            },
            "secondary": {"usedPercent": 4, "resetsAt": int(time.time()) + 1000},
            "credits": {"balance": "never show this"},
        }
    }


def test_usage_does_not_store_private_account_fields():
    data = providers.usage_windows(snapshot(73))
    assert data[0]["used"] == 73 and data[1]["used"] == 4
    assert "balance" not in str(data) and "never" not in str(data)
    for bad in (
        {},
        None,
        {"rateLimits": {"limitId": "other"}},
        snapshot(123),
        snapshot(float("nan")),
        snapshot(98, -4),
    ):
        assert (
            not providers.usage_windows(bad) or len(providers.usage_windows(bad)) == 1
        )


@pytest.mark.asyncio
async def test_full_window_stops_before_reservation_and_resumes_at_reset(
    tmp_path, monkeypatch
):
    db = Store(tmp_path / "test.db")
    hub = providers.Providers(db, tmp_path, "", tmp_path)
    hub.binaries["codex"] = "unused"
    hub.models["ollama"] = ["test"]
    read = snapshot()

    async def status(*args):
        return read

    monkeypatch.setattr(providers, "codex_usage", status)

    async def reject(*args, **kw):
        raise AssertionError("No model should run")

    monkeypatch.setattr(hub, "call", reject)
    engine = Engine(db, hub)
    plan = RequestPlan(
        id=uuid4(),
        prompt="Write one file",
        mode="code",
        members=[
            {"provider": "codex", "model": "lead"},
            {"provider": "ollama", "model": "test"},
        ],
        limit=3,
        protect_credits=True,
        backups=True,
    )
    rid = engine.submit(plan)
    await engine.tasks[rid]
    row = db.conversation(rid)[0]
    assert (
        row["used"] == 0
        and row["state"] == "paused"
        and not row["steps"]
        and row["resume_at"] >= read["rateLimits"]["primary"]["resetsAt"]
    )
    assert "retry_online" not in row


@pytest.mark.asyncio
async def test_wait_for_both_limits_when_exhausted(tmp_path, monkeypatch):
    hub = providers.Providers(None, tmp_path, "", tmp_path)
    s = snapshot()
    s["rateLimits"]["secondary"]["usedPercent"] = 100

    async def status(*args):
        return s

    monkeypatch.setattr(providers, "codex_usage", status)
    with pytest.raises(RateLimited) as blocked:
        await hub.check_usage()
    assert blocked.value.until >= s["rateLimits"]["secondary"]["resetsAt"]
