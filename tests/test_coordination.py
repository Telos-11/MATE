"""Coordinator contract tests with synthetic providers only."""

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from mate.coordination import coordinate
from mate.domain import Member, Problem

pytestmark = pytest.mark.asyncio


def task(slot, *owns):
    return {
        "slot": slot,
        "owns": list(owns),
        "reason": f"Specialty {slot} matches the assignment.",
        "prompt": f"Implement part {slot} with accessible controls.",
    }


@pytest.fixture
def run(tmp_path, monkeypatch):
    async def offline(files, mode):
        return {
            "status": "unavailable",
            "checks": [],
            "issues": ["Browser not run."],
            "widths": [],
        }

    monkeypatch.setattr("mate.browsercheck.check_browser", offline)
    plan = SimpleNamespace(
        members=[
            Member(provider="codex", model="director"),
            Member(provider="agy", model="example", specialty="Design"),
            Member(provider="ollama", model="local:4b", specialty="Engineering"),
        ],
        mode="build",
        limit=4,
        native=False,
    )
    layout = {
        "contract": "Control #add increases count",
        "criteria": ["Accessible layout", "Add interaction"],
        "tasks": [task(2, "js"), task(1, "html", "css")],
    }
    review = {
        "scores": [
            {
                "criterion": "Add interaction",
                "score": 80,
                "evidence": "Listener is attached.",
            },
            {
                "criterion": "Accessible layout",
                "score": 90,
                "evidence": "Native buttons support keyboard access.",
            },
        ],
        "suggestions": ["Add a reset control."],
    }
    replies = {
        1: {"html": '<button id="add">Add</button>', "css": "button { color: red; }"},
        2: {"js": "const label = 'Added';"},
    }
    calls = []

    async def ask(i, title, instructions, data, **kwargs):
        calls.append((i, title, data, kwargs))
        value = (layout if len(calls) == 1 else review) if i == 0 else replies[i]
        await asyncio.sleep(0)
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, str) else json.dumps(value)

    async def invoke(base=None):
        job = {
            "request": "Build a counter",
            "mode": plan.mode,
            "brief": {"Audience": "Families"},
        }
        return await coordinate(plan, ask, job, base or {}, tmp_path, components=False)

    return SimpleNamespace(
        plan=plan,
        layout=layout,
        review=review,
        replies=replies,
        calls=calls,
        invoke=invoke,
    )


async def test_coordination_preserves_worker_output_and_scores_without_rewriting(run):
    run.replies[2]["js"] += " // " + "x" * 6500
    report, files = await run.invoke()
    assert [i for i, *_ in run.calls] == [0, 1, 2, 0]
    assert len(run.calls) == run.plan.limit
    for _, _, payload, kwargs in run.calls:
        assert not kwargs.get("folder") and not kwargs.get("short")
        assert "Families" in str(payload)
    html = files["index.html"]
    assert run.replies[1]["html"] in html and run.replies[2]["js"] in html
    assert "85/100" in report and "Listener is attached." in report
    assert "Add a reset control." in report and "reset" not in html
    assert "Implement part 1" in report and "Specialty 2" in report
    assert run.calls[-1][2]["files"] == files
    digest = hashlib.sha256(
        json.dumps(
            files, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    assert run.calls[-1][2]["draft_sha256"] == digest
    assert digest in report and "advisory" in report and "not run" in report


async def test_answer_review_uses_prior_source_and_notes_excerpt_limits(run):
    run.plan.mode = "ask"
    run.layout["tasks"] = [task(1), task(2)]
    run.replies.update({1: "A", 2: "B"})
    base = {"large.txt": "0" * 180000, "counter.py": "count = 10"}
    report, files = await run.invoke(base)
    assert not files and "excerpts" in report
    for _, _, payload, _ in run.calls:
        assert payload["existing"]["counter.py"] == "count = 10"
        assert len(payload["existing"]["large.txt"]) < 180000
        assert "large.txt" in payload["excerpted_files"]
    assert hashlib.sha256(b"A\n\nB").hexdigest() in report


async def test_change_cannot_use_an_incomplete_copy_of_a_file(run):
    with pytest.raises(Problem, match="too large"):
        await run.invoke({"index.html": "x" * 250000})
    assert len(run.calls) == 1


async def test_cannot_drop_existing_source_files_by_switching_modes(run):
    with pytest.raises(Problem, match="Code project"):
        await run.invoke({"README.md": "Keep this", "index.html": "<html></html>"})
    assert not run.calls


@pytest.mark.parametrize("bad", ["native", "codex", "solo", "budget", "other-lead"])
async def test_invalid_roster_never_calls_anyone(run, bad):
    if bad == "native":
        run.plan.native = True
    if bad == "codex":
        run.plan.members[1] = Member(provider="codex", model="other")
    if bad == "solo":
        run.plan.members = run.plan.members[:1]
    if bad == "budget":
        run.plan.limit = 3
    if bad == "other-lead":
        run.plan.members[0] = run.plan.members[1]
    with pytest.raises(Problem):
        await run.invoke()
    assert not run.calls


@pytest.mark.parametrize(
    "bad",
    ["missing", "slot", "conflict", "unowned", "files", "criteria", "empty", "bool"],
)
async def test_bad_plan_stops_before_delegation(run, bad):
    tasks = run.layout["tasks"]
    if bad == "missing":
        tasks.pop()
    if bad == "slot":
        tasks[1]["slot"] = 2
    if bad == "conflict":
        tasks[0]["owns"] = ["css"]
    if bad == "unowned":
        tasks[1]["owns"] = ["html"]
    if bad == "files":
        run.layout["files"] = {"unwanted.py": "pass"}
    if bad == "criteria":
        run.layout["criteria"] = ["One", "one"]
    if bad == "empty":
        tasks[1]["prompt"] = "  "
    if bad == "bool":
        tasks[1]["slot"] = True
    with pytest.raises(Problem):
        await run.invoke()
    assert len(run.calls) == 1


@pytest.mark.parametrize(
    "bad",
    [
        Problem("offline"),
        {},
        {"js": ""},
        {"js": "x", "css": "outside ownership"},
        {"js": "</script><script>alert(1)"},
        '{"js":"one","js":"two"}',
    ],
)
async def test_no_unapproved_retry_or_partial_build(run, bad):
    run.replies[2] = bad
    with pytest.raises(Problem):
        await run.invoke()
    assert [i for i, *_ in run.calls] == [0, 1, 2]


@pytest.mark.parametrize("bad", [-1, 101, True, "98", 20.1])
async def test_review_must_be_bounded_integers(run, bad):
    run.review["scores"][0]["score"] = bad
    with pytest.raises(Problem):
        await run.invoke()
    assert len(run.calls) == 4


@pytest.mark.parametrize(
    "bad", ["missing", "duplicate", "unplanned", "rewrite", "blank"]
)
async def test_review_must_use_approved_criteria_and_no_edits(run, bad):
    scores = run.review["scores"]
    if bad == "missing":
        scores.pop()
    if bad == "duplicate":
        scores[0] = scores[1]
    if bad == "unplanned":
        scores[0]["criterion"] = "New criterion"
    if bad == "rewrite":
        run.review["files"] = {"index.html": "replacement"}
    if bad == "blank":
        scores[0]["evidence"] = " "
    with pytest.raises(Problem):
        await run.invoke()
    assert len(run.calls) == 4


async def test_code_merges_owned_paths_preserving_prior_version(run):
    run.plan.mode = "code"
    run.layout["tasks"] = [task(1, "app.py"), task(2, "README.md")]
    run.replies.update({1: {"app.py": "value = 1\n"}, 2: {"README.md": "Setup"}})
    base = {"app.py": "value = 0\n", "notes.txt": "Leave intact"}
    _, files = await run.invoke(base)
    assert files == {**base, **run.replies[1], **run.replies[2]}
    assert base["app.py"] == "value = 0\n"


@pytest.mark.parametrize("other", ["APP.py", "app.py/child", "../escape", "app.py"])
async def test_code_conflicts_stop_before_workers(run, other):
    run.plan.mode = "code"
    run.layout["tasks"] = [task(1, "app.py"), task(2, other)]
    with pytest.raises(Problem):
        await run.invoke()
    assert len(run.calls) == 1


async def test_text_preserves_both_answers(run):
    run.plan.mode = "ask"
    run.layout["tasks"] = [task(1), task(2)]
    run.replies.update({1: "First perspective", 2: "Second perspective"})
    report, files = await run.invoke({"app.py": "unchanged"})
    assert (
        files == {} and "First perspective" in report and "Second perspective" in report
    )
    assert "85/100" in report


async def test_single_file_revision_can_include_read_only_advisors(run):
    run.plan.mode = "code"
    run.layout["tasks"] = [task(1, "app.py"), task(2)]
    run.replies.update({1: {"app.py": "score = 7"}, 2: "Check the default score."})
    report, files = await run.invoke({"app.py": "score = 5", "keep.txt": "stay"})
    assert files == {"app.py": "score = 7", "keep.txt": "stay"}
    assert "Requirements review" in report
    assert run.calls[-1][2]["advisory_notes"] == {"2": "Check the default score."}
    run.calls.clear()
    run.layout["tasks"] = [task(1), task(2)]
    with pytest.raises(Problem):
        await run.invoke()


async def test_local_output_schema_only_allows_owned_keys(run):
    await run.invoke()
    schema = run.calls[2][-1]["structured"]
    assert schema["required"] == ["js"]
    assert set(schema["properties"]) == {"js"}
    assert schema["additionalProperties"] is False


async def test_local_context_prioritizes_current_request_and_required_source():
    from mate.coordination import _bound_local

    info = {
        "request": "Keep all details",
        "brief": {"Must": "Preserve this"},
        "existing": {"main.py": "abc" * 2000},
        "recent_conversation": [{"user": "x" * 10000}, {"user": "recent"}],
    }
    result = _bound_local(info, "Write")
    assert len(info["recent_conversation"]) == 2
    assert result == {**info, "recent_conversation": [{"user": "recent"}]}
    with pytest.raises(Problem, match="too large"):
        _bound_local({**info, "request": "字" * 6000}, "Write")


async def test_only_javascript_worker_gets_detailed_api_instructions(run):
    from mate.coordination import _worker_prompt

    assert "/api/records" not in _worker_prompt("app", ["html"])
    assert "/api/records" in _worker_prompt("app", ["js"])
    await run.invoke()
    assert "<main>" in run.calls[1][2]["output_requirements"]
    assert "JavaScript" in run.calls[2][2]["output_requirements"]


async def test_missing_binding_advisory_is_visible_to_reviewer_and_owner(run):
    run.replies[2]["js"] = """
    const title=document.getElementById('title');
    const save=document.querySelector('#save');
    document.getElementById('add');
    // document.getElementById('ignore')
    """
    report, files = await run.invoke()
    (warning,) = run.calls[-1][2]["integration_warnings"]
    assert warning.endswith("save, title")
    assert warning in report and run.replies[2]["js"] in files["index.html"]


async def test_initial_visibility_is_preserved_but_not_layout_overrides(run):
    button = '<button id="cancel" style="display: none;">Cancel</button>'
    run.replies[1]["html"] = button
    _, files = await run.invoke()
    assert button in files["index.html"]
    run.calls.clear()
    run.replies[1]["html"] = button.replace("none;", "none;color:red;")
    with pytest.raises(Problem, match="boundary"):
        await run.invoke()


async def test_app_enforces_records_contract_without_extra_calls(run):
    run.plan.mode = "app"
    run.replies[2]["js"] = """
    const list = () => fetch('/api/records');
    const save = (id, body) => fetch(id ? '/api/records/' + id : '/api/records',
      {method: id ? 'PATCH' : 'POST', body, headers: {'Content-Type':'application/json'}});
    const remove = id => fetch('/api/records/' + id, {method:'DELETE'});
    """
    _, files = await run.invoke()
    assert set(files) == {"index.html"}
    assert "Records API references" in str(run.calls[-1][2])
    assert "createElement" in run.calls[2][2]["record_rendering_requirement"]
    assert "record_rendering_requirement" not in run.calls[1][2]


async def test_app_refuses_invalid_files_without_repair(run):
    run.plan.mode = "app"
    with pytest.raises(Problem, match="records API"):
        await run.invoke()
    assert len(run.calls) == 3


async def test_all_five_assignment_slots_are_assembled_deterministically(run):
    for i in range(3, 6):
        run.plan.members.append(Member(provider="ollama", model=f"test:{i}"))
    run.plan.limit = 7
    run.layout["tasks"] = [
        task(5, "footer"),
        task(3, "html"),
        task(1, "header"),
        task(2, "css"),
        task(4, "js"),
    ]
    run.replies.update(
        {
            1: {"header": "<header>First</header>"},
            2: {"css": "main{color:red}"},
            3: {"html": "<main>Middle</main>"},
            4: {"js": "void 0;"},
            5: {"footer": "<footer>Last</footer>"},
        }
    )
    _, files = await run.invoke()
    html = files["index.html"]
    assert html.index("<header>") < html.index("<main>") < html.index("<footer>")
    assert len(run.calls) == 7
