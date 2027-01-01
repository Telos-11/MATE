"""Public contract tests. No model access and no execution of untrusted code."""

import json
from types import SimpleNamespace

import pytest

from mate.cardlog import Journal
from mate.cardproviders import Hold, Live, Response, parse_turn
from mate.codecheck import Result
from mate.codepilot import Brief, Run, choose, patch
from mate.domain import BadOutput


@pytest.fixture
def brief():
    return Brief.model_validate(
        {
            "id": "sample",
            "cards": [
                {
                    "id": "prepare",
                    "goal": "Keep integers",
                    "task_type": "normalization",
                    "title": "Numbers",
                    "difficulty": "easy",
                    "checks": [{"data": [0], "expected": [0]}],
                }
            ],
        }
    )


BLIND = {"prepare": [{"data": ["HIDDEN"], "expected": []}]}


@pytest.fixture
def db(tmp_path):
    with Journal(tmp_path / "history.sqlite3", {"model": "x"}) as journal:
        yield journal


class Script:
    lead = SimpleNamespace(model="lead")

    def __init__(self, *responses):
        self.steps = []
        self.responses = iter(responses)

    async def prepare(self, model):
        return model + "@v1", None

    async def __call__(self, model, prompt, schema, cap):
        self.steps.append((model, prompt))
        r = next(self.responses)
        if isinstance(r, Exception):
            raise r
        return Response(json.dumps(r), 15, 9)


DRAFT = {"prepare": "def normalize(data):\n    return data"}


async def ok(files, key, cases):
    return Result("passed", len(cases))


@pytest.mark.asyncio
async def test_exact_error_goes_to_local_once_then_lead(db, brief):
    async def verify(files, key, cases):
        if "good" in files[key]:
            return Result("passed", 1)
        return Result("failed", reason="Example 1 incorrect")

    worker = Script(
        DRAFT,
        {"old": "return data", "new": "return bad"},
        {"old": "return bad", "new": "return good"},
    )
    run = Run(db, worker, brief, "C", ["local"], verify)
    r = await run.run(BLIND)
    assert (
        r["status"] == "passed" and r["paid_requests"] == 1 and r["local_requests"] == 2
    )
    assert r["paid_incoming"] == 15 and r["local_outgoing"] == 18
    assert [m for m, _ in worker.steps] == ["local", "local", "lead"]
    assert all("HIDDEN" not in prompt for _, prompt in worker.steps)
    assert all("Example 1 incorrect" in prompt for _, prompt in worker.steps[1:])
    assert "return bad" in worker.steps[-1][1]
    assert await Run(db, worker, brief, "C", ["local"], verify).run(BLIND) == r
    assert len(worker.steps) == 3


@pytest.mark.asyncio
async def test_infrastructure_failure_resumes_at_test_without_duplicate_calls(
    db, brief
):
    async def down(*args):
        return Result("unverified", reason="Docker unavailable")

    worker = Script(DRAFT)
    with pytest.raises(Hold, match="UNVERIFIED"):
        await Run(db, worker, brief, "C", ["local"], down).run(BLIND)
    assert db.summary(("sample", "C"))["status"] != "passed"
    r = await Run(db, worker, brief, "C", ["local"], ok).run(BLIND)
    assert (
        r["status"] == "passed" and r["paid_requests"] == 0 and len(worker.steps) == 1
    )


@pytest.mark.asyncio
async def test_blind_failure_never_becomes_a_repair_prompt(db, brief):
    async def gate(files, key, cases):
        return (
            Result("failed", reason="HIDDEN")
            if cases == BLIND[key]
            else Result("passed", 1)
        )

    worker = Script(DRAFT)
    r = await Run(db, worker, brief, "auto", ["local"], gate).run(BLIND)
    assert r["status"] == "failed" and r["reason"] == "Independent case failed"
    assert r["paid_requests"] == 0 and len(worker.steps) == 1
    assert "HIDDEN" not in json.dumps(db.events(("sample", "auto")))


@pytest.mark.asyncio
async def test_uncertain_paid_request_is_never_reissued(db, brief):
    worker = Script(TimeoutError())
    for _ in range(2):
        with pytest.raises(Hold):
            await Run(db, worker, brief, "A", ["local"], ok).run(BLIND)
    summary = db.summary(("sample", "A"))
    assert len(worker.steps) == 1 and summary["paid_requests"] == 1
    assert summary["paid_incoming"] is None and summary["paid_outgoing"] is None


@pytest.mark.asyncio
async def test_confirmed_truncation_is_recorded_not_repeated(db, brief):
    class Truncated(Script):
        async def __call__(self, model, prompt, schema, cap):
            self.steps.append(model)
            return Response("", 120, cap, error="Local output limit reached")

    worker = Truncated()
    for _ in range(2):
        result = await Run(db, worker, brief, "auto", ["local"], ok).run(BLIND)
        assert result["status"] == "failed" and result["paid_requests"] == 0
        assert result["local_outgoing"] == 960
    assert worker.steps == ["local"]


@pytest.mark.asyncio
async def test_local_worker_can_return_python_without_json(db, brief):
    class Python(Script):
        async def __call__(self, model, prompt, schema, cap):
            assert not schema and "HIDDEN" not in prompt
            return Response("```python\ndef normalize(data): return data\n```", 19, 8)

    result = await Run(db, Python(), brief, "B", ["local"], ok).run(BLIND)
    assert result["status"] == "passed"
    assert (
        db.read(("sample", "B"), "prepare.result")["reply"]
        == "def normalize(data): return data"
    )


@pytest.mark.asyncio
async def test_single_plan_and_final_review_cannot_override_checked_result(db, brief):
    worker = Script(
        {"prepare": "Filter by type"},
        DRAFT,
        {"verdict": "Please regenerate everything"},
    )
    r = await Run(db, worker, brief, "D", ["local"], ok).run(BLIND)
    assert r["status"] == "passed" and r["paid_requests"] == 2
    assert [m for m, _ in worker.steps] == ["lead", "local", "lead"]
    assert "passed_examples" in worker.steps[-1][1]


def test_journal_rejects_changed_configuration(tmp_path):
    dest = tmp_path / "trial.sqlite3"
    with Journal(dest, {"model": "a"}):
        pass
    with pytest.raises(Hold):
        Journal(dest, {"model": "b"})


def test_single_budget_limit_includes_pending_requests(db):
    db.begin(("a", "A"), "first", "call", {}, online=True, limits=(2, 1))
    with pytest.raises(Hold):
        db.begin(("a", "A"), "second", "call", {}, online=True, limits=(2, 1))


def test_measured_route_and_direct_difficult_card(brief):
    card = brief.cards[0]
    assert (
        choose(card, "auto", ["a", "b"], "lead", {"a": [1, 5], "b": [3, 4]})[0] == "b"
    )
    card.difficulty = "hard"
    assert choose(card, "auto", ["a", "b"], "lead", {})[0] == "lead"


@pytest.mark.parametrize("old", ["return", "def normalize(data):", "missing", "a"])
def test_patches_must_be_unique_and_inside_a_function(old):
    with pytest.raises(BadOutput):
        patch(
            "def normalize(data):\n    if data:return data\n    return []",
            json.dumps({"old": old, "new": "1"}),
        )


def test_usage_is_per_turn_cached_input_is_not_double_counted():
    def event(a):
        return json.dumps(a)

    data = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 15,
                "cached_input_tokens": 12,
                "output_tokens": 2,
            },
        },
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 32,
                "cached_input_tokens": 23,
                "output_tokens": 5,
            },
        },
    ]
    assert parse_turn("\n".join(map(event, data))) == Response("ok", 47, 7, 35)
    out = parse_turn(event(data[0]) + "\n" + event({"type": "turn.completed"}))
    assert out.incoming is None and out.outgoing is None


@pytest.mark.parametrize(
    "endpoint",
    ["https://example.org", "http://localhost:55", "http://127.0.0.1:5050/path"],
)
def test_worker_url_is_loopback_only(tmp_path, endpoint):
    with pytest.raises(ValueError):
        Live(tmp_path, endpoint, "lead")


def test_journal_refuses_to_mix_model_revisions(db):
    db.begin(("one", "D"), "a", "call", {}, model="worker", version="v1", limits=(1, 1))
    with pytest.raises(Hold, match="version"):
        db.begin(
            ("two", "D"), "b", "call", {}, model="worker", version="v2", limits=(1, 1)
        )


@pytest.mark.asyncio
async def test_difficult_card_does_not_attempt_local_first(db, brief):
    brief.cards[0].difficulty = "hard"
    worker = Script(DRAFT)
    row = await Run(db, worker, brief, "auto", ["local"], ok).run(BLIND)
    assert row["paid_requests"] == 1 and row["local_requests"] == 0


@pytest.mark.asyncio
async def test_blind_failure_only_counts_against_responsible_card(db, brief):
    second = brief.cards[0].model_copy(update={"id": "report", "task_type": "summary"})
    brief.cards.append(second)

    async def grade(files, key, cases):
        if key == "report" and cases == BLIND["prepare"]:
            return Result("failed")
        return Result("passed", 1)

    worker = Script(DRAFT, {"report": "def solve(data): return normalize(data)"})
    r = await Run(db, worker, brief, "auto", ["local"], grade).run(
        {**BLIND, "report": BLIND["prepare"]}
    )
    assert r["status"] == "failed" and r["paid_requests"] == 0
    assert db.measured("normalization", ["local"])["local"] == [1, 1]
    assert db.measured("summary", ["local"])["local"] == [0, 1]
    assert (
        "Example: normalize(" in worker.steps[-1][1]
        and "HIDDEN" not in worker.steps[-1][1]
    )
