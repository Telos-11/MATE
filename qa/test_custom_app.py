"""Offline acceptance checks for the template-free project brief and team."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

from qa import test_team_history as ui
from qa.test_brief import turn

browser, mate = ui.browser, ui.mate

CUSTOM = "Create a full-stack app with a custom Python backend and SQLite."
PREFERRED = [
    "ministral-3:8b",
    "qwen3.5:9b",
    "qwen2.5-coder:7b",
    "qwen3:4b",
    "qwen3:8b",
    "gemma3:4b",
]


def start(mate, prompt=CUSTOM, width=1280):
    page = mate.open()
    page.set_viewport_size({"width": width, "height": 850})
    page.fill("#prompt", prompt)
    page.click("#send")
    expect(page.locator("#app-custom")).to_be_checked()
    return page


def check_fit(page):
    assert page.locator("dialog section").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    assert page.locator("dialog footer").evaluate("e=>e.scrollWidth<=e.clientWidth+1")


@pytest.mark.parametrize("custom", [True, False])
@pytest.mark.parametrize("width", [1280, 320])
def test_manager_approval_matches_visible_budget_and_verified_team(mate, custom, width):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    ranked = PREFERRED[::-1]
    local.update(
        models=PREFERRED,
        verified_models=PREFERRED,
        recommendations=[{"model": m} for m in ranked],
        code_models=ranked[:4],
    )
    page = mate.open()
    page.set_viewport_size({"width": width, "height": 850})
    page.fill("#prompt", CUSTOM if custom else "Create a PHP website")
    page.click("#send")
    expect(page.locator("#brief-plan")).to_contain_text(
        "four builders" if custom else "one file"
    )
    check_fit(page)
    page.click("#brief-review")
    page.click("#managed")
    expect(page.locator("#managed")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#managed-cost")).to_contain_text("2 online")
    if custom:
        page.click("#routing-reasons summary")
        expect(page.locator("#routing-reasons li")).to_have_count(6)
        expect(page.locator("#routing-reasons li").first).to_contain_text(
            "no past results yet"
        )
    else:
        expect(page.locator("#routing-reasons")).to_be_hidden()
    expect(page.locator("#cap")).to_have_value("14" if custom else "12")
    if custom:
        page.click("#advanced summary")
        page.check("#local-review")
        expect(page.locator("#cap")).to_have_value("13")
        expect(page.locator("#managed-cost")).to_contain_text("1 online request")
        expect(page.locator("#consent")).to_contain_text("stay on this PC")
        if width != 320:
            page.uncheck("#local-review")
    check_fit(page)
    assert not mate.runs
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    assert run["mode"] == ("custom" if custom else "code")
    assert run["protect_credits"] and run["skill_pack"] and run["backups"]
    assert bool(run.get("local_review")) == (custom and width == 320)
    assert run["limit"] == ((13 if width == 320 else 14) if custom else 12)
    assert [m["model"] for m in run["members"][1:]] == ranked[: 6 if custom else 4]


@pytest.mark.parametrize("width", [1280, 390, 320])
def test_custom_approval_consent_advisors_and_distinct_models(mate, width):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    local.update(models=PREFERRED, verified_models=PREFERRED)
    page = start(mate, width=width)
    check_fit(page)
    page.fill('[data-question="1"]', "Track return dates")
    page.click("#brief-review")
    expect(page.locator("#apply")).to_be_disabled()
    expect(page.locator("#team-notice")).to_contain_text("four builders")
    page.click("#codex-local")
    expect(page.locator("#estimate")).to_contain_text("6 AI calls")
    expect(page.locator("#apply")).to_be_enabled()
    expect(page.locator("#native")).to_be_hidden()
    page.click("#advisors")
    check_fit(page)
    expect(page.locator("#add")).to_be_hidden()
    expect(page.locator("#consent")).to_contain_text("8 AI calls")
    expect(page.locator("#consent")).to_contain_text("online")
    expect(page.locator("#members .member-role b")).to_have_text(
        [
            "Coordinator",
            "Backend",
            "Interface",
            "Interactions",
            "Database",
            "Functionality advisor",
            "Design advisor",
        ]
    )
    ui.advanced(page)
    expect(page.locator("#usage-details")).to_contain_text("4 builders + 2 advisors")
    expect(page.locator("#usage-details")).to_contain_text("2 online, 6 local")
    assert not mate.runs and not mate.team and not mate.checks
    expected = ui.roster(page)
    assert expected["members"][0]["provider"] == "codex"
    assert [m["model"] for m in expected["members"][1:]] == PREFERRED
    assert all(m["provider"] == "ollama" for m in expected["members"][1:])
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    assert run["mode"] == "custom" and not run["native"] and run["limit"] == 8
    assert run["members"] == expected["members"]
    assert list(run["brief"].values()) == ["Track return dates"]


def test_auto_selector_and_override_survive_back(mate):
    page = start(mate, "Build an inventory app without using predefined templates.")
    page.check("#app-records")
    page.click("#brief-review")
    expect(page.locator(".summary b").first).to_have_text("Full-stack app")
    page.click("#back")
    page.click("#send")
    expect(page.locator("#app-records")).to_be_checked()
    page.click("#brief-cancel")
    page.fill("#prompt", "Build an inventory app from scratch.")
    page.click("#send")
    expect(page.locator("#app-custom")).to_be_checked()
    page.click("#brief-cancel")
    for prompt, label in [
        ("Build a React full-stack app from scratch", "Code project"),
        ("Build a Django app with a custom backend", "Code project"),
        ("Build a portfolio website from scratch", "Website"),
    ]:
        page.fill("#prompt", prompt)
        expect(page.locator("#mode")).to_have_text("Auto · " + label)
    assert not mate.runs and not mate.team


def test_custom_role_limits_and_manual_advisor_provider(mate):
    page = start(mate)
    page.click("#brief-review")
    page.click("#codex-local")
    page.click("#advisors")
    team = ui.roster(page)["members"]
    assert len({m["model"] for m in team[1:]}) == 6
    page.click("#advisors")
    assert ui.roster(page)["members"] == team[:5]
    page.click("#add")
    advisor = ui.open_member(page, 6)
    advisor.locator('[aria-label="Connection 6"]').select_option("claude")
    expect(page.locator("#consent")).to_contain_text("claude")
    expect(page.locator("#consent")).to_contain_text("7 AI calls")
    expect(page.locator("#apply")).to_be_enabled()
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    assert run["mode"] == "custom" and run["members"][-1]["provider"] == "claude"


def test_custom_advisors_do_not_substitute_hosted_models(mate):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    local.update(verified_models=ui.LOCAL[:5])
    page = start(mate, "Build a full stack app from scratch using only local models")
    page.click("#brief-review")
    page.click("#codex-local")
    expect(page.locator("#advisors")).to_be_hidden()
    expect(page.locator("#local-warning")).to_contain_text("Codex online")
    expect(page.locator("#apply")).to_be_disabled()
    page.check("#allow-hosted")
    expect(page.locator("#apply")).to_be_enabled()
    page.click("#back")
    assert not mate.runs and not mate.team


def test_custom_active_stage_and_durations(mate):
    chat = str(uuid4())
    row = turn(chat, 1, "custom")
    row["request"]["members"] = [{"provider": "codex", "model": "leader"}] + [
        {"provider": "ollama", "model": m} for m in PREFERRED
    ]
    row.update(
        state="running",
        files=[],
        answer="",
        budget=8,
        steps=[
            {"title": "Plan", "state": "done", "member": 0, "started": 5, "ended": 70},
            {"title": "server.py", "state": "running", "member": 1, "started": 71},
        ],
    )
    mate.history[chat] = {**row, "title": "Lending app"}
    page = mate.open()
    page.route(f"**/api/chats/{chat}", lambda route: route.fulfill(json=[row]))
    page.click(f'#recent [data-chat="{chat}"]')
    expect(page.locator(".steps summary")).to_contain_text("Writing the backend")
    expect(page.locator(".steps .done")).to_contain_text("1m 5s")
    expect(page.locator(".steps .running [data-elapsed]")).to_be_visible()


def test_archived_custom_app_is_source_only_and_keeps_revision_mode(mate):
    chat = str(uuid4())
    row = turn(chat, 1, "custom")
    row["request"]["members"] = [{"provider": "codex", "model": "leader"}] + [
        {"provider": "ollama", "model": m} for m in PREFERRED
    ]
    row["request"]["protect_credits"] = True
    row["steps"] = [
        {"member": i, "state": "done" if i != 1 else "failed", "title": "step"}
        for i in [0, 1, 2, 2, 3, 4, 5, 6, 0]
    ]
    row["review"] = {
        "overall": 81,
        "digest": "a" * 64,
        "checks": ["Python syntax"],
        "scores": [{"criterion": "Flow", "score": 81, "evidence": "Source review."}],
        "tasks": [
            {
                "slot": 1,
                "owns": ["server.py"],
                "reason": "Backend",
                "prompt": "Build an API.",
            }
        ],
        "suggestions": [],
        "interfaces": {
            "dom": "A form and the results",
            "static_ids": ["loan-form", "search", "results"],
        },
        "advisor_excerpts": {"5": ["app.js", "index.html"], "6": ["schema.sql"]},
        "advisory_notes": {
            "5": "Check <strong>edge cases</strong>.",
            "6": "Review the layout.",
        },
    }
    mate.history[chat] = {**row, "title": "Lending app"}
    page = mate.open()
    page.route(f"**/api/chats/{chat}", lambda route: route.fulfill(json=[row]))
    page.click(f'#recent [data-chat="{chat}"]')
    expect(page.locator(".bundle")).to_contain_text("Custom full-stack app")
    expect(page.locator(".manager-outcome")).to_contain_text(
        "6 of 7 models contributed"
    )
    expect(page.locator(".manager-outcome")).to_contain_text("2 online")
    expect(page.locator(".manager-outcome")).to_contain_text("7 local")
    expect(page.locator(".manager-outcome")).to_contain_text("1 failed attempt")
    expect(page.locator(".bundle [data-view]")).to_have_text("View files")
    page.get_by_text("Advisor notes", exact=True).click()
    expect(page.locator(".review")).to_contain_text(
        "Check <strong>edge cases</strong>."
    )
    expect(page.locator(".review")).to_contain_text("Review the layout.")
    expect(page.locator(".review")).to_contain_text(
        "Partial or omitted files · app.js, index.html"
    )
    page.get_by_text("Shared build plan", exact=True).click()
    expect(page.locator('details[data-run$="-handoffs"]')).to_contain_text(
        "loan-form, search, results"
    )
    source = '<script>throw Error("should never run")</script>'
    page.route(
        f"**/api/runs/{row['id']}/files",
        lambda route: route.fulfill(
            json={
                "mode": "custom",
                "files": {"index.html": source, "server.py": "print(1)"},
            }
        ),
    )
    page.click(".bundle [data-view]")
    expect(page.locator("#view pre")).to_have_text(source)
    expect(page.locator("#view script,#view iframe,#recheck")).to_have_count(0)
    expect(page.locator("#file option")).to_have_count(2)
    page.select_option("#file", "server.py")
    expect(page.locator("#view pre")).to_contain_text("print(1)")
    page.keyboard.press("Escape")
    page.click(".revise-button")
    page.fill("#prompt", "Change a label")
    page.click("#send")
    expect(page.locator("#app-custom,#app-records")).to_have_count(0)
    page.click("#brief-review")
    page.click("#codex-local")
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    assert run["mode"] == "custom" and run["revise_from"] == row["id"]
