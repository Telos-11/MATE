"""Exercise MATE's actual offline Chromium checks with synthetic applications."""

import asyncio
import json
from tempfile import TemporaryDirectory as temporary

import pytest

from mate import browsercheck, studio

pytestmark = pytest.mark.asyncio


async def test_unresponsive_renderer_closed_before_testing_app(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    pytest.importorskip("playwright.async_api")
    monkeypatch.setattr(
        browsercheck, "_RENDERERS", [(None, []), ("msedge", ["--disable-gpu"])]
    )
    browsers = []

    async def launch(**kwargs):
        page = SimpleNamespace(
            evaluate=AsyncMock(return_value=bool(browsers)), close=AsyncMock()
        )
        browser = SimpleNamespace(
            new_page=AsyncMock(return_value=page), close=AsyncMock(), page=page
        )
        browsers.append(browser)
        return browser

    got = await browsercheck._launch(
        SimpleNamespace(chromium=SimpleNamespace(launch=launch))
    )
    assert got is browsers[1]
    browsers[0].close.assert_awaited_once()
    browsers[1].close.assert_not_awaited()
    for candidate in browsers:
        candidate.page.close.assert_awaited_once()


PAGE = """<!doctype html><html><head>
<meta name="viewport" content="width=device-width,initial-scale=1">
</head><body>
<form data-mate-form>
<label>Title<input name="title" required></label>
<button type="submit">Save</button>
<button type="button" data-mate-cancel hidden>Cancel</button>
</form><div id="list"></div>
<script>
const form = document.querySelector('form'), field = form.elements.title,
  cancel = form.querySelector('[data-mate-cancel]'), list = document.querySelector('#list')
let key = null
async function render() {
  const records = await (await fetch('/api/records')).json()
  list.replaceChildren()
  for (const entry of records) {
    const row = document.createElement('div')
    row.dataset.mateRow = ''
    row.textContent = entry.title
    const edit = document.createElement('button')
    edit.textContent = 'Edit'
    edit.dataset.mateEdit = ''
    edit.onclick = () => {
      key = entry.id
      field.value = entry.title
      cancel.hidden = false
    }
    const remove = document.createElement('button')
    remove.dataset.mateDelete = ''
    remove.textContent = 'Remove'
    remove.onclick = async () => {
      await fetch('/api/records/'+entry.id, {method:'DELETE'})
      await render()
    }
    row.append(edit,remove)
    list.append(row)
  }
}
function reset() {
  field.value = ''
  cancel.hidden = true
  key = null
}
cancel.onclick = reset
form.addEventListener('submit',async () => {
  await fetch(key?'/api/records/'+key:'/api/records', {
    method:key?'PATCH':'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({title:field.value})
  })
  reset()
  await render()
})
render()
</script></body></html>"""


async def _real(page, mode="build"):
    result = await browsercheck.check_browser(
        {"index.html": page, "server.py": "raise Exception()"}, mode
    )
    if result["status"] == "unavailable":
        pytest.skip("No supported local Playwright Chromium browser installed")
    return result


@pytest.mark.parametrize("broken", [True, False])
async def test_custom_static_page_without_backend_or_fallback(monkeypatch, broken):
    def forbidden(*args, **kwargs):
        pytest.fail("No network, record server or app shell on this path")

    monkeypatch.setattr(browsercheck, "_records_page", forbidden)
    monkeypatch.setattr(browsercheck, "app_document", forbidden)
    monkeypatch.setattr(browsercheck.httpx, "AsyncClient", forbidden)
    result = await browsercheck.check_browser(
        {
            "server.py": "raise AssertionError()",
            "index.html": '<html><body><h1>Draft</h1><script src="/app.js" defer></script></body></html>',
            "app.js": "const API = {url:API.base};"
            if broken
            else "fetch('/api/sightings').then(r=>{if(r.status!==503) throw Error()})",
        },
        "custom",
    )
    if result["status"] == "unavailable":
        pytest.skip("No supported local Chromium browser")
    assert result["widths"] == [1280, 390, 320], result
    assert result["status"] == ("failed" if broken else "partial")
    assert ("Uncaught JavaScript error." in result["issues"]) is broken
    assert any("server was not started" in issue for issue in result["issues"])


async def test_sqlite_workflow_isolated_from_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(
        browsercheck, "TemporaryDirectory", lambda **kw: temporary(dir=tmp_path, **kw)
    )
    report = await _real(PAGE, "app")
    assert report["status"] == "passed", report
    assert report["widths"] == [1280, 390, 320]
    assert "Updated the same SQLite record" in report["checks"]
    assert "Cancelled an edit without writing" in report["checks"]
    assert "Deleted and reloaded the empty list" in report["checks"]
    assert not list(tmp_path.iterdir())


def _studio_page(options="Draft, Ready"):
    return studio.render(
        {
            "records": {
                "title_label": "Project",
                "title_hint": "Short name",
                "extra": [
                    {"label": "Client", "kind": "text", "options": ""},
                    {"label": "Budget", "kind": "number", "options": ""},
                    {"label": "Due date", "kind": "date", "options": ""},
                    {"label": "Public", "kind": "checkbox", "options": ""},
                    *(
                        [{"label": "Stage", "kind": "choice", "options": options}]
                        if options
                        else []
                    ),
                ],
            },
            "content": {
                "name": "Projects",
                "introduction": "Keep track of projects.",
                "collection": "All projects",
                "empty_heading": "Start a project",
                "empty_hint": "Use the form.",
            },
            "theme": {
                "palette": "pine",
                "typography": "editorial",
                "density": "comfortable",
                "layout": "side",
            },
            "workflow": {
                "order": "alphabetical",
                "display": "cards",
                "search_hint": "Find a project",
                "add": "Add project",
                "edit": "Edit",
                "save": "Save changes",
                "cancel": "Cancel",
                "delete": "Delete",
                "saved_message": "Saved.",
                "deleted_message": "Deleted.",
                "error_message": "Could not save.",
            },
        }
    )["index.html"]


@pytest.mark.parametrize("options", ["Draft, Ready", "", "Just one"])
async def test_studio_collection_workflow(options):
    report = await _real(_studio_page(options), "app")
    assert report["status"] == "passed", report
    checks = " ".join(report["checks"])
    assert "partial title" in checks
    assert ("combined with search" in checks) == ("," in options)
    assert ("only available filter" in checks) == (options == "Just one")
    assert "reloaded the other unchanged" in checks
    assert "Restarted the test server" in checks


async def test_studio_ignoring_filter_cannot_pass():
    broken = _studio_page().replace(
        "</body>",
        """<script>
        document.querySelector('#filter').onchange = null
        </script></body>""",
    )
    report = await _real(broken, "app")
    assert report["status"] == "failed", report
    assert any("Filter choices" in issue for issue in report["issues"])


async def test_studio_restart_really_reopens_sqlite(monkeypatch):
    original = browsercheck._records_page
    starts = 0

    def restarted(html, folder):
        nonlocal starts
        starts += 1
        if starts == 2:
            (folder / "records.sqlite3").rename(folder / "old.sqlite3")
        return original(html, folder)

    monkeypatch.setattr(browsercheck, "_records_page", restarted)
    report = await _real(_studio_page(), "app")
    assert starts == 2
    assert report["status"] == "failed", report
    assert any("restarting" in issue for issue in report["issues"])


async def test_create_instead_of_patch_cannot_pass():
    broken = PAGE.replace(
        "key?'/api/records/'+key:'/api/records'", "'/api/records'"
    ).replace("key?'PATCH':'POST'", "'POST'")
    report = await _real(broken, "app")
    assert report["status"] == "failed"
    assert any("Edit the original" in issue for issue in report["issues"]), report


async def test_custom_record_app_never_gets_full_browser_credit():
    report = await _real("<!doctype html><body><form>Custom</form></body>", "app")
    assert report["status"] == "partial", report
    assert "not tested" in report["issues"][0]


async def test_overflow_and_javascript_error_do_not_leak_content():
    source = """<!doctype html><body><div style="width:340px">Sample</div>
    <script>throw Error("private text")</script></body>"""
    result = await _real(source)
    assert result["status"] == "failed"
    assert "Uncaught JavaScript error." in result["issues"]
    assert "Horizontal scrolling at 320px." in result["issues"]
    assert "private" not in json.dumps(result)


async def test_website_and_browser_isolation():
    source = """<!doctype html><body>Healthy website
    <script>
    if(navigator.onLine || window.RTCPeerConnection || window.WebTransport)
        throw Error('A network feature is available')
    </script></body>"""
    result = await _real(source)
    assert result["status"] == "passed", result


async def test_unapproved_path_denied_and_redacted():
    source = """<!doctype html><body>Sample
    <script>fetch('/private?key=private').catch(()=>{})</script></body>"""
    result = await _real(source)
    assert result["status"] == "failed", result
    assert any("Blocked" in item for item in result["issues"])
    assert "private" not in json.dumps(result)


async def test_missing_runner_is_not_reported_as_success(monkeypatch):
    async def missing(_):
        raise browsercheck._Unavailable

    monkeypatch.setattr(browsercheck, "_launch", missing)
    result = await browsercheck.check_browser({"index.html": PAGE}, "app")
    assert result["status"] == "unavailable" and not result["widths"]


async def test_cancellation_does_not_turn_into_a_failed_report(monkeypatch):
    pytest.importorskip("playwright.async_api")

    async def cancelled(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(browsercheck, "_launch", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await browsercheck.check_browser({"index.html": PAGE}, "app")


async def test_code_mode_never_runs_custom_apps():
    result = await browsercheck.check_browser(
        {"server.py": "raise Exception()", "index.html": PAGE}, "code"
    )
    assert result["status"] == "unavailable" and not result["checks"]


async def test_cleanup_failure_does_not_blame_a_completed_database_check(monkeypatch):
    pytest.importorskip("playwright.async_api")

    class Browser:
        async def close(self):
            raise TimeoutError()

    async def launch(_):
        return Browser()

    async def inspect(check, *_args):
        check.step = "Reload saved data"
        check.checks.append("Reloaded the stored record")

    monkeypatch.setattr(browsercheck, "_launch", launch)
    monkeypatch.setattr(browsercheck._Check, "inspect", inspect)
    result = await browsercheck.check_browser({"index.html": PAGE}, "app")
    assert result["status"] == "failed"
    assert result["checks"] == ["Reloaded the stored record"]
    assert result["issues"] == ["Close the isolated test browser did not complete."]


@pytest.mark.parametrize(
    "reason,attempts",
    [
        ("Close the isolated test browser", 2),
        ("Close the test driver", 2),
        ("Launch isolated browser", 2),
        ("Save a loan", 1),
    ],
)
async def test_only_infrastructure_failure_gets_one_free_recheck(
    monkeypatch, reason, attempts
):
    calls = []

    async def attempt(files, mode, **kw):
        calls.append((files.copy(), mode, kw))
        return {
            "status": "failed" if len(calls) == 1 else "passed",
            "issues": [reason + " did not complete."] if len(calls) == 1 else [],
            "checks": [],
            "widths": [],
        }

    monkeypatch.setattr(browsercheck, "_attempt", attempt)
    result = await browsercheck.check_browser(
        {"index.html": PAGE}, "custom", isolated_test=True
    )
    assert calls == [calls[0]] * attempts
    assert result["status"] == ("passed" if attempts == 2 else "failed")
