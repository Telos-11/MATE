"""Contract tests for the component-based app builder, from provider calls to saved drafts."""

import json
from copy import deepcopy
from uuid import uuid4

import pytest

from mate import browsercheck, studio
from mate.domain import BadOutput, Member, Problem, RequestPlan
from mate.engine import Engine
from mate.store import Store


@pytest.fixture
def parts():
    return {
        "records": {
            "title_label": "Project",
            "title_hint": "A short title",
            "extra": [
                {"label": "Stage", "kind": "choice", "options": "New, Ready, Done"},
                {"label": "Due", "kind": "date", "options": ""},
            ],
        },
        "content": {
            "name": "Projects",
            "introduction": "Track project stages.",
            "collection": "All projects",
            "empty_heading": "Your first project",
            "empty_hint": "Add a project to start.",
        },
        "workflow": {
            "order": "newest",
            "display": "cards",
            "search_hint": "Find a project",
            "add": "Add project",
            "edit": "Edit",
            "save": "Save changes",
            "cancel": "Cancel",
            "delete": "Delete",
            "saved_message": "Saved",
            "deleted_message": "Deleted",
            "error_message": "Could not save.",
        },
        "theme": {
            "palette": "pine",
            "typography": "editorial",
            "density": "comfortable",
            "layout": "side",
        },
    }


def test_schema_is_closed_inlined_and_limited_to_owned_parts():
    schema = studio.schema_for(["records", "content"])
    assert schema["required"] == ["records", "content"]
    assert set(schema["properties"]) == {"records", "content"}
    assert "$ref" not in json.dumps(schema)
    record = schema["properties"]["records"]
    fields = record["properties"]["extra"]
    assert fields["maxItems"] == 5
    assert set(fields["items"]["required"]) == {"label", "kind", "options"}
    for obj in (schema, record, fields["items"]):
        assert obj["additionalProperties"] is False


@pytest.mark.parametrize(
    "field",
    [
        {"label": "  STAge ", "kind": "text", "options": ""},
        {"label": "project", "kind": "text", "options": ""},
        {"label": "Status", "kind": "choice", "options": " , , "},
        {"label": "Days", "kind": "number", "options": 0},
        {"label": "Color", "kind": "color", "options": ""},
        {"label": " ", "kind": "date", "options": ""},
        {"label": "Color", "kind": "text", "options": "", "html": "custom"},
    ],
)
def test_record_validation_rejects_ambiguous_or_untyped_fields(parts, field):
    parts["records"]["extra"].append(field)
    with pytest.raises(BadOutput):
        studio.parse_parts(json.dumps(parts), studio.PARTS)


def test_every_requested_part_is_required_and_duplicate_keys_are_ambiguous(parts):
    raw = json.dumps({"theme": parts["theme"]})
    with pytest.raises(BadOutput, match="only its own"):
        studio.parse_parts(raw, ["theme", "records"])
    duplicate = raw.replace('"palette":', '"palette":"cobalt","palette":')
    with pytest.raises(BadOutput, match="duplicate"):
        studio.parse_parts(duplicate, ["theme"])


def test_delimiters_markup_and_unicode_round_trip_as_data(parts):
    text = f'</script><div title="A & B">雪</div>{studio.END}\u2028🏠'
    parts["content"]["introduction"] = text
    files = studio.render(parts)
    source = files["index.html"]
    assert text not in source
    assert source.count(studio.END) == 1
    assert studio.previous(files) == parts
    assert studio.previous({"index.html": source + "<!-- custom copy -->"}) is None
    assert studio.previous({**files, "notes.md": "Preserve"}) is None
    assert studio.previous({"index.html": source.replace('"pine"', "false")}) is None


class Hub:
    """Fake only the provider boundary. Leave the coordinator, engine and SQLite intact."""

    def __init__(self, tools, parts):
        self.tools = tools
        self.parts = parts
        self.calls = []
        self.keys = studio.PARTS
        self.extra_reply = {}
        self.criteria = ["Data entry", "Readable design"]
        self.fields = ["Project", "Stage", "Due"]

    def check(self, member):
        assert member.provider in {"codex", "ollama"}

    async def call(self, member, prompt, *, workspace, short, structured):
        assert workspace is None and not short
        data = json.loads(prompt.rsplit("\n\n", 1)[1])
        self.calls.append((member.model, data, structured))
        if member.provider == "codex":
            if "specialists" in data:
                count = len(data["specialists"])
                return json.dumps(
                    {
                        "contract": "Track project stages using the agreed fields.",
                        "fields": self.fields,
                        "criteria": self.criteria,
                        "tasks": [
                            {
                                "slot": slot,
                                "owns": self.keys[slot - 1 :: count],
                                "prompt": f"Work on part {slot}.",
                                "reason": f"Fit for role {slot}.",
                            }
                            for slot in reversed(range(1, count + 1))
                        ],
                    }
                )
            return json.dumps(
                {
                    "scores": [
                        {"criterion": c, "score": 75, "evidence": "Reviewed draft."}
                        for c in self.criteria
                    ],
                    "suggestions": ["Turn the palette blue."],
                }
            )
        if not data["owns"]:
            return f"QA advice from {member.model}"
        return json.dumps({k: self.parts[k] for k in data["owns"]} | self.extra_reply)


@pytest.fixture
def engine(tmp_path, parts):
    return Engine(Store(tmp_path / "chat.sqlite3"), Hub(tmp_path, parts))


@pytest.fixture
def evidence(monkeypatch):
    results = []

    async def inspect(files, mode):
        assert mode == "app"
        results.append(files.copy())
        return {
            "status": "failed",
            "checks": ["Opened"],
            "issues": ["Failed to save."],
            "widths": [390],
        }

    monkeypatch.setattr(browsercheck, "check_browser", inspect)
    return results


def plan(count=4, **kwargs):
    return RequestPlan(
        id=uuid4(),
        mode="app",
        prompt="Build a project tracker",
        members=[Member(provider="codex", model="lead")]
        + [Member(provider="ollama", model=f"local:{i}") for i in range(1, count + 1)],
        limit=count + 2,
        **kwargs,
    )


async def submit(engine, request):
    chat = engine.submit(request)
    await engine.tasks[str(request.id)]
    return engine.db.conversation(chat)[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2, 3, 4, 6, 8])
async def test_one_owner_per_part_and_extra_specialists_advise_only(
    engine, parts, evidence, count
):
    request = plan(count)
    row = await submit(engine, request)
    assert row["state"] == "done", row["error"]
    assert row["used"] == len(engine.hub.calls) == count + 2
    assert [s["member"] for s in row["steps"]] == [0, *range(1, count + 1), 0]
    assert [c[0] for c in engine.hub.calls] == [
        "lead",
        *[f"local:{i}" for i in range(1, count + 1)],
        "lead",
    ]
    for _, assignment, structured in engine.hub.calls[1:-1]:
        owns = assignment["owns"]
        if owns:
            assert structured == studio.schema_for(owns, engine.hub.fields)
            assert assignment["fields_in_order"] == engine.hub.fields
        else:
            assert structured is False
            assert assignment["specialist_settings"] == parts
            assert assignment["browser_test"] == row["review"]["browser"]
            assert assignment["draft_sha256"] == row["review"]["digest"]
    _, score, _ = engine.hub.calls[-1]
    assert score["provided_runtime"] == studio.RUNTIME
    assert row["review"]["advisory_notes"] == score["advisory_notes"]
    assert score["advisory_notes"] == {
        str(i): f"QA advice from local:{i}" for i in range(5, count + 1)
    }
    assert score["specialist_settings"] == parts
    assert row["review"]["components"] is True
    assert row["review"]["browser"] == score["browser_test"]
    assert score["browser_test"]["status"] == "failed"
    assert "Failed to save." in row["answer"]
    assert "Turn the palette blue." in row["answer"]
    files = engine.db.artifact(str(request.id))[1]
    assert evidence == [files] and score["files"] == files == studio.render(parts)


@pytest.mark.asyncio
async def test_unrequested_form_title_is_rejected_before_testing_or_scoring(
    engine, parts, evidence
):
    records = parts["records"]
    records["title_label"] = "Loan Form"
    records["extra"].insert(0, {"kind": "text", "label": "Project", "options": ""})
    row = await submit(engine, plan())
    assert row["state"] == "failed" and "agreed names" in row["error"]
    assert not evidence and not row["files"]
    schema = engine.hub.calls[1][2]["properties"]["records"]["properties"]
    assert schema["title_label"]["enum"] == ["Project"]
    assert schema["extra"]["maxItems"] == schema["extra"]["minItems"] == 2
    assert schema["extra"]["items"]["properties"]["label"]["enum"] == ["Stage", "Due"]


@pytest.mark.asyncio
async def test_duplicate_field_names_stop_the_plan(engine, evidence):
    engine.hub.fields = ["Project", "project"]
    row = await submit(engine, plan())
    assert row["state"] == "failed" and row["used"] == 1
    assert not evidence


@pytest.mark.asyncio
async def test_revision_uses_approved_settings_and_keeps_original(
    engine, parts, evidence
):
    original = plan()
    first = await submit(engine, original)
    assert first["state"] == "done"
    approved = deepcopy(parts)
    engine.hub.calls.clear()
    parts["theme"]["palette"] = "ocean"
    revision = plan(chat=original.id, revise_from=original.id)
    revision.prompt = "Switch to the ocean palette"
    second = await submit(engine, revision)
    assert second["state"] == "done", second["error"]
    for _, data, _ in engine.hub.calls[:-1]:
        assert data["approved_settings"] == approved
        assert "existing" not in data
    assert engine.db.artifact(str(original.id))[1] == studio.render(approved)
    assert engine.db.artifact(str(revision.id))[1] == studio.render(parts)
    assert evidence == [studio.render(approved), studio.render(parts)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "keys",
    [studio.PARTS[:-1], studio.PARTS + ("records",), studio.PARTS + ("server.py",)],
)
async def test_invalid_ownership_plan_stops_before_any_local_work(
    engine, evidence, keys
):
    engine.hub.keys = keys
    row = await submit(engine, plan())
    assert row["state"] == "failed"
    assert row["used"] == len(engine.hub.calls) == 1
    assert not evidence and not row["files"]


@pytest.mark.asyncio
async def test_unowned_decision_aborts_before_browser_or_scorer(engine, evidence):
    engine.hub.extra_reply = {"unassigned": "also add a file"}
    request = plan()
    row = await submit(engine, request)
    assert row["state"] == "failed" and "only its own" in row["error"]
    assert row["used"] == 5 and not evidence
    assert "review" not in row
    with pytest.raises(Problem, match="No completed files"):
        engine.db.artifact(str(request.id))


@pytest.mark.asyncio
async def test_real_crud_browser_evidence_reaches_review_before_publication(
    engine, parts
):
    parts["content"]["introduction"] = (
        'Projects </script><script>throw Error()</script> & "quotes"'
    )
    row = await submit(engine, plan())
    assert row["state"] == "done", row["error"]
    browser = row["review"]["browser"]
    if browser["status"] == "unavailable":
        pytest.skip("No supported local Playwright Chromium browser installed")
    assert browser["status"] == "passed", browser
    assert browser["widths"] == [1280, 390, 320]
    assert "Updated the same SQLite record" in browser["checks"]
    assert engine.hub.calls[-1][1]["browser_test"] == browser
