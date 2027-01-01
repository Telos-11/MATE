"""No network or provider traffic."""

import pytest
from playwright.sync_api import expect

from mate.skills import catalog
from qa import test_team_history as ui
from qa.test_custom_app import PREFERRED, check_fit, start

browser, mate = ui.browser, ui.mate


@pytest.mark.parametrize("width", [390, 1280])
def test_library_and_scope(mate, width):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    local.update(models=PREFERRED, verified_models=PREFERRED)
    page = start(mate, width=width)
    page.route("**/api/skills", lambda route: route.fulfill(json=catalog()))
    page.click("#brief-review")
    page.click("#codex-local")
    page.click("#advisors")
    page.check("#protected")
    expect(page.locator("#cap")).to_have_value("14")
    page.uncheck("#isolated")
    expect(page.locator("#protected")).not_to_be_checked()
    expect(page.locator("#cap")).to_have_value("8")
    page.check("#isolated")
    page.check("#protected")
    page.click("#skill-options > summary")
    page.select_option("#skill-guide", "frontend-design")
    assert page.input_value("#skill-note")
    page.set_input_files(
        "#skill-upload",
        {
            "name": "SKILL.md",
            "mimeType": "text/markdown",
            "buffer": b"---\nname: studio-forms\ndescription: Forms\n---\n\nUse clear labels. <img onerror='throw 1'>",
        },
    )
    expect(page.locator("#guide-state")).to_have_text("Studio Forms")
    expect(page.locator("#skill-full img")).to_have_count(0)
    page.fill("#skill-note", "Use clear labels.")
    page.select_option("#skill-who", "2")
    check_fit(page)
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    assert run["skill_note"] == {
        "name": "studio-forms",
        "slot": 2,
        "text": "Use clear labels.",
    }
    assert run["protect_credits"] and run["skill_pack"] and run["limit"] == 14
    assert "skill_note" not in mate.team
    assert mate.team["limit"] == 8
    assert not mate.checks


def test_library_search_and_safe_preview(mate):
    page = mate.open()
    page.route("**/api/skills", lambda r: r.fulfill(json=catalog()))
    page.click('[data-do="skills"]')
    expect(page.locator("#guide-list details")).to_have_count(28)
    page.select_option("#skill-field", "Frontend")
    expect(page.locator("#guide-list details")).to_have_count(15)
    page.fill("#skill-find", "anthropics")
    expect(page.locator("#guide-list details")).to_have_count(2)
    page.locator("#guide-list summary").first.click()
    assert page.locator("dialog section").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    expect(page.locator("#guide-list pre").first).to_be_visible()
    assert not mate.runs
