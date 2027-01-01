"""Exercise the whole custom path with a fake model boundary and real SQLite."""

import hashlib
import io
import json
import zipfile
from uuid import uuid4

import pytest
from pydantic import ValidationError

from mate import artifact, custom
from mate.domain import Member, RequestPlan
from mate.engine import Engine
from mate.store import Store


def request(n=6, **overrides):
    members = [Member(provider="codex", model="lead")] + [
        Member(provider="ollama", model=f"local-{i}") for i in range(1, n + 1)
    ]
    return RequestPlan(
        **{
            "id": uuid4(),
            "prompt": "Build a contact list",
            "mode": "custom",
            "members": members,
            "limit": n + 2,
            **overrides,
        }
    )


class Team:
    def __init__(self, tools):
        self.tools = tools
        self.calls = []
        self.files = {
            "schema.sql": "CREATE TABLE IF NOT EXISTS people (id INTEGER PRIMARY KEY, name TEXT);",
            "index.html": '<html><head><meta name="viewport" content="width=device-width"><style>body{margin:1em}</style></head><body><form id="new-entry"></form><script src="app.js"></script></body></html>',
            "app.js": "const form=document.getElementById('new-entry'); fetch('/people');",
            "server.py": """import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer
raise RuntimeError('Never execute this test file')
class People(BaseHTTPRequestHandler):
    def do_GET(self): pass
sqlite3.connect('people.db').executescript(open('schema.sql').read())
HTTPServer(('127.0.0.1', 8765), People).serve_forever()""",
        }
        self.assign = list(custom.FILES)
        self.empty_advice = False
        self.interfaces = {
            "storage": "people(id, name)",
            "http": "GET /people",
            "dom": "form#new-entry",
            "static_ids": ["new-entry"],
        }

    def check(self, member):
        pass

    async def call(self, member, prompt, *, workspace, short, structured):
        data = json.loads(prompt.rsplit("\n\n", 1)[1])
        assert workspace is None and not short
        self.calls.append((member.model, data))
        if member.model == "lead":
            assert structured
            if "specialists" in data:
                return json.dumps(
                    {
                        "contract": "Track contacts",
                        **({"probe": self.probe} if hasattr(self, "probe") else {}),
                        "interfaces": self.interfaces,
                        "criteria": ["People", "Form"],
                        "tasks": [
                            {
                                "slot": i + 1,
                                "prompt": "Create the file",
                                "reason": "Matches the specialty",
                                "owns": [key],
                            }
                            for i, key in enumerate(self.assign)
                        ],
                    }
                )
            return json.dumps(
                {
                    "scores": [
                        {"criterion": s, "score": 62, "evidence": "Tests needed"}
                        for s in data["criteria"]
                    ],
                    "suggestions": ["Verify with a browser"],
                }
            )
        if data["owns"] == ["schema.sql"]:
            assert structured["required"] == ["schema.sql"]
            return json.dumps({"schema.sql": self.files["schema.sql"]})
        assert not structured
        if not data["owns"]:
            return "" if self.empty_advice else "Feedback from " + member.model
        return self.files[data["owns"][0]]


@pytest.fixture
def engine(tmp_path, monkeypatch):
    async def page_only(files, mode):
        assert mode == "custom" and set(files) == set(custom.FILES)
        return {
            "status": "partial",
            "issues": ["Page only"],
            "checks": ["Offline"],
            "widths": [],
        }

    monkeypatch.setattr("mate.browsercheck.check_browser", page_only)
    return Engine(Store(tmp_path / "qa.sqlite3"), Team(tmp_path))


async def submit(engine, plan):
    chat = engine.submit(plan)
    await engine.tasks[str(plan.id)]
    return engine.db.conversation(chat)[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [4, 5, 6])
async def test_complete_staged_handoff_and_exact_download(engine, count, monkeypatch):
    def never(*args):
        pytest.fail(
            "Custom projects cannot call a built-in app generator or execute generated Python."
        )

    monkeypatch.setattr("mate.studio.render", never)
    monkeypatch.setattr("mate.browsercheck._records_page", never)
    monkeypatch.setattr("mate.artifact.app_document", never)
    plan = request(count)
    row = await submit(engine, plan)
    assert row["state"] == "done", row["error"]
    assert row["used"] == count + 2
    hub = engine.hub
    assert [step["member"] for step in row["steps"]] == [
        0,
        4,
        1,
        2,
        3,
        *range(5, count + 1),
        0,
    ]
    assert [s["slot"] for s in hub.calls[0][1]["specialists"]] == [1, 2, 3, 4]
    assert [s["focus"] for s in hub.calls[0][1]["specialists"]] == [
        "Engineering",
        "Design",
        "Engineering",
        "Engineering",
    ]
    workers = dict(hub.calls[1:-1])
    for data in workers.values():
        assert data["interfaces"] == hub.interfaces
    assert workers["local-1"]["schema.sql"] == hub.files["schema.sql"]
    assert 'id="new-entry"' in workers["local-3"]["html_markup"]
    assert "<style" not in workers["local-3"]["html_markup"]
    score = hub.calls[-1][1]
    assert score["advisory_notes"] == {
        str(i): "Feedback from local-" + str(i) for i in range(5, count + 1)
    }
    assert score["browser_test"]["status"] == "partial"
    assert score["files"] == hub.files
    for slot in range(5, count + 1):
        review = workers["local-" + str(slot)]
        assert review["browser_test"] == score["browser_test"]
        assert review["focus"] == custom.FOCUS[slot - 1]
        assert review["owns"] == []
        assert review["source"] == hub.files and review["checks"] == score["checks"]
        assert review["draft_sha256"] == score["draft_sha256"]
        assert "do_GET" in review["named_functions"]["server.py"]
    assert row["review"]["file_digests"] == {
        key: hashlib.sha256(value.encode()).hexdigest()
        for key, value in hub.files.items()
    }
    mode, files = engine.db.artifact(str(plan.id))
    with zipfile.ZipFile(io.BytesIO(artifact.bundle(mode, files))) as archive:
        assert set(archive.namelist()) == set(hub.files)
        assert all(
            archive.read(key) == text.encode() for key, text in hub.files.items()
        )


@pytest.mark.asyncio
async def test_final_quota_retains_custom_files_and_both_advisors(engine, monkeypatch):
    from mate.domain import RateLimited

    plan = request(limit=9, backups=True)
    raw = engine.hub.call
    attempts = 0

    async def limited(member, prompt, **kwargs):
        nonlocal attempts
        if member.provider == "codex" and "draft_sha256" in prompt:
            attempts += 1
            if attempts == 1:
                raise RateLimited("Wait", 1)
        return await raw(member, prompt, **kwargs)

    monkeypatch.setattr(engine.hub, "call", limited)
    row = await submit(engine, plan)
    rid = row["id"]
    assert (row["state"], row["saved_steps"], row["used"]) == ("paused", 7, 8)
    assert not row["files"] and "CREATE TABLE" not in json.dumps(row)
    restarted = Engine(Store(engine.db.path), engine.hub)
    restarted.resume(rid, automatic=True)
    await restarted.tasks[rid]
    done = restarted.db.conversation(rid)[0]
    assert done["state"] == "done" and done["used"] == 9 and attempts == 2
    assert restarted.db.artifact(rid)[1] == engine.hub.files
    assert len(engine.hub.calls) == 8
    assert len(done["review"]["advisory_notes"]) == 2


@pytest.mark.asyncio
async def test_style_class_names_reach_interaction_builder(engine):
    hub = engine.hub
    hub.files["index.html"] = hub.files["index.html"].replace(
        "body{margin:1em}",
        ".card-item .status{margin:0.25em} .status.done{color:green}",
    )
    row = await submit(engine, request())
    assert row["state"] == "done", row["error"]
    client = dict(hub.calls[1:-1])["local-3"]
    assert client["available_css_classes"] == ["card-item", "done", "status"]
    assert "color:green" not in client["html_markup"]


@pytest.mark.asyncio
async def test_wrong_assignment_stops_before_model_work(engine):
    engine.hub.assign.reverse()
    row = await submit(engine, request())
    assert row["state"] == "failed" and row["used"] == 1 and not row["files"]


@pytest.mark.asyncio
async def test_invalid_sql_stops_before_advisors(engine):
    engine.hub.files["schema.sql"] = "not sql"
    row = await submit(engine, request())
    assert (
        row["state"] == "failed"
        and "schema.sql" in row["error"]
        and row["used"] == 2
        and not row["files"]
    )


@pytest.mark.asyncio
async def test_missing_requested_input_stops_before_script_generation(engine):
    engine.hub.interfaces["static_ids"].append("search")
    row = await submit(engine, request())
    assert row["state"] == "failed" and row["used"] == 4
    assert "missing controls" in row["error"]


@pytest.mark.asyncio
async def test_unimplemented_method_stops_before_interface_and_reviews(engine):
    engine.hub.interfaces["http"] = (
        "GET /people, POST /people, PATCH /people/{id}, DELETE /people/{id}"
    )
    row = await submit(engine, request())
    assert row["state"] == "failed" and row["used"] == 3
    assert "DELETE, PATCH, POST" in row["error"]
    assert engine.hub.calls[2][1]["required_handler_methods"] == [
        "do_DELETE",
        "do_GET",
        "do_PATCH",
        "do_POST",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "calls"), [("index.html", 4), ("server.py", 3), ("app.js", 5)]
)
async def test_stop_on_invalid_handoff(engine, name, calls):
    engine.hub.files[name] = "stub"
    row = await submit(engine, request())
    assert row["state"] == "failed" and row["used"] == calls and not row["files"]


@pytest.mark.asyncio
async def test_no_silent_advisor_skip_or_edit(engine):
    original = request()
    await submit(engine, original)
    engine.hub.empty_advice = True
    second = await submit(engine, request(chat=original.id, revise_from=original.id))
    assert second["state"] == "failed" and second["used"] == 7 and not second["files"]
    assert engine.db.artifact(str(original.id))[1] == engine.hub.files


@pytest.mark.parametrize(
    "options",
    [
        {"n": 3},
        {"n": 7},
        {"native": True},
        {"limit": 7},
        {"members": [Member(provider="ollama", model=str(i)) for i in range(5)]},
    ],
)
def test_team_contract(options):
    with pytest.raises(ValidationError):
        request(**options)


def test_both_advisors_get_both_sides_of_their_interface():
    files = {name: "A" * 16000 for name in custom.FILES}
    files["schema.sql"] = "A" * 260
    for slot in [5, 6]:
        evidence = custom.evidence(slot, files, 6000)
        assert len(evidence["source"]["app.js"]) > 2000
        if slot == 5:
            assert evidence["source"]["schema.sql"] == files["schema.sql"]
            assert "server.py" in evidence["source"]
        else:
            assert "index.html" in evidence["source"]
        assert "app.js" in evidence["excerpted_files"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage", ["unavailable", "failed", "success", "cleanup", "local", "hidden"]
)
async def test_protected_skills_and_checks_before_paid_work(engine, monkeypatch, stage):
    engine.hub.probe = {
        "collection": "/api/people",
        "create": "/api/add",
        "fields": ["name"],
        "form": "new-entry",
        "rows": "rows",
        "feedback": "notice",
    }
    engine.hub.interfaces["static_ids"].extend(["name", "rows", "notice"])
    engine.hub.files["index.html"] = engine.hub.files["index.html"].replace(
        "</form>",
        '<label for="name">Name</label><input id="name"></form><ul id="rows"></ul><style>#notice{display:none}</style><p id="notice"></p>',
    )

    async def backend(files, probe, **kw):
        assert kw == {"strict_types": True, "extended": True, "same_origin": True}
        return ["Verified the API"]

    monkeypatch.setattr("mate.workflow.backend_check", backend)

    async def preflight():
        return stage != "unavailable"

    async def fake_browser(*args, **kwargs):
        return {
            "status": "failed" if stage in ("failed", "cleanup") else "passed",
            "isolated": True,
            "issues": ["Close the isolated test browser did not complete."]
            if stage == "cleanup"
            else [],
            "checks": [],
            "widths": [],
        }

    monkeypatch.setattr("mate.browsercheck.ready_for_testing", preflight)
    monkeypatch.setattr("mate.browsercheck.check_browser", fake_browser)
    edits = []
    if stage == "hidden":
        original = engine.hub.call

        async def reply(member, prompt, **kw):
            data = json.loads(prompt.rsplit("\n\n", 1)[-1])
            if data.get("candidate"):
                assert member.model == "local-2" and "notice" in data["issue"]
                assert all(m != "local-3" for m, _ in engine.hub.calls)
                edits.append(member.model)
                return json.dumps({"old": "display:none", "new": "display:block"})
            return await original(member, prompt, **kw)

        monkeypatch.setattr(engine.hub, "call", reply)
    else:
        engine.hub.files["index.html"] = engine.hub.files["index.html"].replace(
            "display:none", "display:block"
        )
    row = await submit(
        engine,
        request(
            isolated_test=True,
            protect_credits=True,
            backups=True,
            skill_pack=True,
            limit=7 if stage == "local" else 11,
            local_review=stage == "local",
            skill_note={"slot": 2, "name": "accent-guide", "text": "Use one accent."},
        ),
    )
    calls = engine.hub.calls
    if stage == "unavailable":
        assert row["state"] == "paused" and not calls and row["used"] == 0
        return
    assert sum(m == "lead" for m, _ in calls) == (
        2 if stage in ("success", "hidden") else 1
    )
    assert all("role_guidance" in data for m, data in calls if m != "lead")
    js = next(data for m, data in calls if m == "local-3")
    assert "feedback_visibility" not in js
    if stage == "hidden":
        assert edits == ["local-2"] and row["used"] == 9
        assert "display:block" in engine.db.artifact(row["id"])[1]["index.html"]
    assert "<style" not in js["html_markup"]
    assert [m for m, data in calls if data.get("selected_skill")] == ["local-2"]
    if stage == "local":
        assert row["state"] == "done" and row["used"] == 7
        assert row["review"]["overall"] is None and row["review"]["scores"] == []
        assert set(row["review"]["advisory_notes"]) == {"5", "6"}
        report = engine.db.build_report(row["id"])
        assert report["matches_review"] and report["usage"]["online"] == 1
        assert all(person["accepted"] == 1 for person in report["participants"])
    elif stage in ("success", "hidden"):
        assert "Verified the API" in row["review"]["browser"]["checks"]
        assert (
            row["state"] == "done" and row["review"]["selected_skill"] == "accent-guide"
        )
    else:
        assert row["state"] == "paused" and row["used"] == 5


def test_local_review_requires_tested_custom_app_and_two_advisors():
    with pytest.raises(ValidationError):
        request(5, local_review=True, protect_credits=True, isolated_test=True)
    with pytest.raises(ValidationError):
        request(local_review=True)


def test_local_review_store_refuses_a_grade_even_with_spare_calls(tmp_path):
    from mate.domain import Quota

    db = Store(tmp_path / "trial.db")
    plan = request(
        local_review=True, protect_credits=True, isolated_test=True, limit=13
    )
    db.submit(plan)
    rid = str(plan.id)
    db.start(rid)
    db.reserve(
        rid,
        "Assign specialist work",
        0,
        name="0/1/Assign specialist work",
        protect=True,
    )
    with pytest.raises(Quota):
        db.reserve(
            rid,
            "Score against the brief",
            0,
            name="0/2/Score against the brief",
            protect=True,
        )
    assert db.used_calls(rid) == 1


@pytest.mark.asyncio
async def test_unverifiable_managed_plan_stops_before_building(engine, monkeypatch):
    async def ready():
        return True

    monkeypatch.setattr("mate.browsercheck.ready_for_testing", ready)
    row = await submit(
        engine,
        request(
            isolated_test=True, protect_credits=True, backups=True, skill_pack=True
        ),
    )
    assert (
        row["state"] == "paused"
        and row["used"] == 1
        and "no supported runtime test" in row["error"]
    )


def test_reject_wildcard_origin():
    from mate import source_checks
    from mate.domain import BadOutput

    with pytest.raises(BadOutput, match="wildcard"):
        source_checks.check_backend(
            "handler.send_header('Access-Control-Allow-Origin', '*')"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("ambiguous", [False, True])
async def test_repair_is_bounded_and_must_pass_same_api_gate(
    engine, monkeypatch, ambiguous
):
    from mate import manager
    from mate.domain import BadOutput

    async def ready():
        return True

    async def browser(*args, **kwargs):
        return {
            "status": "passed",
            "isolated": True,
            "checks": [],
            "issues": [],
            "widths": [320],
        }

    validated = []
    engine.hub.probe = {
        "collection": "/api/people",
        "create": "/api/add",
        "fields": ["name"],
        "form": "new-entry",
        "rows": "rows",
    }
    engine.hub.interfaces["static_ids"].extend(["name", "rows"])
    engine.hub.files["index.html"] = engine.hub.files["index.html"].replace(
        "</form>",
        '<label for="name">Name</label><input id="name"></form><ul id="rows"></ul>',
    )
    source = engine.hub.files["server.py"]

    async def verify(files, *args, **kwargs):
        validated.append(files["server.py"])
        if len(validated) == 1:
            raise BadOutput(
                "The isolated server could not save each record with a unique integer id and return it on GET."
            )
        return ["Revalidated"]

    original = engine.hub.call
    repairs = []

    async def respond(m, prompt, **kwargs):
        data = json.loads(prompt.rsplit("\n\n", 1)[-1])
        if "candidate" in data:
            assert kwargs["structured"]["required"] == ["old", "new"]
            assert (
                m.model == "local-1"
                and data["candidate"] == source
                and manager.CAP.get() <= 960
            )
            repairs.append(m.model)
            return json.dumps(
                {"old": "import" if ambiguous else "pass", "new": "return None"}
            )
        return await original(m, prompt, **kwargs)

    monkeypatch.setattr("mate.workflow.backend_check", verify)
    monkeypatch.setattr("mate.browsercheck.ready_for_testing", ready)
    monkeypatch.setattr("mate.browsercheck.check_browser", browser)
    monkeypatch.setattr(engine.hub, "call", respond)
    row = await submit(
        engine,
        request(
            isolated_test=True,
            protect_credits=True,
            backups=True,
            skill_pack=True,
            limit=11,
        ),
    )
    assert row["state"] == "done", row["error"]
    assert repairs == ["local-1"]
    assert validated == [
        source,
        source if ambiguous else source.replace("pass", "return None"),
    ]
    assert engine.db.artifact(row["id"])[1]["server.py"] == validated[-1]
    assert sum(m == "lead" for m, _ in engine.hub.calls) == 2
    assert row["used"] == 9 + int(ambiguous)


@pytest.mark.asyncio
@pytest.mark.parametrize("errors,owner", [(1, 4), (2, 1)])
async def test_bounded_local_correction_before_backup(
    engine, monkeypatch, errors, owner
):
    async def ready():
        return True

    async def browser(*args, **kwargs):
        return {
            "status": "passed",
            "checks": [],
            "widths": [],
            "issues": [],
            "isolated": True,
        }

    monkeypatch.setattr("mate.browsercheck.ready_for_testing", ready)
    monkeypatch.setattr("mate.browsercheck.check_browser", browser)
    calls = []
    original = engine.hub.call

    async def respond(member, prompt, **kwargs):
        raw = await original(member, prompt, **kwargs)
        data = engine.hub.calls[-1][1]
        if data.get("owns") == ["schema.sql"]:
            calls.append((member.model, prompt))
            if len(calls) <= errors:
                return json.dumps(
                    {
                        "schema.sql": "CREATE TABLE people (name TEXT) CHECK(name IS NOT NULL);"
                    }
                )
        return raw

    monkeypatch.setattr(engine.hub, "call", respond)
    row = await submit(
        engine,
        request(isolated_test=True, protect_credits=True, backups=True, limit=10),
    )
    assert row["state"] == "done" and row["used"] == 8 + errors, row["error"]
    assert calls[0][0] == calls[1][0] == "local-4"
    assert "SQLite rejected a CHECK constraint" in calls[1][1]
    assert row["review"]["actors"]["4"] == owner
    assert sum(m == "lead" for m, _ in engine.hub.calls) == 2


@pytest.mark.asyncio
async def test_missing_sql_runner_never_creates_repair_or_sql_pass(engine, monkeypatch):
    from mate import isolated, verification

    async def missing(self):
        raise isolated.Unavailable()

    monkeypatch.setattr(isolated.Runner, "preflight", missing)
    row = await submit(engine, request(4, limit=8))
    assert row["state"] == "done" and "batch_repair" not in row
    report = engine.db.build_report(row["id"])
    verdict = verification.original(
        "custom",
        report["runtime"],
        report["source_checks"],
        report["matches_review"],
        report["public_checks"],
    )
    assert verdict["status"] == verdict["checks"]["sql"] == "UNVERIFIED"
    assert any("Docker Desktop" in reason for reason in verdict["reasons"])
    assert not any("applied twice" in label for label in report["source_checks"])


@pytest.mark.asyncio
async def test_one_combined_decision_for_backend_and_layout_failures(
    engine, monkeypatch
):
    from mate import verification
    from mate.domain import BadOutput

    engine.hub.probe = {
        "collection": "/api/people",
        "create": "/api/add",
        "form": "new-entry",
        "fields": ["name"],
        "rows": "rows",
    }
    engine.hub.interfaces["static_ids"].extend(["name", "rows"])
    engine.hub.files["index.html"] = engine.hub.files["index.html"].replace(
        "</form>",
        '<label for="name">Name</label><input id="name"></form><ul id="rows"></ul>',
    )

    async def backend(*args, **kwargs):
        raise BadOutput("Rejected a valid record.")

    async def browser(*args, **kwargs):
        return {
            "status": "failed",
            "isolated": True,
            "issues": ["Horizontal overflow at 320px."],
            "checks": [],
            "widths": [320],
        }

    monkeypatch.setattr("mate.workflow.backend_check", backend)
    monkeypatch.setattr("mate.browsercheck.check_browser", browser)
    row = await submit(engine, request(4, isolated_test=True))
    assert row["state"] == "paused", row.get("error")
    offer = row["batch_repair"]
    assert offer["paths"] == ["index.html", "server.py"]
    assert (
        "Rejected a valid record." in offer["prompt"]
        and "overflow at 320px" in offer["prompt"]
    )
    await engine.decide_repair(row["id"], offer["digest"], False)
    report = engine.db.build_report(row["id"])
    verdict = verification.original(
        "custom",
        report["runtime"],
        report["source_checks"],
        report["matches_review"],
        report["public_checks"],
    )
    assert (
        verdict["status"]
        == verdict["checks"]["backend"]
        == verdict["checks"]["browser"]
        == "FAILED"
    )
    assert report["usage"]["online"] == 1
    assert engine.db.artifact(row["id"])[1] == engine.hub.files


@pytest.mark.asyncio
async def test_full_custom_repair_rechecks_saved_bytes_in_docker_and_chromium(tmp_path):
    """Synthetic model boundary. Both sets of SQL, HTTP and browser tests are real."""
    from mate import isolated, verification

    try:
        await isolated.Runner().preflight()
    except isolated.Unavailable:
        pytest.skip("Pinned Docker image unavailable")

    class FixtureTeam(Team):
        def __init__(self, root):
            super().__init__(root)
            self.repairs = []

        async def check_repair_model(self, member):
            assert member.provider == "codex" and member.model == "lead"

        async def call(self, member, prompt, **kw):
            if prompt.startswith("Make the smallest edits"):
                self.repairs.append(prompt)
                assert member.provider == "codex"
                return json.dumps(
                    {
                        "edits": [
                            {
                                "path": "index.html",
                                "old": "width:500px",
                                "new": "max-width:500px",
                            }
                        ]
                    }
                )
            return await super().call(member, prompt, **kw)

    team = FixtureTeam(tmp_path)
    team.probe = {
        "collection": "/api/people",
        "create": "/api/add",
        "form": "new-entry",
        "fields": ["name"],
        "rows": "rows",
    }
    team.interfaces.update(
        http="GET /api/people, POST /api/add", static_ids=["new-entry", "name", "rows"]
    )
    team.files[
        "index.html"
    ] = """<html><head><meta name="viewport" content="width=device-width">
<style>body{margin:0;width:500px}li{overflow-wrap:anywhere}</style></head>
<body><form id="new-entry"><label for="name">Name</label><input id="name"><button>Save</button>
</form><ul id="rows"></ul><script src="app.js"></script></body></html>"""
    team.files["app.js"] = """async function load(){
const people=await (await fetch('/api/people')).json();
document.querySelector('#rows').replaceChildren(...people.map(p=>{
const row=document.createElement('li');row.textContent=p.name;return row;}))}
document.querySelector('form').onsubmit=async event=>{
event.preventDefault();await fetch('/api/add',{method:'POST',body:JSON.stringify({
name:document.querySelector('#name').value})});await load()};load();"""
    team.files["server.py"] = """import json,sqlite3
from http.server import HTTPServer,BaseHTTPRequestHandler
from pathlib import Path
db=sqlite3.connect('people.db')
db.executescript(Path('schema.sql').read_text())
class Handler(BaseHTTPRequestHandler):
    def send(self,data,status=200,kind='application/json'):
        self.send_response(status)
        self.send_header('Content-Type',kind)
        self.end_headers()
        self.wfile.write(data if isinstance(data,bytes) else json.dumps(data).encode())
    def do_GET(self):
        if self.path=='/':return self.send(Path('index.html').read_bytes(),200,'text/html')
        if self.path=='/app.js':return self.send(Path('app.js').read_bytes(),200,'text/javascript')
        self.send([dict(id=i,name=n) for i,n in db.execute('SELECT id,name FROM people ORDER BY id')])
    def do_POST(self):
        if self.headers.get('Host')!='127.0.0.1:8765' or self.headers.get('Origin','http://127.0.0.1:8765')!='http://127.0.0.1:8765':
            return self.send({},403)
        try:
            name=json.loads(self.rfile.read(int(self.headers['Content-Length'])))['name']
            if not isinstance(name,str):raise ValueError()
        except (ValueError,KeyError,TypeError):return self.send({},400)
        db.execute('INSERT INTO people(name) VALUES(?)',(name,))
        db.commit()
        self.send({})
HTTPServer(('127.0.0.1',8765),Handler).serve_forever()"""
    engine = Engine(Store(tmp_path / "test.db"), team)
    plan = request(4, isolated_test=True, protect_credits=True)
    row = await submit(engine, plan)
    assert row["state"] == "paused" and "batch_repair" in row, row.get("error")
    offer = row["batch_repair"]
    assert offer["paths"] == ["index.html"]
    assert "390px" in offer["prompt"] and "320px" in offer["prompt"]
    assert not team.repairs and row["used"] == 5
    await engine.decide_repair(row["id"], offer["digest"], True)
    await engine.tasks[row["id"]]
    assert team.repairs == [offer["prompt"]]
    report = engine.db.build_report(row["id"])
    assert report["matches_review"] and report["usage"]["online"] == 2
    assert report["files"] == verification.fingerprints(
        team.files
        | {
            "index.html": team.files["index.html"].replace(
                "width:500px", "max-width:500px"
            )
        }
    )
    verdict = verification.original(
        "custom",
        report["runtime"],
        report["source_checks"],
        report["matches_review"],
        report["public_checks"],
    )
    assert verdict["status"] == "PASSED", (verdict, report["runtime"])
    assert verdict["checks"] == dict.fromkeys(
        ("browser", "sql", "backend", "source"), "PASSED"
    )
    assert (
        sum(m == "lead" for m, _ in engine.hub.calls) == 1
    )  # plan only, repair tracked separately
