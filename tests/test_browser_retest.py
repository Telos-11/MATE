"""Browser retests use only a saved snapshot and never consume the model budget."""

import asyncio
import hashlib
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from mate import browsercheck, isolated, source_checks
from mate.browsercheck import check_browser as real_browser
from mate.domain import Member, RequestPlan
from mate.server import Access, make_app

pytestmark = pytest.mark.asyncio

RESULT = {
    "status": "failed",
    "checks": ["Opened the page."],
    "issues": ["Failed to edit."],
    "widths": [390],
}


@pytest_asyncio.fixture
async def service(tmp_path, monkeypatch):
    access = Access()
    app = make_app(tmp_path, tmp_path, "http://127.0.0.1:11434", 7420, access)
    engine = app.state.engine
    model = AsyncMock(side_effect=AssertionError("Unexpected model call"))
    monkeypatch.setattr(engine.hub, "call", model)
    check = AsyncMock(return_value=RESULT)
    monkeypatch.setattr(browsercheck, "check_browser", check)
    origin = "http://127.0.0.1:7420"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=origin,
        headers={"Origin": origin, "X-Mate": "1"},
    ) as client:
        assert (
            await client.post(f"/api/runs/{uuid4()}/browser-test")
        ).status_code == 401
        (
            await client.post("/api/unlock", json={"code": access.issue()})
        ).raise_for_status()
        yield client, engine, check
    model.assert_not_called()


def save(db, mode="app", prior=None, *, review=None):
    request = RequestPlan(
        id=uuid4(),
        chat=prior,
        revise_from=prior,
        prompt="Track club events",
        mode=mode,
        members=[Member(provider="ollama", model="test:4b")],
        limit=1,
    )
    rid = str(request.id)
    db.submit(request)
    db.start(rid)
    db.result(db.reserve(rid, "Build", 0), "done", "Done")
    db.finish(
        rid,
        "done",
        "Saved draft",
        {"index.html": f"<main>{rid}</main>"},
        review=review or {"browser": {"status": "passed"}, "overall": 90},
    )
    return request.id


async def test_downloaded_report_is_bound_to_saved_bytes_and_omits_private_text(
    service,
):
    client, engine, check = service
    rid = str(save(engine.db))
    before = engine.db.conversation(rid)
    response = await client.get(f"/api/runs/{rid}/report")
    assert (
        response.status_code == 200
        and "attachment" in response.headers["content-disposition"]
    )
    info = response.json()
    history = (await client.get(f"/api/chats/{rid}")).json()
    assert history[0]["verification"] == info["verification"]
    assert info["verification"]["status"] == "UNVERIFIED"
    assert info["runtime"] == {"status": "passed"}  # original evidence only
    assert info["files"] == {
        "index.html": hashlib.sha256(f"<main>{rid}</main>".encode()).hexdigest()
    }
    assert info["usage"] == {"local": 1, "online": 0, "failed": 0, "limit": 1}
    assert info["participants"] == [
        {"model": "test:4b", "provider": "ollama", "accepted": 1, "attempts": 1}
    ]
    assert all(
        s not in response.text
        for s in ["Track club events", "<main>", "Saved draft", rid]
    )
    assert engine.db.conversation(rid) == before
    check.assert_not_awaited()
    assert (await client.get(f"/api/runs/{uuid4()}/report")).status_code == 409


async def test_failed_verification_is_identical_in_download_and_chat(service):
    client, engine, check = service
    review = {
        "browser": RESULT,
        "overall": 100,
        "checks": ["File paths and size", "HTML structure"],
    }
    rid = save(engine.db, "build", review=review)
    history = (await client.get(f"/api/chats/{rid}")).json()
    download = await client.get(f"/api/runs/{rid}/report")
    assert download.status_code == 200
    assert "attachment" in download.headers["content-disposition"]
    report = download.json()
    assert history[0]["state"] == "done"
    assert report["verification"] == history[0]["verification"]
    assert report["verification"]["status"] == "FAILED"
    assert report["verification"]["checks"] == {"source": "PASSED", "browser": "FAILED"}
    assert report["runtime"]["issues"] == RESULT["issues"]
    check.assert_not_awaited()


async def test_unfinished_job_has_no_exportable_report(service):
    client, engine, check = service
    plan = RequestPlan(
        id=uuid4(),
        mode="build",
        prompt="Club site",
        members=[Member(provider="ollama", model="test:4b")],
        limit=1,
    )
    rid = str(plan.id)
    db = engine.db
    db.submit(plan)
    db.start(rid)
    db.finish(rid, "failed", error="Stopped before producing files.")
    assert (await client.get(f"/api/chats/{rid}")).json()[0]["state"] == "failed"
    assert (await client.get(f"/api/runs/{rid}/report")).status_code == 409
    check.assert_not_awaited()


@pytest.mark.parametrize("unavailable", [False, True])
async def test_rendering_cannot_override_invalid_or_unchecked_source(
    service, monkeypatch, unavailable
):
    client, engine, browser = service
    rid = save(engine.db, "build")  # A fragment without the required HTML document.
    browser.return_value = {
        "status": "passed",
        "issues": [],
        "widths": [1280, 390, 320],
        "checks": [
            "Rendered without overflow at 1280px",
            "Rendered without overflow at 390px",
            "Rendered without overflow at 320px",
            "No uncaught JavaScript errors observed",
        ],
    }
    if unavailable:

        def missing_checker(*args):
            raise FileNotFoundError

        monkeypatch.setattr("mate.server.artifact.check", missing_checker)
    report = (await client.post(f"/api/runs/{rid}/browser-test")).json()
    expected = "UNVERIFIED" if unavailable else "FAILED"
    assert report["status"] == expected
    assert report["verification"]["checks"] == {"browser": "PASSED", "source": expected}


@pytest.mark.parametrize("mode", ["app", "build"])
async def test_recheck_uses_selected_version_with_no_edits_or_new_calls(service, mode):
    client, engine, check = service
    db = engine.db
    original = save(db, mode)
    updated = save(db, mode, prior=original)
    rid = str(original)
    before = db.conversation(rid)
    original_files = db.artifact(rid)[1]
    other_files = db.artifact(str(updated))[1]
    assert original_files != other_files
    path = f"/api/runs/{rid}/browser-test"
    for header in ({"Origin": "null"}, {"X-Mate": "0"}):
        assert (await client.post(path, headers=header)).status_code == 403
    assert (await client.get(path)).status_code == 405
    response = await client.post(path)
    assert response.status_code == 200 and response.json()["browser"] == RESULT
    assert response.json()["status"] == "FAILED"
    assert response.headers["cache-control"] == "no-store"
    assert (await client.post(path)).status_code == 409
    check.assert_awaited_once_with(original_files, mode)
    assert db.conversation(rid) == before
    assert db.artifact(rid)[1] == original_files
    assert db.artifact(str(updated))[1] == other_files
    assert not engine.tasks


async def test_missing_or_ineligible_versions_cannot_start_a_browser(service):
    client, engine, check = service
    archived = save(engine.db, "code")
    for rid in (archived, uuid4()):
        response = await client.post(f"/api/runs/{rid}/browser-test")
        assert response.status_code == 409
    check.assert_not_called()


async def test_no_overlap_with_active_request_or_second_retest(service):
    client, engine, check = service
    path = f"/api/runs/{save(engine.db)}/browser-test"
    engine.tasks["other"] = asyncio.current_task()
    try:
        assert (await client.post(path)).status_code == 409
        check.assert_not_called()
    finally:
        del engine.tasks["other"]

    entered = asyncio.Event()
    release = asyncio.Event()

    async def wait_for_browser(*_):
        entered.set()
        await release.wait()
        return RESULT

    check.side_effect = wait_for_browser
    first = asyncio.create_task(client.post(path))
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        conflict = await client.post(path)
        assert (
            conflict.status_code == 409 and "browser test" in conflict.json()["error"]
        )
        assert (await client.post("/api/quit")).status_code == 409
    finally:
        release.set()
        response = await first
    assert response.json()["browser"] == RESULT
    assert response.json()["verification"]["status"] == "FAILED"
    check.assert_awaited_once()


def save_custom(db, *, legacy=False, with_probe=True, schema=None):
    plan = RequestPlan(
        id=uuid4(),
        mode="custom",
        prompt="Historical project",
        limit=6,
        isolated_test=True,
        members=[Member(provider="codex", model="planner")]
        + [Member(provider="ollama", model=f"builder-{i}") for i in range(4)],
    )
    rid = str(plan.id)
    db.submit(plan)
    db.start(rid)
    files = {
        "index.html": '<html><meta name="viewport" content="width=device-width"><style>body{margin:0}</style><body><input id="name"><script src="app.js"></script></body></html>',
        "server.py": "handler.send_header('Access-Control-Allow-Origin','*')",
        "app.js": "fetch('/api/list');",
        "schema.sql": schema or "CREATE TABLE IF NOT EXISTS t(id INTEGER);",
    }
    plan_data = {
        "collection": "/api/list",
        "create": "/api/new",
        "form": "entry",
        "fields": ["name"],
        "rows": "items",
    }
    if not legacy:
        files["server.py"] = """
import sqlite3
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
db = sqlite3.connect('books.db')
db.executescript(Path(__file__).with_name('schema.sql').read_text())
raise AssertionError("Do not execute generated Python in MATE")
class Handler(BaseHTTPRequestHandler):
    def do_GET(self): pass
HTTPServer(('127.0.0.1', 8765), Handler).serve_forever()
"""
        files["index.html"] = files["index.html"].replace(
            "<input", '<label for="name">Name</label><input id="name"'
        )
    review = {
        "probe": plan_data if with_probe else None,
        "browser": {"status": "passed", "checks": ["Rendered"], "isolated": True},
        "checks": [
            "SQLite schema applied twice to the same in-memory database (1 table)"
        ],
        "file_digests": {
            name: hashlib.sha256(body.encode()).hexdigest()
            for name, body in files.items()
        },
    }
    db.finish(rid, "done", "Saved", files, review=review)
    return rid


@pytest.fixture
def no_sql(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Generated SQL must never run in the desktop retest")

    monkeypatch.setattr(source_checks, "recheck", forbidden)
    monkeypatch.setattr(source_checks, "check_schema", forbidden)


async def test_bad_schema_on_second_start_blocks_server_and_fails_retest(
    service, monkeypatch, no_sql
):
    client, engine, browser = service
    rid = save_custom(engine.db, schema="CREATE TABLE t(id INTEGER);")
    original = engine.db.conversation(rid)
    backend = AsyncMock(side_effect=AssertionError("Server must be skipped"))
    monkeypatch.setattr("mate.server.workflow.backend_check", backend)
    browser.return_value = {
        "status": "partial",
        "issues": [],
        "checks": [],
        "widths": [],
    }
    result = (await client.post(f"/api/runs/{rid}/browser-test")).json()
    assert result["status"] == result["verification"]["checks"]["sql"] == "FAILED"
    assert "second startup" in result["sql"]["reason"]
    assert result["verification"]["checks"]["backend"] == "UNVERIFIED"
    assert browser.await_args.kwargs["isolated_test"] is False
    backend.assert_not_called()
    assert engine.db.conversation(rid) == original


async def test_old_custom_browser_success_shows_new_source_warnings(
    service, monkeypatch, no_sql
):
    client, engine, browser = service
    db = engine.db
    rid = save_custom(db, legacy=True)
    before = db.conversation(rid)
    browser.return_value = {
        "status": "passed",
        "checks": ["Rendered"],
        "issues": [],
        "widths": [390],
        "isolated": True,
    }

    async def rejected(files, probe, *, strict_types, extended, same_origin):
        from mate.domain import BadOutput

        assert strict_types and extended and same_origin
        raise BadOutput("Invalid record types")

    monkeypatch.setattr("mate.server.workflow.backend_check", rejected)
    response = await client.post(f"/api/runs/{rid}/browser-test")
    report = response.json()
    assert "Invalid record types" in report["source_issues"]
    # Rendering succeeded, but the separate backend test rejected the records.
    assert report["status"] == report["verification"]["status"] == "FAILED"
    assert report["browser"]["status"] == "passed"
    assert report["checks"] == ["Rendered"]
    assert report["verification"]["checks"]["backend"] == "FAILED"
    assert report["verification"]["checks"]["sql"] == "PASSED"
    assert report["sql"]["tables"] == 1
    assert any("wildcard" in issue for issue in report["source_issues"])
    assert any("label" in issue for issue in report["source_issues"])
    assert db.conversation(rid) == before


@pytest.mark.parametrize(
    "case", ["success", "no_docker", "no_probe", "unavailable", "rejected"]
)
async def test_custom_retest_isolates_sql_and_preserves_original(
    service, monkeypatch, no_sql, case
):
    client, engine, browser = service
    db = engine.db
    rid = save_custom(db, with_probe=case != "no_probe")
    before = db.conversation(rid)
    original = (await client.get(f"/api/runs/{rid}/report")).json()
    history = (await client.get(f"/api/chats/{rid}")).json()
    assert original["verification"] == history[0]["verification"]
    assert original["verification"]["status"] == "UNVERIFIED"
    assert "sql" in original["verification"]["missing"]
    assert original["matches_review"] is True
    browser.return_value = {
        "status": "passed",
        "checks": [
            "Started the generated server in an offline container",
            "Started the generated backend with an empty collection",
            "Saved two distinct records and confirmed both through the generated API",
            "Restarted the server and verified all remaining fields and expected statuses in the page and API",
            "Rendered without overflow at 1280px",
            "Rendered without overflow at 390px",
            "Rendered without overflow at 320px",
            "No uncaught JavaScript errors observed",
        ],
        "issues": [],
        "widths": [1280, 390, 320],
        "isolated": True,
    }
    backend = AsyncMock(
        return_value=[
            "Rejected non-text inputs without writing",
            "Rejected malformed JSON and non-object bodies without writing",
            "Rejected writes from a foreign Host and a foreign Origin",
            "Accepted a write with the matching local Origin",
            "Preserved Unicode, quotes and brackets alongside earlier records through a second restart",
        ]
    )
    if case == "no_docker":
        monkeypatch.setattr(
            isolated.Runner, "preflight", AsyncMock(side_effect=isolated.Unavailable())
        )
        browser.return_value.update(
            status="partial", isolated=False, issues=["Docker Desktop unavailable."]
        )
    if case == "unavailable":
        backend.side_effect = isolated.Unavailable()
    if case == "rejected":
        from mate.domain import BadOutput

        backend.side_effect = BadOutput("Invalid record types")
    monkeypatch.setattr("mate.server.workflow.backend_check", backend)
    response = await client.post(f"/api/runs/{rid}/browser-test")
    response.raise_for_status()
    report = response.json()
    verdict = report["verification"]
    assert (
        report["status"]
        == verdict["status"]
        == {"rejected": "FAILED", "success": "PASSED"}.get(case, "UNVERIFIED")
    )
    assert verdict["checks"]["sql"] == (
        "UNVERIFIED" if case == "no_docker" else "PASSED"
    )
    assert verdict["checks"]["source"] == "PASSED"
    if case == "success":
        assert verdict["missing"] == []
        assert verdict["checks"]["backend"] == "PASSED"
        assert report["checks"][0] == "Rejected non-text inputs without writing"
    elif case == "rejected":
        assert verdict["checks"]["backend"] == "FAILED"
        assert "Invalid record types" in verdict["reasons"]
    else:
        assert "backend" in verdict["missing"]
    if case in ("no_docker", "no_probe"):
        backend.assert_not_awaited()
    else:
        backend.assert_awaited_once()
    assert browser.await_args.kwargs["isolated_test"] is (case != "no_docker")
    assert (await client.get(f"/api/runs/{rid}/report")).json() == original
    assert db.conversation(rid) == before


async def test_actual_browser_without_docker_cannot_certify_sql(
    service, monkeypatch, no_sql
):
    client, engine, browser = service
    rid = save_custom(engine.db)
    browser.side_effect = real_browser
    preflight = AsyncMock(side_effect=isolated.Unavailable())
    monkeypatch.setattr(isolated.Runner, "preflight", preflight)
    backend = AsyncMock(side_effect=AssertionError("No backend without Docker"))
    monkeypatch.setattr("mate.server.workflow.backend_check", backend)
    report = (await client.post(f"/api/runs/{rid}/browser-test")).json()
    if report["browser"]["status"] == "unavailable":
        pytest.skip("No supported local Chromium browser")
    preflight.assert_awaited()
    backend.assert_not_awaited()
    assert report["browser"]["widths"] == [1280, 390, 320]
    assert report["browser"]["status"] == "partial"
    assert report["status"] == "UNVERIFIED"
    assert report["verification"]["missing"] == ["browser", "backend", "sql"]
    assert any(
        "SQL was not tested" in reason for reason in report["verification"]["reasons"]
    )


async def test_real_website_evidence_matches_history_and_report(service):
    client, engine, browser = service
    db = engine.db
    request = RequestPlan(
        id=uuid4(),
        mode="build",
        prompt="Club site",
        members=[Member(provider="ollama", model="test:4b")],
        limit=1,
    )
    rid = str(request.id)
    db.submit(request)
    db.start(rid)
    files = {"index.html": "<html><body><h1>Club</h1></body></html>"}
    observation = await real_browser(files, "build")
    if observation["status"] == "unavailable":
        pytest.skip("No supported local Chromium browser")
    db.finish(
        rid,
        "done",
        "Saved",
        files,
        review={
            "browser": observation,
            "checks": ["File paths and size", "HTML structure"],
        },
    )
    history = (await client.get(f"/api/chats/{rid}")).json()
    report = (await client.get(f"/api/runs/{rid}/report")).json()
    assert report["verification"] == history[0]["verification"]
    assert report["verification"]["status"] == "PASSED"
    browser.assert_not_awaited()
    browser.return_value = observation
    retest = (await client.post(f"/api/runs/{rid}/browser-test")).json()
    assert retest["status"] == "PASSED"
    assert retest["verification"]["checks"] == {"source": "PASSED", "browser": "PASSED"}


async def test_checkpoint_alone_is_unverified_and_unchanged(service):
    client, engine, browser = service
    db = engine.db
    request = RequestPlan(
        id=uuid4(),
        mode="build",
        prompt="Club site",
        members=[Member(provider="ollama", model="test:4b")],
        limit=1,
    )
    rid = str(request.id)
    db.submit(request)
    db.start(rid)
    step = db.reserve(rid, "Draft", 0, name="draft")
    db.result(step, "done", "Saved", reply="draft only")
    db.pause(rid, "Interrupted")
    before = db.conversation(rid)
    history = (await client.get(f"/api/chats/{rid}")).json()
    assert history[0]["saved_steps"] == 1
    assert history[0]["state"] == "paused"
    assert history[0]["verification"]["status"] == "UNVERIFIED"
    assert db.conversation(rid) == before
    browser.assert_not_awaited()
