"""Consent, budget and recovery tests. No real provider connections."""

import asyncio
import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import httpx
import pytest

from mate import providers, repair, verification
from mate.domain import BadOutput, Problem, Quota, RequestPlan
from mate.engine import Engine
from mate.server import Access, make_app
from mate.store import Store

FILES = {"first.py": "x =", "second.py": "y =", "keep.txt": "UNRELATED-PRIVATE-TEXT"}
EDITS = [
    {"path": name, "old": body, "new": body + " 1"}
    for name, body in FILES.items()
    if name.endswith(".py")
]


def plan(protected=False, **extra):
    return RequestPlan(
        **(
            {
                "id": uuid4(),
                "mode": "code",
                "prompt": "Synthetic two-file job",
                "members": [
                    {"provider": "codex", "model": "lead"},
                    {"provider": "ollama", "model": "test"},
                ],
                "limit": 7,
                "protect_credits": protected,
            }
            | extra
        )
    )


def rejected():
    return repair.review_for(
        FILES,
        ["File paths and size"],
        None,
        {"source_issues": repair.python_issues(FILES)},
    )


class Team:
    def __init__(self, root):
        self.tools = root
        self.calls = []
        self.timeout = False

    def check(self, member):
        pass

    async def check_repair_model(self, member):
        assert member.provider == "codex" and member.model == "lead"

    async def call(self, member, text, **kwargs):
        assert kwargs["workspace"] is None
        data = json.loads(text.split("\n\n")[-1])
        if "specialists" in data:
            self.calls.append("plan")
            return json.dumps(
                {
                    "contract": "Python files",
                    "criteria": ["works", "clean"],
                    "tasks": [
                        {
                            "slot": 1,
                            "prompt": "Write files",
                            "reason": "Owner",
                            "owns": list(FILES),
                        }
                    ],
                }
            )
        if member.provider == "codex":
            assert text.startswith(repair.INSTRUCTIONS)
            self.calls.append(text)
            if self.timeout:
                raise TimeoutError("never expose the provider text")
            return json.dumps({"edits": EDITS})
        (name,) = data["owns"]
        self.calls.append(name)
        return json.dumps({name: FILES[name]})


def waiting(db, p):
    rid = str(p.id)
    db.submit(p)
    db.start(rid)
    assert db.offer_repair(p, FILES, rejected())
    return rid, db.conversation(rid)[0]["batch_repair"]


def account_trial(tmp_path, monkeypatch, protected, *, effort="low"):
    """Use the desktop engine and SQLite, replacing only the external CLI boundary."""
    engine = make_app(
        tmp_path, tmp_path, "http://127.0.0.1:11434", 7420, Access()
    ).state.engine
    engine.hub.binaries["codex"] = "codex-test"
    engine.hub.levels["lead"] = ["default", "low", "high"]  # bundled catalog
    member = {"provider": "codex", "model": "lead", "effort": effort}
    rid, offer = waiting(
        engine.db,
        plan(protected, members=[member, {"provider": "ollama", "model": "test"}]),
    )
    model = {
        "slug": "lead",
        "visibility": "list",
        "default_reasoning_level": "low",
        "supported_reasoning_levels": [{"effort": "low"}],
    }
    state = {"models": [model], "calls": [], "queries": []}
    cache = tmp_path / ".codex" / "models_cache.json"
    cache.parent.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    async def cli(args, cwd, payload="", seconds=230, **kwargs):
        if args[1] == "exec":
            state["calls"].append((args, payload))
            return 0, json.dumps({"edits": EDITS}), ""
        assert not payload and not list(Path(cwd).iterdir())
        state["queries"].append(args[1:])
        if args[1:] == ["login", "status"]:
            return (1 if state.get("signed_out") else 0), "", ""
        assert args[1:] == ["debug", "models"]
        if state.get("timeout"):
            raise TimeoutError("PRIVATE-ERROR")
        if "checking" in state:
            state["checking"].set()
            await state["finish"].wait()
        if state.get("command_error"):
            return 1, "", "PRIVATE-ERROR"
        if not state.get("missing_cache"):
            cache.write_text(
                json.dumps(
                    {
                        "identity": "synthetic",
                        "fetched_at": (
                            datetime.now(UTC) - timedelta(seconds=state.get("age", 0))
                        ).isoformat(),
                        "models": state.get("cached", state["models"]),
                    }
                ),
                encoding="utf8",
            )
        return (
            0,
            state.get("raw", json.dumps({"models": state["models"]})),
            "PRIVATE-ERROR",
        )

    async def usage():
        return []

    monkeypatch.setattr(providers, "process", cli)
    monkeypatch.setattr(engine.hub, "check_usage", usage)
    return engine, rid, offer, state


@pytest.mark.asyncio
@pytest.mark.parametrize("protected", [True, False])
@pytest.mark.parametrize(
    "problem",
    [
        "absent",
        "effort",
        "hidden",
        "duplicate",
        "signed_out",
        "command_error",
        "timeout",
        "stale",
        "missing_cache",
        "cache_mismatch",
        "bad_json",
    ],
)
async def test_unverified_codex_choice_cannot_reserve_or_send(
    tmp_path, monkeypatch, protected, problem
):
    engine, rid, offer, state = account_trial(tmp_path, monkeypatch, protected)
    row = state["models"][0]
    if problem == "absent":
        row["slug"] = "other"
    elif problem == "effort":
        row.update(
            supported_reasoning_levels=[{"effort": "high"}],
            default_reasoning_level="high",
        )
    elif problem == "hidden":
        row["visibility"] = "hide"
    elif problem == "duplicate":
        state["models"].append(row.copy())
    elif problem == "stale":
        state["age"] = 86400
    elif problem == "cache_mismatch":
        state["cached"] = [{**row, "slug": "different"}]
    elif problem == "bad_json":
        state["raw"] = "PRIVATE-ERROR"
    else:
        state[problem] = True
    with pytest.raises(Problem) as exc:
        await engine.decide_repair(rid, offer["digest"], True)
    assert "Codex" in str(exc.value) and "PRIVATE-ERROR" not in str(exc.value)
    assert not state["calls"] and not engine.tasks
    waiting_row = engine.db.conversation(rid)[0]
    assert waiting_row["state"] == "paused" and waiting_row["used"] == 0
    assert not waiting_row["steps"] and not waiting_row["batch_repair"]["spent"]
    assert not engine.db.due()
    prior = list(state["queries"])
    await engine.decide_repair(rid, offer["digest"], False)
    assert state["queries"] == prior and not state["calls"]
    assert engine.db.artifact(rid)[1] == FILES


@pytest.mark.asyncio
async def test_keep_original_while_checking_model_cancels_pending_approval(
    tmp_path, monkeypatch
):
    engine, rid, offer, state = account_trial(tmp_path, monkeypatch, True)
    state.update(checking=asyncio.Event(), finish=asyncio.Event())
    approving = asyncio.create_task(engine.decide_repair(rid, offer["digest"], True))
    try:
        await asyncio.wait_for(state["checking"].wait(), timeout=5)
        assert engine.db.used_calls(rid) == 0
        await engine.decide_repair(rid, offer["digest"], False)
    finally:
        state["finish"].set()
    with pytest.raises(Problem):
        await approving
    assert not state["calls"] and not engine.tasks
    assert engine.db.used_calls(rid) == 0 and engine.db.artifact(rid)[1] == FILES


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["low", "default"])
async def test_only_new_explicit_approval_after_catalog_recovers(
    tmp_path, monkeypatch, effort
):
    engine, rid, offer, state = account_trial(
        tmp_path, monkeypatch, True, effort=effort
    )
    state["models"][0]["slug"] = "other"
    with pytest.raises(Problem):
        await engine.decide_repair(rid, offer["digest"], True)
    state["models"][0]["slug"] = "lead"
    assert not engine.db.due() and not state["calls"] and not engine.tasks
    await engine.decide_repair(rid, offer["digest"], True)
    await engine.tasks[rid]
    ((args, payload),) = state["calls"]
    assert payload == offer["prompt"] and args[-3:] == ["--model", "lead", "-"]
    assert ('model_reasoning_effort="low"' in args) == (effort == "low")
    assert engine.db.artifact(rid)[1] == FILES | {
        "first.py": "x = 1",
        "second.py": "y = 1",
    }
    assert_one_reservation(engine.db.path, rid)


@pytest.mark.asyncio
@pytest.mark.parametrize("protected", [True, False])
@pytest.mark.parametrize("action", ["approve", "decline", "timeout"])
async def test_full_batch_only_one_call_after_explicit_decision(
    tmp_path, protected, action
):
    db = Store(tmp_path / "test.db")
    hub = Team(tmp_path)
    engine = Engine(db, hub)
    p = plan(protected)
    rid = engine.submit(p)
    await engine.tasks[rid]
    row = db.conversation(rid)[0]
    assert row["state"] == "paused", row
    offer = row["batch_repair"]
    assert offer["paths"] == ["first.py", "second.py"]
    assert "UNRELATED" not in offer["prompt"] and "keep.txt" not in offer["prompt"]
    assert hub.calls == ["plan", *FILES]
    with pytest.raises(Problem):
        engine.resume(rid)
    with pytest.raises(Problem):
        await engine.decide_repair(rid, "0" * 64, True)
    assert db.used_calls(rid) == 4
    restarted = Engine(Store(db.path), hub)
    hub.timeout = action == "timeout"
    await restarted.decide_repair(rid, offer["digest"], action != "decline")
    if action != "decline":
        with pytest.raises(Problem):
            await restarted.decide_repair(rid, offer["digest"], True)
        await restarted.tasks[rid]
    with pytest.raises(Problem):
        await Engine(Store(db.path), hub).decide_repair(rid, offer["digest"], True)
    assert hub.calls[4:] == ([] if action == "decline" else [offer["prompt"]])
    assert db.used_calls(rid) == 4 + int(action != "decline")
    final = db.artifact(rid)[1]
    assert final == (
        FILES | {"first.py": "x = 1", "second.py": "y = 1"}
        if action == "approve"
        else FILES
    )
    report = db.build_report(rid)
    assert report["matches_review"]
    assert report["usage"]["online"] == 1 + int(action != "decline")
    assert "never expose" not in json.dumps(db.conversation(rid))
    if action == "approve":
        assert report["files"] == verification.fingerprints(final)
        assert "Python syntax" in report["source_checks"]


@pytest.mark.asyncio
async def test_known_full_window_leaves_decision_and_budget_intact(tmp_path):
    from mate.domain import RateLimited

    async def blocked():
        raise RateLimited("No credits.", 12345)

    db = Store(tmp_path / "test.db")
    rid, offer = waiting(db, plan(True))
    hub = Team(tmp_path)
    hub.check_usage = blocked
    engine = Engine(db, hub)
    with pytest.raises(RateLimited):
        await engine.decide_repair(rid, offer["digest"], True)
    assert not hub.calls and db.used_calls(rid) == 0
    assert db.conversation(rid)[0]["batch_repair"] == offer


def assert_one_reservation(path, rid):
    """Read committed rows independently of Store and its recovery code."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("SELECT used FROM runs WHERE id=?", (rid,)).fetchall() == [
            (1,)
        ]
        attempts = db.execute(
            "SELECT s.member, a.name FROM steps s JOIN attempts a ON a.step=s.id WHERE s.run=?",
            (rid,),
        ).fetchall()
        assert attempts == [(0, repair.MARKER)]


@pytest.mark.asyncio
@pytest.mark.parametrize("protected", [True, False])
async def test_process_crash_after_reservation_before_send(tmp_path, protected):
    path = tmp_path / "crash.db"
    rid, offer = waiting(Store(path), plan(protected))
    # Run the real engine in a separate process. Exit before yielding control
    # to the scheduled provider task, bypassing cleanup and exception handlers.
    child = """
import asyncio, os, sys
from pathlib import Path
from types import SimpleNamespace
from mate.engine import Engine
from mate.store import Store

async def unexpected_send(*args, **kwargs):
    os._exit(74)

async def available(member):
    assert member.provider=="codex" and member.model=="lead"

async def crash():
    path, rid, digest = sys.argv[1:]
    hub = SimpleNamespace(check=lambda member: None, check_repair_model=available, call=unexpected_send)
    engine = Engine(Store(Path(path)), hub)
    await engine.decide_repair(rid, digest, True)
    assert rid in engine.tasks
    os._exit(73)

asyncio.run(crash())
"""
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-B", "-c", child, str(path), rid, offer["digest"]],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 73, result.stderr
    assert_one_reservation(path, rid)
    restarted = Store(path)
    assert restarted.conversation(rid)[0]["batch_repair"]["spent"]
    hub = Team(tmp_path)
    engine = Engine(restarted, hub)
    with pytest.raises(Quota):
        await engine.decide_repair(rid, offer["digest"], True)
    with pytest.raises(Problem):
        engine.resume(rid, automatic=True)
    assert not hub.calls and not restarted.due()
    await engine.decide_repair(rid, offer["digest"], False)
    assert restarted.artifact(rid)[1] == FILES
    assert_one_reservation(path, rid)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["shutdown", "stop"])
async def test_cancel_in_flight_then_restart_never_redispatches(tmp_path, action):
    started = asyncio.Event()

    class InFlight(Team):
        async def call(self, member, text, **kwargs):
            self.calls.append(text)
            started.set()
            await asyncio.Event().wait()

    db = Store(tmp_path / "test.db")
    rid, offer = waiting(db, plan(True))
    hub = InFlight(tmp_path)
    engine = Engine(db, hub)
    await engine.decide_repair(rid, offer["digest"], True)
    await asyncio.wait_for(started.wait(), timeout=5)
    if action == "stop":
        engine.stop(rid)
    await engine.shutdown()
    restarted = Engine(Store(db.path), hub)
    row = restarted.db.conversation(rid)[0]
    if action == "shutdown":
        assert row["state"] == "interrupted" and row["batch_repair"]["spent"]
    else:
        assert row["state"] == "cancelled"
    assert not restarted.db.due()
    with pytest.raises(Problem):
        await restarted.decide_repair(rid, offer["digest"], True)
    with pytest.raises(Problem):
        restarted.resume(rid)
    assert hub.calls == [offer["prompt"]]
    assert_one_reservation(db.path, rid)


@pytest.mark.asyncio
async def test_partial_patch_preserves_original_files_and_both_errors(tmp_path):
    class Partial(Team):
        async def call(self, member, text, **kwargs):
            self.calls.append(text)
            return json.dumps({"edits": EDITS[:1]})

    db = Store(tmp_path / "test.db")
    rid, offer = waiting(db, plan())
    hub = Partial(tmp_path)
    engine = Engine(db, hub)
    await engine.decide_repair(rid, offer["digest"], True)
    await engine.tasks[rid]
    assert hub.calls == [offer["prompt"]]
    assert db.artifact(rid)[1] == FILES
    report = db.build_report(rid)
    assert report["matches_review"]
    assert report["public_checks"]["source_issues"] == repair.python_issues(FILES)
    assert_one_reservation(db.path, rid)


@pytest.mark.asyncio
async def test_changed_saved_bytes_cannot_reuse_approved_evidence(tmp_path):
    db = Store(tmp_path / "test.db")
    rid, offer = waiting(db, plan())
    await Engine(db, Team(tmp_path)).decide_repair(rid, offer["digest"], False)
    original = db.build_report(rid)
    assert (
        original["matches_review"]
        and len(original["public_checks"]["source_issues"]) == 2
    )
    with db.tx() as c:
        c.execute(
            "UPDATE runs SET files=? WHERE id=?",
            (json.dumps(FILES | {"second.py": "y = 4"}), rid),
        )
    report = db.build_report(rid)
    assert report["matches_review"] is False and report["public_checks"] == {}
    verdict = verification.original(
        report["mode"],
        report["runtime"],
        report["source_checks"],
        report["matches_review"],
        report["public_checks"],
    )
    assert verdict["status"] == "UNVERIFIED" and "files" in verdict["missing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("protected", [True, False])
async def test_concurrent_claim_then_crash_cannot_reopen_budget(tmp_path, protected):
    db = Store(tmp_path / "test.db")
    rid, offer = waiting(db, plan(protected))
    gate = Barrier(6, timeout=10)

    def compete(_):
        gate.wait()
        try:
            return db.decide_repair(rid, offer["digest"], True)[-1]
        except Problem:
            return None

    with ThreadPoolExecutor(6) as pool:
        winners = [step for step in pool.map(compete, range(6)) if step]
    assert len(winners) == db.used_calls(rid) == 1
    assert_one_reservation(db.path, rid)
    restarted = Store(db.path)
    assert restarted.conversation(rid)[0]["batch_repair"]["spent"]
    with restarted.tx() as c:
        c.execute("INSERT INTO approved_retries VALUES(?)", (winners[0],))
    with pytest.raises(Problem):
        restarted.resume(rid, retry_online=winners[0])
    with pytest.raises(Quota):
        restarted.decide_repair(rid, offer["digest"], True)
    with pytest.raises(Quota):
        restarted.reserve(rid, "Manual", 0, name=repair.MARKER)
    assert restarted.used_calls(rid) == 1
    await Engine(restarted, Team(tmp_path)).decide_repair(rid, offer["digest"], False)
    assert restarted.artifact(rid)[1] == FILES


def test_no_budget_no_consent_and_no_hidden_inputs(tmp_path):
    db = Store(tmp_path / "test.db")
    p = plan()
    rid = str(p.id)
    db.submit(p)
    db.start(rid)
    secret = "HIDDEN_CASE_SENTINEL"
    original = rejected()
    other = {
        **original,
        "hidden": secret,
        "hidden_results": [secret],
        "advisory_notes": {1: secret},
        "public_checks": {**original["public_checks"], "independent": secret},
    }
    assert repair.proposal(p, FILES, original) == repair.proposal(p, FILES, other)
    assert not db.offer_repair(p, FILES | {"first.py": "changed = 1"}, original)
    assert repair.proposal(p, FILES, {"hidden": secret, "status": "FAILED"}) is None
    assert (
        repair.proposal(
            p, FILES, {"browser": {"status": "unavailable", "issues": ["unavailable"]}}
        )
        is None
    )
    assert db.offer_repair(p, FILES, other)
    with db.tx() as c:
        record = c.execute(
            "SELECT reply FROM checkpoints WHERE run=?", (rid,)
        ).fetchone()[0]
        assert secret not in record
        c.execute("UPDATE runs SET used=budget WHERE id=?", (rid,))
    offer = db.conversation(rid)[0]["batch_repair"]
    assert secret not in offer["prompt"]
    with pytest.raises(Quota):
        db.decide_repair(rid, offer["digest"], True)
    assert db.used_calls(rid) == p.limit
    with db.tx(False) as c:
        assert not Store._spent(c, rid)


def test_restricted_teams_and_unapproved_edits():
    local = plan(members=[{"provider": "ollama", "model": "local"}])
    restricted = plan(
        True,
        mode="custom",
        isolated_test=True,
        local_review=True,
        members=[{"provider": "codex", "model": "lead"}]
        + [{"provider": "ollama", "model": f"local{i}"} for i in range(6)],
    )
    for p in (local, restricted):
        assert repair.proposal(p, FILES, rejected()) is None
    offer = repair.proposal(plan(), FILES, rejected())
    for edits in (
        [],
        [EDITS[0]] * 2,
        [{"path": "keep.txt", "old": "UNRELATED", "new": "x"}],
        [{"path": "first.py", "old": "absent", "new": "x"}],
    ):
        with pytest.raises(BadOutput):
            repair.apply_patch(FILES, offer, json.dumps({"edits": edits}))


@pytest.mark.asyncio
async def test_authenticated_route_uses_only_the_saved_proposal(tmp_path):
    access = Access()
    app = make_app(tmp_path, tmp_path, "http://127.0.0.1:11434", 7420, access)
    engine = app.state.engine
    engine.hub = Team(tmp_path)
    rid, offer = waiting(engine.db, plan())
    url = f"/api/runs/{rid}/repair"
    decision = {"digest": offer["digest"], "approve": True}
    origin = "http://127.0.0.1:7420"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=origin,
        headers={"Origin": origin, "X-Mate": "1"},
    ) as client:
        assert (await client.post(url, json=decision)).status_code == 401
        (
            await client.post("/api/unlock", json={"code": access.issue()})
        ).raise_for_status()
        assert (
            await client.post(url, json=decision, headers={"Origin": "null"})
        ).status_code == 403
        assert (await client.post(url, json=decision | {"prompt": "extra"})).is_error
        assert (await client.post(url, json=decision | {"approve": "true"})).is_error
        assert not engine.hub.calls
        (await client.post(url, json=decision)).raise_for_status()
        await asyncio.gather(*list(engine.tasks.values()))
        assert (await client.post(url, json=decision)).status_code == 409
        assert engine.hub.calls == [offer["prompt"]]
        report = (await client.get(f"/api/runs/{rid}/report")).json()
        assert report["verification"]["checks"]["source"] == "PASSED"
        assert (
            report["verification"]["status"] == "UNVERIFIED"
        )  # syntax alone does not execute Python
