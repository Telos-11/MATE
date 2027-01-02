"""Offline browser evidence, older saved reviews and preview-only retests."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

from qa import test_team_history as ui
from qa.test_brief import turn

browser, mate = ui.browser, ui.mate

CHECK = 'Opened <i>Projects</i> & "People"'
ISSUE = "<strong>Could not edit</strong> at 320px."
VERIFIED = {
    "status": "PASSED",
    "checks": {"source": "PASSED", "browser": "PASSED"},
    "reasons": [],
}


def evidence(status):
    return {
        "status": status,
        "checks": [] if status == "unavailable" else [CHECK],
        "issues": [] if status == "passed" else [ISSUE],
        "widths": [320],
    }


def open_chat(mate, *, codex=True, status="passed", mode="app", verification=None):
    chat = str(uuid4())
    row = turn(chat, 1, mode)
    if verification:
        row["verification"] = verification
    if mode == "custom":
        row["request"]["isolated_test"] = True
    row["request"]["members"] = [{"provider": "ollama", "model": "test:4b"}]
    if codex:
        row["request"]["members"].insert(0, {"provider": "codex", "model": "director"})
        row["review"] = {
            "answer": "",
            "overall": 83,
            "digest": "a" * 64,
            "checks": ["HTML structure"],
            "scores": [
                {"criterion": "Useful", "score": 83, "evidence": "Useful form."}
            ],
            "tasks": [
                {
                    "slot": 1,
                    "owns": ["records"],
                    "reason": "Data",
                    "prompt": "Select fields.",
                }
            ],
            "suggestions": [],
            "components": mode == "app" and status is not None,
        }
    else:
        row["review"] = {"answer": "Created the club project."}
    if status is not None:
        row["review"]["browser"] = evidence(status)
    mate.history[chat] = {**row, "title": "Club project"}
    page = mate.open()
    page.route(f"**/api/chats/{chat}", lambda route: route.fulfill(json=[row]))
    page.click(f'#recent [data-chat="{chat}"]')
    expect(page.locator(".answer")).to_be_visible()
    return page, row["id"]


@pytest.mark.parametrize(
    "codex,status,headline",
    [
        (True, "passed", "Browser checks passed"),
        (True, "failed", "Browser checks found issues"),
        (False, "partial", "Some browser checks ran"),
        (False, "unavailable", "Browser checks unavailable"),
    ],
)
def test_browser_evidence_is_readable_without_requiring_scores(
    mate, codex, status, headline
):
    page, _ = open_chat(
        mate,
        codex=codex,
        status=status,
        verification=VERIFIED if status == "passed" else None,
    )
    page.set_viewport_size({"width": 320, "height": 720})
    if codex:
        expect(page.locator(".review-heading")).to_contain_text("83/100")
        expect(page.locator(".review")).to_contain_text("Python/SQLite")
    else:
        expect(page.locator(".review-heading")).to_have_count(0)
        expect(page.locator(".answer")).to_contain_text("Created the club project.")
    report = page.locator(f".browser-report.{status}")
    expect(report.locator("summary")).to_contain_text(headline)
    report.locator("summary").click()
    expect(report.locator("small")).to_contain_text("temporary data")
    if status != "unavailable":
        expect(report.get_by_text(CHECK, exact=True)).to_be_visible()
    if status != "passed":
        expect(report.locator(".issues li")).to_have_text(ISSUE)
    expect(report.locator("li i, li strong")).to_have_count(0)
    assert report.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    assert not mate.runs and not mate.checks


def test_earlier_codex_scorecard_does_not_claim_a_browser_pass(mate):
    page, _ = open_chat(mate, status=None, mode="build")
    expect(page.locator(".review-heading")).to_contain_text("83/100")
    expect(page.locator(".review")).to_contain_text("No browser test was recorded.")
    expect(page.locator(".browser-report")).to_have_count(0)
    expect(page.locator(".verification")).to_contain_text("Original build · UNVERIFIED")
    assert not mate.runs and not mate.checks


def preview(page, rid, mode):
    prefix = f"**/api/runs/{rid}"
    data = {"mode": mode, "files": {"index.html": "<main>Club project</main>"}}
    if mode == "custom":
        data["files"]["schema.sql"] = "CREATE TABLE IF NOT EXISTS club(id INTEGER)"
    page.route(f"{prefix}/files", lambda route: route.fulfill(json=data))
    page.route(
        f"{prefix}/preview",
        lambda route: route.fulfill(
            content_type="text/html", body=data["files"]["index.html"]
        ),
    )
    page.click(f'[data-view="{rid}"]')
    expect(page.locator("#file")).to_be_visible()
    return f"{prefix}/browser-test"


@pytest.mark.parametrize("decision", ["approve", "decline", "spent", "unavailable"])
def test_repair_preview_and_explicit_keyboard_decision(mate, decision):
    chat = str(uuid4())
    row = turn(chat, 1, "code")
    row["request"]["members"] = [
        {"provider": "codex", "model": "director", "effort": "low"},
        {"provider": "ollama", "model": "test"},
    ]
    prompt = "Check a.py\n<script>window.untrusted=true</script>"
    row.update(
        state="paused",
        error="Review the proposal.",
        files=[],
        answer="",
        batch_repair={
            "digest": "b" * 64,
            "spent": decision == "spent",
            "model": "director",
            "effort": "low",
            "paths": ["a.py"],
            "prompt": prompt,
        },
    )
    mate.history[chat] = {**row, "title": "Broken project"}
    page = mate.open()
    page.route(f"**/api/chats/{chat}", lambda route: route.fulfill(json=[row]))
    endpoint = f"**/api/runs/{row['id']}/repair"
    requests = []

    def respond(route):
        requests.append(route.request.post_data_json)
        if decision == "unavailable" and len(requests) == 1:
            route.fulfill(
                status=409,
                json={
                    "error": "Codex cannot verify <b>director</b>. No request reserved."
                },
            )
            return
        route.fulfill(json={"ok": True})

    page.route(endpoint, respond)
    page.click(f'#recent [data-chat="{chat}"]')
    card = page.get_by_role("region", name="Repair approval")
    expect(card).to_be_visible()
    if decision == "spent":
        expect(card).to_contain_text("already reserved")
        expect(card.locator("[data-repair], pre")).to_have_count(0)
    else:
        expect(card).to_contain_text("1 of 2 remaining requests")
        expect(card).to_contain_text("low effort")
        expect(card).to_contain_text("Files shared · a.py")
        card.locator("summary").press("Enter")
        expect(card.locator("pre")).to_have_text(prompt)
        expect(card.locator("script")).to_have_count(0)
    assert not requests and not mate.runs
    if decision == "unavailable":
        with page.expect_response(endpoint):
            card.locator("[data-repair]").press("Enter")
        expect(card.get_by_role("alert")).to_have_text(
            "Codex cannot verify <b>director</b>. No request reserved."
        )
        expect(card.locator('[role="alert"] b')).to_have_count(0)
        expect(card.locator("[data-repair]")).to_be_enabled()
        expect(card.locator("[data-keep]")).to_be_enabled()
        assert requests == [{"digest": "b" * 64, "approve": True}]
        requests.clear()
    with page.expect_response(endpoint):
        card.locator("[data-repair]" if decision == "approve" else "[data-keep]").press(
            "Enter"
        )
    assert requests == [{"digest": "b" * 64, "approve": decision == "approve"}]


@pytest.mark.parametrize("mode", ["app", "build"])
def test_rechecking_preview_does_not_replace_the_original_score_or_use_ai(mate, mode):
    page, rid = open_chat(mate, mode=mode, verification=VERIFIED)
    original = page.locator(".answer").inner_text()
    calls = []
    page.route(preview(page, rid, mode), lambda route: calls.append(route))
    button = page.locator("#recheck")
    status = page.locator("#recheck-result")
    expect(status).to_be_hidden()
    with page.expect_request(f"**/api/runs/{rid}/browser-test") as request:
        button.click()
    assert request.value.method == "POST" and request.value.post_data_json == {}
    expect(button).to_be_disabled()
    expect(status).to_contain_text("no AI calls")
    (pending,) = calls
    pending.fulfill(json=evidence("failed"))
    expect(button).to_be_enabled()
    expect(status.locator(".browser-report.failed .issues li")).to_have_text(ISSUE)
    expect(status.locator("li strong")).to_have_count(0)
    expect(status).to_contain_text("original review are unchanged")
    page.keyboard.press("Escape")
    expect(page.locator("dialog")).to_be_hidden()
    assert page.locator(".answer").inner_text() == original
    expect(page.locator(".answer .browser-report.passed")).to_be_visible()
    assert not mate.runs and not mate.checks and len(calls) == 1


def test_busy_retest_is_retryable_without_contacting_models(mate):
    page, rid = open_chat(mate, codex=False, status="partial")
    path = preview(page, rid, "app")
    error = "Wait for <b>another request</b>."
    page.route(
        path,
        lambda route: route.fulfill(
            json={
                "status": "PASSED",
                "browser": evidence("passed"),
                "verification": VERIFIED,
            }
        ),
    )
    page.route(
        path, lambda route: route.fulfill(status=409, json={"error": error}), times=1
    )
    page.click("#recheck")
    expect(page.locator("#recheck-result")).to_have_text(error)
    expect(page.locator("#recheck-result b")).to_have_count(0)
    expect(page.locator("#recheck")).to_be_enabled()
    page.click("#recheck")
    expect(page.locator("#recheck-result .passed")).to_be_visible()
    expect(page.locator(".answer .browser-report.partial")).to_have_count(1)
    assert not mate.runs and not mate.checks


def test_code_project_viewer_never_offers_an_unsupported_retest(mate):
    page, rid = open_chat(mate, mode="code", status=None)
    preview(page, rid, "code")
    expect(page.locator("#recheck, #view iframe")).to_have_count(0)
    expect(page.locator("#view pre")).to_contain_text("<main>Club project</main>")
    assert not mate.runs and not mate.checks


@pytest.mark.parametrize("rejected", [False, True])
def test_sql_retest_never_shows_a_green_browser_headline(mate, rejected):
    reason = "SQL was not tested."
    saved = {
        "status": "UNVERIFIED",
        "checks": {"browser": "PASSED", "sql": "UNVERIFIED"},
        "reasons": [reason],
    }
    page, rid = open_chat(mate, mode="custom", verification=saved)
    page.set_viewport_size({"width": 320, "height": 720})
    original = page.locator(".answer .verification")
    expect(original).to_contain_text("Original build · UNVERIFIED")
    expect(original).to_contain_text(reason)
    expect(original).to_contain_text("Start Docker Desktop in Linux container mode")
    expect(page.locator(".answer .browser-report.passed")).to_have_count(0)
    error = "Invalid <strong>record</strong> types."
    state = "FAILED" if rejected else "UNVERIFIED"
    verdict = {
        "status": state,
        "checks": {**saved["checks"], "backend": "FAILED" if rejected else "PASSED"},
        "reasons": [error, reason] if rejected else [reason],
    }
    reply = {
        "status": state,
        "verification": verdict,
        "browser": evidence("passed"),
        "source_issues": [error] if rejected else [],
        "backend_checks": [] if rejected else ["Validated records"],
    }
    page.route(preview(page, rid, "custom"), lambda route: route.fulfill(json=reply))
    page.locator("#recheck").press("Enter")
    panel = page.locator("#recheck-result")
    expect(panel.locator(".verification")).to_contain_text("Retest · " + state)
    expect(panel).to_contain_text("SQL · UNVERIFIED")
    expect(panel.get_by_text(reason, exact=True)).to_be_visible()
    expect(panel).to_contain_text("select Test in Docker")
    expect(panel.get_by_text(CHECK, exact=True)).to_be_visible()
    expect(panel.locator(".passed, li strong")).to_have_count(0)
    if rejected:
        expect(panel.get_by_text(error, exact=True)).to_be_visible()
    else:
        panel.get_by_text("Backend checks", exact=True).click()
        expect(panel.get_by_text("Validated records", exact=True)).to_be_visible()
    assert panel.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.keyboard.press("Escape")
    expect(original).to_contain_text("Original build · UNVERIFIED")
    assert not mate.runs and not mate.checks


@pytest.mark.parametrize("mode", ["build", "app"])
def test_only_websites_explain_visual_review_on_build_and_retest(mate, mode):
    page, rid = open_chat(mate, codex=False, mode=mode, verification=VERIFIED)
    page.set_viewport_size({"width": 320, "height": 720})
    saved = page.locator(".answer .verification")
    expect(saved).to_contain_text("Original build · PASSED")
    expect(page.locator(".browser-report summary")).to_have_text(
        "Browser checks passed · 1 step"
    )
    note = "Compare the layout and visual style with your brief."

    def check_scope(panel):
        if mode == "build":
            expect(panel.get_by_text(note, exact=False)).to_be_visible()
            assert panel.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        else:
            expect(panel).not_to_contain_text(note)

    check_scope(saved)
    failure = {
        "status": "FAILED",
        "checks": {"source": "PASSED", "browser": "FAILED"},
        "reasons": ["The browser detected a problem."],
    }
    reply = {"verification": failure, "browser": evidence("failed")}
    page.route(preview(page, rid, mode), lambda route: route.fulfill(json=reply))
    page.locator("#recheck").press("Enter")
    retest = page.locator("#recheck-result .verification")
    expect(retest).to_contain_text("Retest · FAILED")
    expect(retest).to_contain_text(failure["reasons"][0])
    check_scope(retest)
    page.keyboard.press("Escape")
    expect(saved).to_contain_text("Original build · PASSED")
    assert not mate.runs and not mate.checks


def test_completed_website_verdict_stays_separate_from_the_score(mate):
    page, _ = open_chat(mate, mode="build", verification=VERIFIED)
    expect(page.locator(".answer .verification")).to_contain_text(
        "Original build · PASSED"
    )
    expect(page.locator(".review-heading")).to_contain_text("83/100")
    expect(page.locator(".browser-report.passed")).to_be_visible()


def test_legacy_browser_flag_without_verdict_is_only_an_observation(mate):
    page, _ = open_chat(mate, mode="build")
    expect(page.locator(".answer .verification")).to_contain_text(
        "Original build · UNVERIFIED"
    )
    expect(page.locator(".answer .browser-report.passed")).to_have_count(0)
    page.locator(".answer .browser-report summary").click()
    expect(page.get_by_text(CHECK, exact=True)).to_be_visible()
