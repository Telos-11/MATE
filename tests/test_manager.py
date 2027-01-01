import pytest

from mate import custom, manager, source_checks, workflow
from mate.domain import BadOutput, Member


def test_learning_does_not_publish_project_data():
    rows = [
        ("qwen3:4b", "schema.sql", "done", False),
        ("qwen3:4b", "private/plan.sql", "failed", True),
    ]
    result = manager.stats(rows)
    assert result["qwen3:4b"]["database"]["accepted"] == 1
    assert result["qwen3:4b"]["code"]["limits"] == 1
    assert "private" not in str(result)


def test_work_is_scoped():
    p = workflow.Probe(
        collection="/api/items",
        create="/api/add",
        fields=["name"],
        form="newitem",
        rows="rows",
    )
    data = {
        "request": "Build an app",
        "interfaces": {
            "static_ids": ["rows", "name"],
            "http": "GET /api/items",
            "storage": "items",
            "dom": "layout",
        },
        "test_contract": p.model_dump(),
        "owns": ["schema.sql"],
        "role_guidance": {"sql": "Write SQL"},
    }
    instruction, info = manager.focus("schema.sql", "Write SQL.", data, p)
    assert info["interfaces"] == {"storage": "items"}
    assert (
        "test_contract" not in info and info["role_guidance"] == data["role_guidance"]
    )
    assert len(data["interfaces"]) == 4 and "SQL" in instruction


def test_role_caps():
    assert (
        manager.output_limit("schema.sql") < manager.output_limit("index.html") <= 4096
    )
    assert manager.output_limit("Check backend and data") < manager.output_limit(
        "server.py"
    )
    assert manager.output_limit("Another request") == 4096


def test_local_budget_uses_actual_completion_counts_without_cross_role_leakage():
    history = manager.stats(
        [
            ("worker", "index.html", "done", False, 3100),
            ("worker", "schema.sql", "failed", True, 1152),
        ]
    )
    with manager.allowance("index.html", history["worker"]) as metrics:
        assert 3300 < manager.CAP.get() <= 4096
        manager.measure(
            {"prompt_eval_count": 520, "eval_count": 2800, "message": "private"}
        )
        with manager.allowance("schema.sql", history["worker"]) as inner:
            assert 1152 < manager.CAP.get() < 3300
            manager.measure({"eval_count": -1, "prompt_eval_count": None})
            assert inner == {}
    assert metrics == {
        "prompt_tokens": 520,
        "generated_tokens": 2800,
        "output_cap": 4030,
    }
    assert manager.CAP.get() == 4096


def test_only_a_lone_transport_marker_can_follow_a_complete_html_document():
    html = '<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width"><style>body{margin:0}</style></head><body><script src="app.js"></script></body></html>'
    wrapped = html + "\r\n```"
    with pytest.raises(BadOutput):
        source_checks.check_html(wrapped)
    assert custom.source(wrapped, "index.html")["index.html"] == html
    source_checks.check_html(custom.source(wrapped, "index.html")["index.html"])
    for suffix in ("\nAfterword\n```", "\n```\n```", "\n```\nMore text", "\n```html"):
        with pytest.raises(BadOutput):
            source_checks.check_html(
                custom.source(html + suffix, "index.html")["index.html"]
            )
    assert custom.source(wrapped, "app.js")["app.js"] == wrapped


def test_verified_recommendations_adapt_by_role():
    available = {values[0] for values in manager.PREFERENCES.values()} | {"extra"}
    primary = manager.recommend(available, {})[0]["model"]
    records = manager.stats([(primary, "server.py", "failed", True)])
    suggestions = manager.recommend(available, records)
    assert suggestions[0]["model"] != primary
    assert len({s["model"] for s in suggestions}) == 6
    assert all(s["model"] in available for s in suggestions)


def test_one_model_per_slot():
    team = [Member(provider="codex", model="lead")] + [
        Member(provider="ollama", model="same")
    ] * 6
    with pytest.raises(BadOutput, match="different"):
        manager.validate_team(team)


def test_routing_reserves_the_rare_specialist_across_the_team(monkeypatch):
    monkeypatch.setattr(
        manager,
        "PREFERENCES",
        {"backend": ("universal", "python"), "interface": ("universal",)},
    )
    # Greedy placement would use the only interface specialist for the backend.
    selected = manager.recommend({"universal", "python"}, {})
    assert [s["model"] for s in selected] == ["python", "universal"]
    assert [s["role"] for s in selected] == ["backend", "interface"]
    assert all(s["basis"] == "role" for s in selected)


def test_routing_exposes_counts_never_paths_or_source(monkeypatch):
    recent = manager.stats(
        [
            ("one", "server.py", "done", False, 3000),
            ("one", "server.py", "failed", True, 3600),
        ]
    )
    choice = manager.recommend({"one"}, recent)
    assert choice == [
        {
            "model": "one",
            "basis": "history",
            "role": "backend",
            "accepted": 1,
            "limits": 1,
            "failed": 1,
        }
    ]
    assert manager.recommend(set(), recent) == []


@pytest.mark.parametrize(
    "answer",
    [
        "{}",
        '{"old":"","new":"a"}',
        '{"old":"no","new":"b"}',
        '{"old":"a","new":"a"}',
        '{"old":"b","new":null}',
        '{"old":"b","new":"x","file":"x"}',
    ],
)
def test_correction_must_change_one_unambiguous_block(answer):
    with pytest.raises(BadOutput):
        manager.apply_repair("aba", answer)
    assert manager.apply_repair("aba", '{"old":"b","new":"x"}') == "axa"


def test_manager_only_repairs_small_complete_local_drafts():
    failure = BadOutput(
        "The isolated server could not save each record with a unique integer id and return it on GET."
    )
    draft = "conn = sqlite3.connect(db)\ncursor = conn.cursor()\ncursor.row_factory = sqlite3.Row"
    fix = manager.repair_request(
        "server.py",
        draft,
        failure,
        {"request": "private", "role_guidance": {"data": "Check types."}},
    )
    assert (
        fix["candidate"] == draft
        and "connection" in fix["issue"]
        and "private" not in str(fix)
    )
    assert manager.repair_request("server.py", "x" * 12000, failure, {}) is None
    assert (
        manager.repair_request("server.py", draft, BadOutput("output limit"), {})
        is None
    )
    assert manager.repair_request("index.html", draft, failure, {}) is None


def test_style_repair_limits_the_model_to_one_unique_declaration():
    fault = BadOutput(
        "The page hides the required confirmation #notice with display:none."
    )
    raw = "<style>#other{color:blue} #notice { margin:0; display: none; }</style><p>Unrelated</p>"
    fix = manager.repair_request("index.html", raw, fault, {"feedback": "notice"})
    _, data, schema = manager.repair_context(fix)
    assert "Unrelated" not in str(data) and "#other" not in str(data)
    assert "display: none;" in data["candidate"]
    assert schema["properties"]["old"]["enum"] == ["display: none;"]
    assert manager.complete_repair(
        fix, '{"old":"display: none;","new":"display: block;"}'
    ) == raw.replace("none", "block")
    with pytest.raises(BadOutput):
        manager.complete_repair(fix, '{"old":"margin:0","new":"margin:1px"}')
    duplicate = manager.repair_request(
        "index.html",
        raw.replace("color:blue", "display: none;"),
        fault,
        {"feedback": "notice"},
    )
    assert manager.repair_context(duplicate)[1]["candidate"] == duplicate["candidate"]
