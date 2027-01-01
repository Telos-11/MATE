"""Cost and grading boundaries of the two frozen comparison modes."""

import json
from types import SimpleNamespace

import pytest

import code_pilot
from mate import codecheck, isolated
from mate.cardlog import Journal
from mate.cardproviders import Hold, Response
from mate.codepilot import Brief, Run


@pytest.fixture
def record(tmp_path):
    with Journal(tmp_path / "evidence.sqlite3", {}) as log:
        yield log


@pytest.fixture
def task():
    return Brief(
        id="check",
        cards=[
            {
                "id": "prepare",
                "title": "Unique",
                "difficulty": "medium",
                "goal": "Identity",
                "task_type": "normalize",
                "checks": [{"data": i, "expected": i} for i in [2, 0]],
            }
        ],
    )


PRIVATE = {"prepare": [{"data": "secret-case", "expected": "secret-answer"}]}
PROGRAM = "def normalize(data): return data"


class Driver:
    lead = SimpleNamespace(model="codex")

    def __init__(self, *answers):
        self.calls = []
        self.answers = iter(answers)

    async def prepare(self, model):
        return model, None

    async def __call__(self, model, prompt, schema, cap):
        self.calls.append((model, prompt))
        answer = next(self.answers)
        return Response(
            answer if isinstance(answer, str) else json.dumps(answer), 22, 7
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["local-first", "codex-alone"])
async def test_count_blind_misses_without_repair(task, record, monkeypatch, mode):
    async def gate(files, cases):
        return {
            "prepare": ["Example 1: expected secret-answer, got secret-case"]
            if cases == PRIVATE
            else []
        }

    monkeypatch.setattr(codecheck, "matrix", gate)
    driver = Driver(PROGRAM if mode == "local-first" else {"prepare": PROGRAM})
    row = await Run(record, driver, task, mode, []).run(PRIVATE)
    assert row["status"] == "failed" and row["public_passed"] and row["hidden_failed"]
    assert row["wrong_answers"] == 1 and row["execution_errors"] == 0
    assert len(driver.calls) == 1 and "secret-" not in json.dumps(driver.calls)
    assert "secret-" not in json.dumps(record.events((task.id, mode)))
    assert (
        await Run(record, driver, task, mode, []).run(PRIVATE) == row
        and len(driver.calls) == 1
    )


@pytest.mark.asyncio
async def test_successful_patch_skips_lead(task, record, monkeypatch):
    async def gate(files, cases):
        return {"prepare": [] if files["prepare"] == PROGRAM else ["bad public output"]}

    monkeypatch.setattr(codecheck, "matrix", gate)
    driver = Driver(
        "def normalize(data): return 3", {"old": "return 3", "new": "return data"}
    )
    row = await Run(record, driver, task, "local-first", []).run(PRIVATE)
    assert (
        row["paid_requests"] == 0
        and row["status"] == "passed"
        and row["local_requests"] == 2
    )
    assert "bad public output" in driver.calls[1][1]


@pytest.mark.asyncio
async def test_final_public_failure_does_not_see_hidden_inputs(
    task, record, monkeypatch
):
    async def gate(files, cases):
        assert cases != PRIVATE
        return {"prepare": ["public failure"]}

    monkeypatch.setattr(codecheck, "matrix", gate)
    driver = Driver(
        PROGRAM, {"old": "missing", "new": "irrelevant"}, {"prepare": PROGRAM}
    )
    row = await Run(record, driver, task, "local-first", []).run(PRIVATE)
    assert row["paid_requests"] == 1 and row["status"] == "failed"
    assert row["public_passed"] is False and row["hidden_failed"] is None
    assert len(driver.calls) == 3


@pytest.mark.asyncio
async def test_unverified_during_grading_keeps_candidate_locked(
    task, record, monkeypatch
):
    visits = []

    async def gate(files, cases):
        visits.append(cases)
        if len(visits) == 2:
            raise isolated.Unavailable()
        return {"prepare": []}

    monkeypatch.setattr(codecheck, "matrix", gate)
    driver = Driver(PROGRAM)
    with pytest.raises(Hold, match="UNVERIFIED"):
        await Run(record, driver, task, "local-first", []).run(PRIVATE)
    assert record.summary((task.id, "local-first"))["status"] == "unverified"
    assert (await Run(record, driver, task, "local-first", []).run(PRIVATE))[
        "status"
    ] == "passed"
    assert len(driver.calls) == 1 and visits[1:] == [PRIVATE, PRIVATE]


@pytest.mark.asyncio
async def test_freeze_detects_case_changes_before_invocation(
    tmp_path, task, monkeypatch
):
    (tmp_path / "briefs.json").write_text(json.dumps([task.model_dump()]))
    other = tmp_path / "heldout.json"
    other.write_text(json.dumps({task.id: PRIVATE}))
    opts = SimpleNamespace(
        folder=tmp_path,
        db="results.sqlite3",
        workers=["x"],
        lead="codex",
        arms=["codex-alone", "local-first"],
        count=1,
        freeze=True,
        approve_online=None,
    )
    monkeypatch.setattr(
        code_pilot, "Live", lambda *args: pytest.fail("model unexpectedly prepared")
    )
    await code_pilot.main(opts)
    cfg = json.loads((tmp_path / "freeze.json").read_text())
    assert (cfg["max_local"], cfg["max_online"]) == (2, 2)
    opts.freeze = False
    opts.approve_online = 2
    other.write_text(other.read_text() + " ")
    with pytest.raises(ValueError, match="freeze"):
        await code_pilot.main(opts)
    assert not (tmp_path / "results.sqlite3").exists()


@pytest.mark.asyncio
async def test_public_hidden_input_overlap_is_rejected(task, record):
    driver = Driver()
    with pytest.raises(ValueError, match="distinct"):
        await Run(record, driver, task, "local-first", []).run(
            {"prepare": [{"data": 2, "expected": 999}]}
        )
    assert not driver.calls
