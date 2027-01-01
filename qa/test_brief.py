"""Offline browser checks for brief approval and explicit project revisions."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

from mate.domain import RequestPlan
from qa import test_team_history as ui

browser, mate = ui.browser, ui.mate


def test_add_two_local_advisors_without_spending_calls_before_approval(mate):
    page = mate.open()
    page.fill("#prompt", "Build an inventory tracker")
    page.click("#send")
    page.click("#brief-review")
    page.click("#codex-local")
    original = ui.roster(page)["members"]
    page.click("#advisors")
    team = ui.roster(page)
    assert team["members"][:5] == original
    assert len({m["model"] for m in team["members"][1:]}) == 6
    assert all(m["provider"] == "ollama" for m in team["members"][5:])
    expect(page.locator("#members")).to_contain_text("Advisor 2")
    expect(page.locator("#estimate")).to_contain_text("8 AI calls")
    assert team["limit"] >= 8
    assert not mate.runs and not mate.team
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    assert mate.runs[0]["members"] == team["members"]


def test_auto_previews_the_result_while_typing_without_contacting_a_model(mate):
    page = mate.open()
    page.set_viewport_size({"width": 320, "height": 720})
    for text, label in [
        ("Make a watchlist", "Auto · Full-stack app"),
        ("Make a website for our team", "Auto · Website"),
        ("Create a React app with Stripe and PostgreSQL", "Auto · Code project"),
        ("What is Next.js?", "Auto · Answer"),
        ("", "MATE picks"),
    ]:
        page.fill("#prompt", text)
        expect(page.locator("#mode")).to_have_text(label)
        assert page.locator("#composer .actions").evaluate(
            "e => e.scrollWidth <= e.clientWidth + 1"
        )
        expect(page.locator("#send")).to_be_in_viewport()
    assert not mate.runs and not mate.checks and mate.team is None


@pytest.mark.parametrize(
    "selected, prompt, expected",
    [
        ("ask", "Build a website and SQLite backend", "ask"),
        ("build", "How could a book club work?", "build"),
        ("auto", "Make a website for a local book club", "build"),
    ],
)
def test_output_choice_controls_interview_and_submission(
    mate, selected, prompt, expected
):
    page = mate.open()
    page.set_viewport_size({"width": 320, "height": 720})
    expect(page.locator("#mode")).to_contain_text("MATE picks")
    page.fill("#prompt", prompt)
    if selected == "auto":
        page.click("#mode")
        page.click('[data-mode="ask"]')
    page.click("#mode")
    expect(page.locator("[data-mode]")).to_have_count(5)
    assert page.locator("dialog section").evaluate(
        "e => e.scrollWidth<=e.clientWidth+1"
    )
    page.click(f'[data-mode="{selected}"]')
    expect(page.locator("#prompt")).to_have_value(prompt)
    page.click("#send")
    if expected == "ask":
        expect(page.locator("#brief-review")).to_have_count(0)
    else:
        expect(page.locator(".brief-field")).to_have_count(4)
        page.click("#brief-review")
    expect(page.locator(".summary")).to_contain_text(prompt)
    assert not mate.runs
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    plan = RequestPlan.model_validate(run)
    assert plan.mode == expected and plan.prompt == prompt


@pytest.mark.parametrize(
    "prompt, mode, title, specific",
    [
        ("Make a website for my club", "build", "Website", "pages and interactions"),
        ("Build a database app", "app", "Full-stack app", "Python and SQLite"),
        ("Create a PHP website", "code", "Code project", "environment"),
    ],
)
def test_brief_and_team_review_before_any_run(mate, prompt, mode, title, specific):
    page = mate.open()
    page.fill("#prompt", prompt)
    page.click("#send")
    expect(page.locator("#dialog-title")).to_have_text("Project brief")
    expect(page.locator("dialog")).to_contain_text(specific)
    fields = page.locator(".brief-field")
    expect(fields).to_have_count(4)
    answer = "Book club <members> & guests"
    criteria = "Use local only"
    fields.first.locator("textarea").fill("  " + answer + " ")
    expect(fields.last.locator("textarea")).to_be_hidden()
    page.click("#more-requirements summary")
    fields.nth(1).locator("textarea").fill("   ")
    fields.last.locator("textarea").fill(criteria)
    answers = {
        fields.first.locator("span").inner_text(): answer,
        fields.last.locator("span").inner_text(): criteria,
    }
    page.click("#brief-review")
    summary = page.locator(".summary")
    expect(summary.locator("details > summary")).to_contain_text("2 answers")
    summary.locator("details > summary").click()
    expect(summary.get_by_text(answer, exact=False)).to_be_visible()
    for text in (title, prompt, answer, criteria):
        expect(summary).to_contain_text(text)
    page.click("#back")
    expect(page.locator("#prompt")).to_have_value(prompt)
    page.click("#send")
    expect(fields.first.locator("textarea")).to_have_value(answer)
    expect(fields.last.locator("textarea")).to_be_visible()
    expect(fields.last.locator("textarea")).to_have_value(criteria)
    page.click("#brief-review")
    page.click("#recommend")
    chosen = ui.roster(page)
    assert {m["provider"] for m in chosen["members"]} == {"ollama"}
    expect(page.locator("#consent")).to_contain_text("Local models only")
    assert mate.team is None and not mate.runs
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    plan = RequestPlan.model_validate(run)
    assert plan.mode == mode and plan.prompt == prompt
    assert plan.brief == answers
    assert plan.revise_from is None and plan.chat is None
    assert mate.team == chosen
    assert run["members"] == chosen["members"] and run["limit"] == chosen["limit"]


def test_changed_prompt_does_not_inherit_another_brief(mate):
    page = mate.open()
    page.fill("#prompt", "Build a website")
    page.click("#send")
    page.fill('[data-question="0"]', "Previous audience")
    page.click("#brief-review")
    page.click("#back")
    page.fill("#prompt", "Build another website")
    page.click("#send")
    expect(page.locator('[data-question="0"]')).to_have_value("")
    page.click("#brief-cancel")
    expect(page.locator("#prompt")).to_be_focused()
    assert mate.team is None and not mate.runs


def test_read_only_scorecard_discloses_evidence_and_does_not_submit(mate):
    chat = str(uuid4())
    row = turn(chat, 1, "build")
    row["request"]["members"] = [
        {"provider": "codex", "model": "director"},
        {"provider": "ollama", "model": "test:4b"},
    ]
    row["review"] = {
        "answer": "",
        "overall": 72,
        "digest": "a" * 64,
        "checks": ["HTML structure"],
        "scores": [
            {
                "criterion": "Phone width",
                "score": 72,
                "evidence": "<b>Overflow</b> at 320px",
            }
        ],
        "tasks": [
            {
                "slot": 1,
                "owns": ["css"],
                "reason": "Layout specialist",
                "prompt": "Style the page",
            }
        ],
        "limited": False,
        "suggestions": ["Reduce width."],
    }
    mate.history[chat] = {**row, "title": "Review"}
    page = mate.open()
    page.route(f"**/api/chats/{chat}", lambda route: route.fulfill(json=[row]))
    page.click(f'#recent [data-chat="{chat}"]')
    expect(page.locator(".review-heading")).to_contain_text("72/100")
    page.set_viewport_size({"width": 320, "height": 720})
    for item in page.locator(".review summary").all():
        item.click()
    expect(page.locator(".grade p")).to_have_text("<b>Overflow</b> at 320px")
    expect(page.locator(".grade p b")).to_have_count(0)
    expect(page.locator(".assignment")).to_contain_text("Style the page")
    expect(page.locator(".review li")).to_have_text("Reduce width.")
    assert page.locator(".review").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    assert not mate.runs


def turn(chat, created, mode):
    return {
        "chat": chat,
        "id": str(uuid4()),
        "created": created,
        "state": "done",
        "request": {"prompt": "Club site", "mode": mode},
        "steps": [],
        "used": 4,
        "budget": 6,
        "files": [] if mode == "ask" else ["index.html"],
        "answer": "Sample response",
    }


def open_project(mate, *, control_poll=False):
    chat = str(uuid4())
    turns = [turn(chat, 1, "build"), turn(chat, 2, "build"), turn(chat, 3, "ask")]
    mate.history[chat] = {**turns[-1], "title": "Club site"}
    page = mate.open()
    if control_poll:
        page.clock.install()
    page.route(f"**/api/chats/{chat}", lambda route: route.fulfill(json=turns))
    page.click(f'#recent [data-chat="{chat}"]')
    expect(page.locator("#mode")).to_have_text("Discuss")
    expect(page.locator(".revise-button")).to_have_count(1)
    expect(page.locator("article").nth(1).locator(".revise-button")).to_be_visible()
    return page, turns


@pytest.mark.parametrize("cancel_revision", [False, True])
def test_project_discussion_never_requests_file_changes(mate, cancel_revision):
    page, turns = open_project(mate)
    if cancel_revision:
        page.click(".revise-button")
        expect(page.locator("#mode")).to_have_text("Cancel revision")
        page.click("#mode")
    expect(page.locator("#notice")).to_contain_text("Discussion only")
    page.fill("#prompt", "Build a website in PHP with a database")
    page.click("#send")
    expect(page.locator(".summary")).to_contain_text("Answer")
    expect(page.locator("#brief-review")).to_have_count(0)
    expect(page.locator("#native")).to_be_hidden()
    assert not mate.runs
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    plan = RequestPlan.model_validate(run)
    assert str(plan.chat) == turns[0]["chat"]
    assert plan.mode == "ask" and plan.revise_from is None and not plan.brief


def test_revision_references_latest_artifact_and_preserves_format(mate):
    page, turns = open_project(mate)
    page.click(".revise-button")
    page.fill("#prompt", "Review the heading")
    page.click("#send")
    expect(page.locator("#dialog-title")).to_have_text("Request changes")
    expect(page.locator(".brief-field")).to_have_count(3)
    page.get_by_label("What should stay exactly as it is?").fill("All links")
    page.click("#brief-review")
    expect(page.locator(".summary")).to_contain_text("Website")
    expect(page.locator(".summary")).to_contain_text("All links")
    assert not mate.runs
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    plan = RequestPlan.model_validate(run)
    assert str(plan.chat) == turns[0]["chat"]
    assert str(plan.revise_from) == turns[1]["id"]
    assert plan.mode == "build" and not plan.native
    assert plan.brief == {"What should stay exactly as it is?": "All links"}


def test_other_tab_publishing_during_review_blocks_stale_revision(mate):
    page, turns = open_project(mate, control_poll=True)
    page.click(".revise-button")
    page.fill("#prompt", "Replace the heading")
    page.click("#send")
    page.click("#brief-review")
    turns.append(turn(turns[0]["chat"], 4, "build"))
    page.clock.fast_forward(7000)
    expect(page.locator(".bundle")).to_have_count(3)
    page.click("#apply")
    expect(page.locator("#toast")).to_contain_text("version changed")
    assert not mate.runs and mate.team is None


def test_deleting_project_during_interview_cannot_turn_revision_into_new_build(mate):
    page, turns = open_project(mate, control_poll=True)
    page.click(".revise-button")
    prompt = "Build a website with a new heading"
    page.fill("#prompt", prompt)
    page.click("#send")
    page.fill('[data-question="0"]', "Only replace the current heading")
    mate.history.clear()
    turns.clear()
    page.clock.fast_forward(7000)
    expect(page.locator("#title")).to_have_text("New chat")
    if page.locator("#brief-review").is_visible():
        page.click("#brief-review")
    expect(page.locator("dialog")).to_be_hidden()
    expect(page.locator("#prompt")).to_have_value(prompt)
    assert not mate.runs and mate.team is None
