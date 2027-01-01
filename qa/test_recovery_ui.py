"""Check continuation and allowance controls from the chat without model traffic."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

from qa import test_team_history as ui
from qa.test_brief import turn
from qa.test_custom_app import PREFERRED, start

browser, mate = ui.browser, ui.mate


@pytest.mark.parametrize("extra", [0, 1])
def test_continue_uses_same_request_not_the_composer(mate, extra):
    chat = str(uuid4())
    row = turn(chat, 1, "ask")
    row.update(
        state="paused",
        title="Saved project",
        answer="",
        error="Usage limit",
        saved_steps=3,
        can_resume=True,
        resume_at=None if extra else 1912345678,
        extra=extra,
    )
    mate.history[chat] = row
    page = mate.open()
    actions = []

    def resume(route):
        actions.append(route.request.post_data_json)
        row.update(state="done", answer="Finished", error="")
        route.fulfill(json={"ok": True})

    page.route(f"**/api/chats/{chat}", lambda r: r.fulfill(json=[row]))
    page.route(f"**/api/runs/{row['id']}/resume", resume)
    page.click(f'#recent [data-chat="{chat}"]')
    expect(page.locator("[data-retry]")).to_have_count(0)
    expect(page.locator(".review")).to_contain_text("3 completed steps saved")
    expect(page.locator("#send")).to_be_disabled()
    if extra:
        expect(page.locator("[data-resume]")).to_contain_text("Approve 1 more call")
    else:
        expect(page.locator(".review")).to_contain_text("automatically")
    page.click("[data-resume]")
    expect(page.locator(".answer")).to_contain_text("Finished")
    assert actions == [{"extra": extra}] and not mate.runs


def test_old_saved_file_disclosure_before_resume(mate):
    chat = str(uuid4())
    row = turn(chat, 1, "code")
    row.update(
        state="paused",
        title="Saved request",
        answer="",
        error="Output limit",
        saved_steps=6,
        can_resume=True,
        resume_at=None,
        extra=5,
        file_count=4,
        repair_files=["backend/orchestrator.py"],
    )
    mate.history[chat] = row
    page = mate.open()
    requests = []

    def resume(route):
        requests.append(route.request.post_data_json)
        route.fulfill(json={"ok": True})

    page.route(f"**/api/chats/{chat}", lambda route: route.fulfill(json=[row]))
    page.route(f"**/api/runs/{row['id']}/resume", resume)
    page.click(f'#recent [data-chat="{chat}"]')
    expect(page.locator(".review")).to_contain_text("backend/orchestrator.py")
    expect(page.locator("[data-resume]")).to_contain_text("Approve 5 more calls")
    assert not requests
    with page.expect_request("**/resume"):
        page.click("[data-resume]")
    expect(page.locator("[data-resume]")).to_be_enabled()
    assert requests == [{"extra": 5, "repair_files": ["backend/orchestrator.py"]}]


@pytest.mark.parametrize("width", [320, 1280])
def test_reserve_and_docker_consent(mate, width):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    local.update(models=PREFERRED, verified_models=PREFERRED)
    page = start(mate, width=width)
    page.click("#brief-review")
    page.click("#codex-local")
    page.click("#advisors")
    expect(page.locator("#backups")).to_be_checked()
    expect(page.locator("#isolated")).to_be_checked()
    page.click("#reserve")
    expect(page.locator("#consent")).to_contain_text("8 AI calls planned · 10 max")
    assert page.locator("dialog section").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    if width == 320:
        page.uncheck("#isolated")
        page.uncheck("#backups")
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    request = mate.runs[0]
    assert request["limit"] == 10
    assert request["isolated_test"] == (width != 320)
    assert request.get("backups", False) == (width != 320)
    assert set(mate.team) == {"members", "limit"}
