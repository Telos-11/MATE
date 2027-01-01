import json
from types import SimpleNamespace

import pytest

from mate import codecheck
from mate.cardlog import Journal
from mate.cardproviders import Response
from mate.codepilot import Brief, Run, budget


@pytest.fixture
def brief():
    cards = [
        {
            "id": name,
            "task_type": "python",
            "title": "test",
            "difficulty": "hard",
            "goal": "Return input",
            "checks": [{"data": v, "expected": v} for v in ([], [1], [2], [3])],
        }
        for name in ["prepare", "report"]
    ]
    return Brief(id="demo", cards=cards)


BLIND = {
    k: [{"data": ["HIDDEN"], "expected": ["HIDDEN"]}] for k in ("prepare", "report")
}
SOURCE = {
    "prepare": "def normalize(data): return data",
    "report": "def solve(data): return normalize(data)",
}


class Hub:
    lead = SimpleNamespace(model="lead")

    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = []

    async def prepare(self, m):
        return m, None

    async def __call__(self, model, prompt, schema, cap):
        self.calls.append((model, prompt))
        output = next(self.replies)
        return Response(
            output if isinstance(output, str) else json.dumps(output), 10, 2
        )


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "test.sqlite3", {}) as db:
        yield db


def test_budget():
    assert budget("local-first", 2, 2) == (3, 1)
    assert budget("codex-alone", 2) == (0, 1)


@pytest.mark.asyncio
async def test_two_failures_one_local_patch_one_combined_repair(
    monkeypatch, brief, journal
):
    async def checks(files, cases):
        return {
            k: [] if files[k] == SOURCE[k] else ["Wrong output 1", "Wrong output 2"]
            for k in cases
        }

    monkeypatch.setattr(codecheck, "matrix", checks)
    hub = Hub(
        "def normalize(data): return 0",
        "def solve(data): return 0",
        {"old": "return 0", "new": "return 1"},
        SOURCE,
    )
    result = await Run(journal, hub, brief, "local-first", ["wrong-default"]).run(BLIND)
    assert result["status"] == "passed"
    assert [m for m, _ in hub.calls] == ["qwen2.5-coder:7b"] * 3 + ["lead"]
    assert all("HIDDEN" not in prompt for _, prompt in hub.calls)
    assert all(
        s in hub.calls[-1][1]
        for s in ["Wrong output 1", "Wrong output 2", "return 1", "return 0"]
    )
    assert result["local_requests"] == 3 and result["paid_requests"] == 1
