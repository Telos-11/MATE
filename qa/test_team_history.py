"""Offline UI checks. Run python -m playwright install chromium once, then python -m pytest qa."""

import mimetypes
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from mate.domain import TeamSettings
from qa.renderer import launch_browser

WEB = Path(__file__).resolve().parents[1] / "web"
ASSETS = {"/assets/" + p.name: p for p in WEB.iterdir() if p.is_file()}
ASSETS["/"] = WEB / "index.html"
LOCAL = [
    "gemma3:4b",
    "qwen2.5-coder:7b",
    "qwen2.5:1.5b",
    "deepseek-r1:8b",
    "qwen3-vl:4b",
    "glm4:9b",
]


def provider(name, models):
    return {
        "id": name,
        "label": name,
        "models": models,
        "efforts": ["default", "medium", "xhigh"],
        "levels": {},
        "local": models is LOCAL,
        "native": models is not LOCAL,
        "api": False,
        "login": False,
        "retry_at": 0,
        "state": "Verified",
        "usable": True,
        "verified_models": list(models),
        "unavailable_models": [],
    }


class FakeMate:
    """Share synthetic server state across fresh, otherwise isolated browser contexts."""

    def __init__(self, browser):
        self.browser = browser
        self.providers = [
            provider("codex", ["gpt-6-sol"]),
            provider("agy", ["gemini-4-hydrogen-low"]),
            provider("ollama", LOCAL),
            provider("claude_local", LOCAL),
            provider("copilot_local", LOCAL),
            provider("claude", ["sonnet", "opus", "haiku"]),
            provider("copilot", ["auto"]),
        ]
        self.team = None
        self.runs = []
        self.checks = []
        self.history = {}
        self.deleted = []
        self.errors = []

    def respond(self, route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        if url.netloc != "mate.test":
            self.errors.append(req.url)
            return route.abort()
        if path in ASSETS:
            mime = (
                "application/javascript"
                if path.endswith(".js")
                else mimetypes.guess_type(ASSETS[path].name)[0]
            )
            return route.fulfill(
                path=ASSETS[path], content_type=mime or "application/octet-stream"
            )
        if path == "/api/team":
            if req.method == "PUT":
                self.team = req.post_data_json
            body = {"team": self.team}
        elif path == "/api/providers":
            body = {"providers": self.providers, "refreshing": False}
        elif path == "/api/providers/refresh":
            body = {"ok": True}
        elif path == "/api/test" and req.method == "POST":
            self.checks.append(req.post_data_json)
            body = {"ok": True}
        elif path == "/api/runs" and req.method == "POST":
            self.runs.append(req.post_data_json)
            body = {"chat": "synthetic"}
        elif path == "/api/chats":
            body = list(self.history.values())
        elif path.startswith("/api/chats/"):
            key = path.rsplit("/", 1)[1]
            if req.method == "DELETE":
                self.deleted.append(key)
                del self.history[key]
                body = {"ok": True}
            elif key in self.history:
                row = self.history[key]
                body = [
                    dict(
                        row,
                        request={"prompt": row["title"]},
                        used=1,
                        budget=7,
                        steps=[],
                        files=[],
                    )
                ]
            else:
                body = []
        else:
            self.errors.append(f"{req.method} {req.url}")
            return route.abort()
        route.fulfill(json=body)

    def open(self):
        context = self.browser.new_context(service_workers="block")
        context.route("**/*", self.respond)
        page = context.new_page()
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        page.set_default_timeout(5000)
        page.goto("https://mate.test/")
        expect(page.locator("#choose")).to_contain_text("Team of")
        expect(page.locator("#send")).to_be_enabled()
        return page


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw, launch_browser(pw) as browser:
        yield browser


@pytest.fixture
def mate(browser):
    fake = FakeMate(browser)
    yield fake
    for context in browser.contexts:
        context.close()
    assert not fake.errors


def roster(page):
    return page.locator("#members").evaluate("""e => ({
        limit: +document.querySelector('#cap').value,
        members: Array.from(e.querySelectorAll('.card'), row => ({
            provider: row.querySelector('[aria-label^="Connection "]').value,
            model: row.querySelector('.model').value || row.querySelector('input').value,
            effort: row.querySelector('[aria-label^="Effort "]').value,
            specialty: row.querySelector('[aria-label="Specialty"]')?.value || 'Auto'
        }))
    })""")


def open_member(page, number):
    row = page.locator("#members .card").nth(number - 1)
    if row.get_attribute("open") is None:
        row.locator("summary.member-toggle").click()
    expect(row.locator(f'[aria-label="Connection {number}"]')).to_be_visible()
    return row


def advanced(page):
    if not page.locator("#cap").is_visible():
        page.locator("#advanced > summary").click()
    expect(page.locator("#cap")).to_be_visible()


def edit_team(page):
    while len(roster(page)["members"]) < 6:
        page.click("#add")
    for i, (connection, model) in enumerate(
        [
            ("agy", "gemini-4-hydrogen-low"),
            ("ollama", "qwen2.5-coder:7b"),
            ("ollama", "gemma3:4b"),
            ("claude", "sonnet"),
            ("copilot", "auto"),
        ],
        2,
    ):
        open_member(page, i)
        page.select_option(f'[aria-label="Connection {i}"]', connection)
        open_member(page, i)
        page.select_option(f'[aria-label="Model {i}"]', model)
    open_member(page, 5).locator('[aria-label="Specialty"]').select_option(
        "Engineering"
    )
    open_member(page, 1)
    page.select_option('[aria-label="Model 1"]', "")
    page.locator('[aria-label="Custom model ID"]:visible').fill("custom-dev-model")
    page.select_option('[aria-label="Effort 1"]', "xhigh")
    advanced(page)
    page.fill("#cap", "7")
    data = roster(page)
    assert len(data["members"]) == 6 and data["limit"] == 7
    return data


def assert_dialog_fits(page):
    for selector in ("dialog", "#dialog-inner > section", "#dialog-inner > footer"):
        node = page.locator(selector)
        expect(node).to_be_visible()
        assert node.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), selector
    expect(page.locator("#apply")).to_be_in_viewport()


@pytest.mark.parametrize("width", [1280, 390, 320])
def test_codex_and_four_verified_local_models(mate, width):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    local.update(verified_models=LOCAL[:5], unavailable_models=[LOCAL[2]])
    page = mate.open()
    page.set_viewport_size({"width": width, "height": 800})
    page.fill("#prompt", "Build a full-stack app for my book club.")
    page.click("#send")
    page.click("#brief-review")
    page.click("#codex-local")
    selected = roster(page)
    lead, *workers = selected["members"]
    assert lead["provider"] == "codex"
    assert len(workers) == 4
    assert {m["provider"] for m in workers} == {"ollama"}
    assert {m["model"] for m in workers} == set(LOCAL[:5]) - {LOCAL[2]}
    assert {m["specialty"] for m in workers} == {
        "Engineering",
        "Design",
        "Strategy",
        "Quality",
    }
    assert selected["limit"] == 6
    expect(page.locator("#consent")).to_contain_text("codex")
    expect(page.locator("#cap")).to_be_hidden()
    expect(page.locator("#estimate")).to_contain_text("6 AI calls")
    expect(page.locator("#members .card[open]")).to_have_count(0)
    assert_dialog_fits(page)
    expanded = open_member(page, 2)
    assert_dialog_fits(page)
    expanded.locator("summary.member-toggle").click()
    expect(expanded.locator(".model")).to_be_hidden()
    assert roster(page) == selected
    assert mate.team is None and not mate.runs
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    assert run["members"] == selected["members"]
    assert run["limit"] == 6 and run["mode"] == "app" and not run["native"]


def test_no_cloud_fallback_when_local_capacity_is_exhausted(mate):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    local.update(models=LOCAL[:3], verified_models=LOCAL[:3])
    page = mate.open()
    page.click("#choose")
    original = roster(page)
    page.click("#codex-local")
    expect(page.locator("#toast")).to_contain_text("four different Ollama models")
    assert roster(page) == original
    page.click("#offline")
    offline = roster(page)
    assert {m["provider"] for m in offline["members"]} == {"ollama"}
    assert {m["model"] for m in offline["members"]} == set(LOCAL[:3])
    page.click("#add")
    expect(page.locator("#toast")).to_contain_text("No unused models")
    assert roster(page) == offline
    assert mate.team is None and not mate.runs


def test_specialist_capacity_round_trip(mate):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    models = [*LOCAL, "qwen3.5:9b", "granite-code:8b", "gemma4:e2b"]
    local.update(models=models, verified_models=models)
    page = mate.open()
    page.click("#choose")
    page.click("#offline")
    for size in range(len(roster(page)["members"]), 9):
        expect(page.locator("#add")).to_be_enabled()
        page.click("#add")
        expect(page.locator("#members .card")).to_have_count(size + 1)
    full = roster(page)
    assert len(full["members"]) == 9
    assert {m["provider"] for m in full["members"]} == {"ollama"}
    assert {m["model"] for m in full["members"]} == set(models)
    assert full["limit"] >= 10
    TeamSettings.model_validate(full)
    expect(page.locator("#add")).to_be_hidden()
    expect(page.locator("#team-size")).to_contain_text("8 specialist")
    open_member(page, 9)
    page.click('[aria-label="Remove member 9"]')
    expect(page.locator("#add")).to_be_enabled()
    page.click("#add")
    expect(page.locator("#members .card")).to_have_count(9)
    selected = roster(page)
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    assert mate.team == selected and not mate.runs
    page.reload()
    expect(page.locator("#choose")).to_contain_text("Team of 9")
    page.click("#choose")
    assert roster(page) == selected


def test_advanced_limit_is_hidden_and_validated_for_local_teams(mate):
    page = mate.open()
    page.click("#choose")
    page.click("#offline")
    expect(page.locator("#cap")).to_be_hidden()
    advanced(page)
    expect(page.locator("#advanced")).to_contain_text("A call is one request")
    page.fill("#cap", "1")
    page.click("#apply")
    expect(page.locator("dialog")).to_be_visible()
    expect(page.locator("#cap")).to_be_focused()
    expect(page.locator("#toast")).to_contain_text("Choose a limit")
    assert mate.team is None
    page.fill("#cap", "11")
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    expect(page.locator("#budget")).to_have_text("Up to 11 AI calls")
    assert mate.team["limit"] == 11 and not mate.runs


def test_codex_review_explains_planned_calls_even_with_higher_saved_limit(mate):
    page = mate.open()
    page.click("#choose")
    selected = edit_team(page)
    page.fill("#cap", "15")
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    assert mate.team == {**selected, "limit": 15}
    expect(page.locator("#budget")).to_have_text("7 AI calls")
    page.fill("#prompt", "Build a portfolio website")
    page.click("#send")
    page.click("#brief-review")
    expect(page.locator("#cap")).to_be_hidden()
    expect(page.locator("#consent")).to_contain_text("7 AI calls")
    advanced(page)
    expect(page.locator("#cap")).to_have_value("15")
    expect(page.locator("#usage-details")).to_contain_text(
        "1 plan + 5 specialists + 1 review = 7 AI calls"
    )
    page.click("#back")
    assert not mate.runs


@pytest.mark.parametrize("review", [False, True], ids=["draft", "review"])
def test_connections_round_trip(mate, review):
    page = mate.open()
    if review:
        page.fill("#prompt", "Build a synthetic test website.")
        page.click("#send")
        page.click("#brief-review")
    else:
        page.click("#choose")
    selected = edit_team(page)
    if review:
        expect(page.locator("#native")).to_be_hidden()
    page.click('dialog [data-do="connections"]')
    page.click("#refresh")
    expect(page.locator("#toast")).to_contain_text("Checking available models")
    page.click('dialog [data-do="team"]' if review else "#close")
    assert mate.team is None and not mate.runs
    assert roster(page) == selected
    expect(page.locator('[aria-label="Connection 1"]')).to_be_visible()
    expect(page.locator("#cap")).to_be_visible()
    if review:
        expect(page.locator("#dialog-title")).to_have_text("Review this request")
        expect(page.locator("#native")).not_to_be_checked()
        page.click("#apply")
        expect(page.locator("dialog")).not_to_be_visible()
        assert mate.team == selected
        (run,) = mate.runs
        assert run["members"] == selected["members"] and run["limit"] == 7
        assert run["mode"] == "build" and not run["native"]
    else:
        page.click("#back")
        page.click("#choose")
        assert len(roster(page)["members"]) == 3
        assert mate.team is None


def test_hosted_and_local_models_never_mix(mate):
    page = mate.open()
    page.click("#choose")
    open_member(page, 2)
    connections = page.locator('[aria-label="Connection 2"]')
    for blocked in ("codex", "claude_local", "copilot_local"):
        expect(connections.locator(f'option[value="{blocked}"]')).to_have_count(0)
    for client, models in (
        ("claude", ["sonnet", "opus", "haiku"]),
        ("copilot", ["auto"]),
    ):
        open_member(page, 2)
        connections.select_option(client)
        expect(connections.locator("option:checked")).to_contain_text("hosted")
        options = page.locator('[aria-label="Model 2"] option').evaluate_all(
            "options => options.map(option => option.value).filter(Boolean)"
        )
        assert options == models
    page.click("#offline")
    members = roster(page)["members"]
    assert len({m["model"] for m in members}) == len(members)
    assert all(m["provider"] == "ollama" for m in members)
    page.click("dialog [data-do=connections]")
    expect(
        page.locator('[data-p="claude_local"],[data-p="copilot_local"]')
    ).to_have_count(0)
    page.select_option("#test-model-ollama", "glm4:9b")
    page.click('[data-action="test"][data-p="ollama"]')
    expect(page.locator("#toast")).to_contain_text("glm4:9b")
    expect(page.locator("#test-model-ollama")).to_have_value("glm4:9b")
    assert [(c["provider"], c["model"]) for c in mate.checks] == [("ollama", "glm4:9b")]
    assert mate.team is None and not mate.runs


def test_test_dropdown_survives_failure_refresh_and_reopen(mate):
    page = mate.open()
    page.click("#choose")
    saved = roster(page)
    page.click("dialog [data-do=connections]")
    page.select_option("#test-model-ollama", "glm4:9b")
    page.select_option("#test-model-claude", "opus")
    page.route("**/api/test", lambda r: r.fulfill(status=409, json={"error": "Busy"}))
    page.click('[data-action="test"][data-p="ollama"]')
    expect(page.locator("#toast")).to_contain_text("Busy")
    expect(page.locator("#test-model-ollama")).to_have_value("glm4:9b")
    page.click("#refresh")
    expect(page.locator("#toast")).to_contain_text("Checking available models")
    expect(page.locator("#test-model-ollama")).to_have_value("glm4:9b")
    expect(page.locator("#test-model-claude")).to_have_value("opus")
    page.click("#close")
    assert roster(page) == saved
    page.click("dialog [data-do=connections]")
    expect(page.locator("#test-model-ollama")).to_have_value("glm4:9b")
    assert mate.team is None and not mate.runs


@pytest.mark.parametrize("opt_in", [True, False])
def test_local_only_review_requires_deliberate_cloud_choice(mate, opt_in):
    page = mate.open()
    page.fill(
        "#prompt",
        "Design a website" if opt_in else "Design a website. Use only local models.",
    )
    page.click("#send")
    if opt_in:
        page.fill('[data-question="0"]', "No cloud")
    page.click("#brief-review")
    expect(page.locator("#local-warning")).to_be_visible()
    expect(page.locator("#local-warning")).to_contain_text("codex")
    expect(page.locator("#apply")).to_be_disabled()
    assert mate.team is None and not mate.runs
    if opt_in:
        page.check("#allow-hosted")
        expect(page.locator("#apply")).to_be_enabled()
        open_member(page, 2)
        page.select_option('[aria-label="Connection 2"]', "claude")
        expect(page.locator("#allow-hosted")).not_to_be_checked()
        expect(page.locator("#apply")).to_be_disabled()
        page.check("#allow-hosted")
    else:
        page.click("#offline")
        expect(page.locator("#local-warning")).to_be_hidden()
    expect(page.locator("#apply")).to_be_enabled()
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    (run,) = mate.runs
    assert any(m["provider"] != "ollama" for m in run["members"]) == opt_in


@pytest.mark.parametrize("enough", [True, False])
def test_legacy_conversion_is_verified_distinct_and_draft_only(mate, enough):
    member = lambda p, m: {
        "provider": p,
        "model": m,
        "effort": "default",
        "specialty": "Auto",
    }
    original = mate.team = {
        "members": [
            member("codex", "gpt-6-sol"),
            member("ollama", LOCAL[1]),
            member("claude_local", LOCAL[0]),
            member("copilot_local", LOCAL[0]),
            member("copilot", "auto"),
        ],
        "limit": 7,
    }
    local = next(p for p in mate.providers if p["id"] == "ollama")
    local.update(
        verified_models=LOCAL[:5] if enough else LOCAL[:3],
        unavailable_models=[LOCAL[2]],
    )
    mate.providers[-1].update(usable=False, state="Sign in")
    page = mate.open()
    page.set_viewport_size({"width": 390, "height": 844})
    page.click("#choose")
    assert roster(page) == original
    expect(page.locator("#apply")).to_be_disabled()
    open_member(page, 3)
    expect(page.locator('[aria-label="Connection 3"] option:checked')).to_contain_text(
        "legacy"
    )
    expect(page.locator('[aria-label="Model 3"]')).to_be_disabled()
    if enough:
        page.click("#replace-local")
        converted = roster(page)
        assert (
            converted["limit"] == 7
            and converted["members"][:2] == original["members"][:2]
        )
        local_slots = converted["members"][1:]
        assert all(m["provider"] == "ollama" for m in local_slots)
        assert {m["model"] for m in local_slots} == {
            LOCAL[0],
            LOCAL[1],
            LOCAL[3],
            LOCAL[4],
        }
        expect(page.locator("#apply")).to_be_enabled()
    else:
        expect(page.locator("#replace-local")).to_be_hidden()
    page.click("#back")
    page.click("#choose")
    assert roster(page) == mate.team == original
    assert not mate.runs


def test_coordinator_needs_a_specialist_and_suggestions_exclude_failed_model(mate):
    local = next(p for p in mate.providers if p["id"] == "ollama")
    local.update(unavailable_models=["deepseek-r1:8b"])
    page = mate.open()
    page.fill("#prompt", "Design an aesthetic website for my store")
    page.click("#send")
    page.click("#brief-review")
    page.click("#recommend")
    members = roster(page)["members"]
    assert members[0]["provider"] == "codex"
    assert members[1]["specialty"] == "Design"
    assert all(m["model"] != "deepseek-r1:8b" for m in members)
    expect(page.locator("#solo")).to_be_hidden()
    expect(page.locator("#native")).to_be_hidden()
    for n in range(len(members), 1, -1):
        open_member(page, n)
        page.click(f'[aria-label="Remove member {n}"]')
    expect(page.locator("#apply")).to_be_disabled()
    expect(page.locator("#team-notice")).to_contain_text("Add at least one specialist")
    assert not mate.runs and mate.team is None


def test_save_reload_and_fresh_browser(mate):
    page = mate.open()
    page.click("#choose")
    selected = edit_team(page)
    page.click("#apply")
    expect(page.locator("dialog")).not_to_be_visible()
    assert mate.team == selected and not mate.runs
    page.reload()
    expect(page.locator("#choose")).to_contain_text("Team of 6")
    page.click("#choose")
    assert roster(page) == selected
    page.context.close()

    # A temporarily disconnected provider must not silently drop a specialist.
    mate.providers[-1].update(usable=False, state="Offline", models=[])
    page = mate.open()
    expect(page.locator("#budget")).to_have_text("7 AI calls")
    page.click("#choose")
    assert roster(page) == selected


@pytest.mark.parametrize(
    "name,model", [("deepseek", "deepseek-flash"), ("zai", "glm-5.4")]
)
def test_model_effort_round_trip_and_escape(mate, name, model):
    entry = provider(name, [model, "other"])
    entry.update(
        api=True,
        native=False,
        efforts=["default"],
        levels={model: ["default", "low", "high", "max"]},
    )
    mate.providers.append(entry)
    page = mate.open()
    page.click("#choose")
    open_member(page, 1)
    page.select_option('[aria-label="Connection 1"]', name)
    open_member(page, 1)
    page.select_option('[aria-label="Effort 1"]', "max")
    page.click('dialog [data-do="connections"]')
    page.keyboard.press("Escape")
    expect(page.locator("#members")).to_be_visible()
    selected = roster(page)
    assert selected["members"][0]["effort"] == "max"
    page.click("#apply")
    expect(page.locator("dialog")).to_be_hidden()
    page.reload()
    expect(page.locator("#send")).to_be_enabled()
    page.click("#choose")
    assert roster(page) == selected
    open_member(page, 1)
    page.select_option('[aria-label="Model 1"]', "other")
    assert roster(page)["members"][0]["effort"] == "default"


def test_chat_removed_by_another_tab(mate):
    mate.history["a"] = {
        "chat": "a",
        "id": "a",
        "state": "done",
        "title": "Sample",
        "created": 123,
    }
    page = mate.open()
    page.click("#recent [data-chat=a]")
    expect(page.locator("#title")).to_have_text("Sample")
    page.fill("#prompt", "Unsent draft")
    del mate.history["a"]
    expect(page.locator("#title")).to_have_text("New chat", timeout=10000)
    expect(page.locator("#delete")).to_be_hidden()
    expect(page.locator("#prompt")).to_have_value("Unsent draft")
    assert page.evaluate("localStorage.getItem('mate.chat')") is None
    assert not mate.runs


@pytest.mark.parametrize("search", [False, True], ids=["recent", "search"])
def test_delete_and_cancel(mate, search):
    mate.history = {
        key: {"chat": key, "id": key, "state": state, "title": title, "created": 123}
        for key, state, title in [
            ("a", "done", "Alpha"),
            ("b", "failed", "Beta"),
            ("c", "running", "Gamma"),
        ]
    }
    page = mate.open()
    page.click("#recent [data-chat=c]")
    expect(page.locator("#title")).to_have_text("Gamma")
    expect(page.locator("#delete")).to_be_hidden()
    page.click("#recent [data-chat=a]")
    expect(page.locator("#title")).to_have_text("Alpha")
    page.fill("#prompt", "Unsaved message")
    for action in ("cancel", "erase"):
        if search:
            page.click('[data-do="search"]')
        panel = page.locator("#results" if search else "#recent")
        expect(panel.get_by_role("button", name="Delete chat Gamma")).to_have_count(0)
        if search:
            page.fill("#query", "Beta")
        panel.get_by_role("button", name="Delete chat Beta").click()
        expect(page.locator("dialog")).to_contain_text("Beta")
        expect(page.locator("dialog [data-do=cancel]")).to_be_focused()
        page.click(f"dialog [data-do={action}]")
        expect(page.locator("dialog")).not_to_be_visible()
        if action == "cancel":
            assert not mate.deleted
    expect(page.locator("#recent [data-chat=b]")).to_have_count(0)
    assert mate.deleted == ["b"]
    expect(page.locator("#prompt")).to_have_value("Unsaved message")
    expect(page.locator("#title")).to_have_text("Alpha")
    page.click("#delete")
    page.click("dialog [data-do=erase]")
    expect(page.locator("#title")).to_have_text("New chat")
    assert mate.deleted == ["b", "a"]
    assert list(mate.history) == ["c"]
