import asyncio
import io
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from mate.artifact import capture, check
from mate.domain import (
    BadOutput,
    Member,
    Problem,
    Quota,
    RequestPlan,
    object_reply,
    validate_files,
)
from mate.engine import Engine
from mate.server import Access, make_app
from mate.store import Store

lead = Member(provider="claude", model="lead")
design = Member(provider="agy", model="designer", specialty="Design")
qa = Member(provider="ollama", model="test:1", specialty="Quality")


def plan(**kw):
    return RequestPlan(
        **{"id": uuid4(), "prompt": "A calculator", "members": [lead], "limit": 1, **kw}
    )


@pytest.fixture
def db(tmp_path):
    return Store(tmp_path / "workspace.sqlite3")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "../x",
        "C:/x",
        "/x",
        "a//x",
        r"a\b",
        ".git/config",
        "secret:stream",
        "con.py",
        "a/NUL",
        "aux.md",
        "try.exe",
        "settings.",
        "a/.env",
        "jobs/AGENTS.md",
        "hello/file.lnk",
        "../",
    ],
)
def test_paths(bad):
    with pytest.raises(BadOutput):
        validate_files({bad: "x"})


@pytest.mark.parametrize(
    "files",
    [
        {},
        {"a": "a", "A": "b"},
        {"a": "x", "A/b": "y"},
        {"a": "\x00"},
        {"a": "é" * 160001},
        {str(i): "" for i in range(49)},
    ],
)
def test_invalid_projects(files):
    with pytest.raises(BadOutput):
        validate_files(files)


def test_duplicate_and_fenced():
    with pytest.raises(BadOutput):
        object_reply('{"x":1,"x":2}')
    assert object_reply('```json\n{"x":2}\n```') == {"x": 2}


def test_no_links(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("no", encoding="utf8")
    os.link(outside, folder / "linked")
    with pytest.raises(BadOutput):
        capture(folder)


@pytest.mark.parametrize(
    "contents",
    [
        "<html>",
        '<html><script src="x"></script></html>',
        "<html><iframe></iframe></html>",
        '<html><a onclick="0"></a></html>',
        '<html><i id="x"></i><p id="x"></p></html>',
    ],
)
def test_broken_website(tmp_path, contents):
    with pytest.raises(BadOutput):
        check({"index.html": contents}, "build", tmp_path)


@pytest.mark.parametrize(
    "kw",
    [
        {"members": []},
        {"members": [lead, lead], "limit": 3},
        {"members": [lead, qa], "limit": 2},
        {"native": True},
        {"members": [qa], "mode": "code", "native": True},
        {"limit": 19},
        {"prompt": " "},
        {"extra": "unknown"},
    ],
)
def test_bad_plan(kw):
    with pytest.raises(ValidationError):
        plan(**kw)


def test_atomic_budget(db):
    p = plan(limit=3)
    rid = str(p.id)
    assert db.submit(p)
    assert not db.submit(p)
    with pytest.raises(Problem):
        db.submit(plan(id=p.id, prompt="changed"))
    with pytest.raises(Problem):
        db.submit(plan(chat=p.id))
    db.start(rid)

    def try_reserve(_):
        try:
            db.reserve(rid, "step", 0)
            return True
        except Quota:
            return False

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(try_reserve, range(20))) == 3
    assert len(db.conversation(rid)[0]["steps"]) == 3
    assert db.finish(rid, "cancelled")
    assert not db.finish(rid, "done")
    assert db.conversation(rid)[0]["state"] == "cancelled"


def test_interrupted(db):
    p = plan()
    rid = str(p.id)
    db.submit(p)
    db.start(rid)
    db.reserve(rid, "step", 0)
    item = Store(db.path).conversation(rid)[0]
    assert item["state"] == item["steps"][0]["state"] == "interrupted"


@pytest.mark.parametrize("now", [100, 0])
def test_chat_version_order_is_independent_of_clock(db, monkeypatch, now):
    monkeypatch.setattr("mate.store.time.time", lambda: 100)
    first = plan(mode="code", prompt="First")
    other = plan(prompt="Different chat")
    latest = plan(mode="code", chat=first.id, revise_from=first.id, prompt="Second")
    db.submit(first)
    db.finish(str(first.id), "done", files={"a.txt": "first"})
    db.submit(other)
    db.finish(str(other.id), "done")
    monkeypatch.setattr("mate.store.time.time", lambda: now)
    db.submit(latest)
    db.finish(str(latest.id), "done", files={"a.txt": "latest"})
    chat = str(first.id)
    assert [(r["id"], r["title"]) for r in db.history()] == [
        (str(latest.id), "First"),
        (str(other.id), "Different chat"),
    ]
    assert [r["id"] for r in db.conversation(chat)] == [chat, str(latest.id)]
    messages, files = db.context(chat)
    assert [m["user"] for m in messages] == ["First", "Second"]
    assert files == {"a.txt": "latest"}
    with pytest.raises(Problem, match="latest"):
        db.submit(plan(mode="code", chat=first.id, revise_from=first.id))
    assert db.submit(plan(mode="code", chat=first.id, revise_from=latest.id))


class Hub:
    def __init__(self, path, replies=()):
        self.work = self.tools = path
        self.calls = []
        self.replies = iter(replies)

    def check(self, m):
        pass

    async def call(self, m, prompt, **kw):
        self.calls.append((m, prompt))
        result = next(self.replies)
        if isinstance(result, Exception):
            raise result
        return result


async def run(db, p, hub):
    engine = Engine(db, hub)
    chat = engine.submit(p)
    await engine.tasks[str(p.id)]
    return db.conversation(chat)[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["ollama"])
async def test_local_html_repairs_keep_artifact_checks(db, tmp_path, provider):
    p = plan(mode="build", members=[Member(provider=provider, model="test:1")], limit=2)
    valid = "<!doctype html><html><body>Test</body></html>"
    hub = Hub(
        tmp_path, ["<html><iframe></iframe></html>", "```html\n" + valid + "\n```"]
    )
    turn = await run(db, p, hub)
    assert turn["state"] == "done" and turn["used"] == 2
    assert db.artifact(str(p.id))[1] == {"index.html": valid}
    report = db.build_report(str(p.id))
    assert report["source_checks"] == ["File paths and size", "HTML structure"]
    assert report["matches_review"] is True
    assert "Output ONLY complete HTML" in hub.calls[0][1]
    assert "correction" in hub.calls[1][1]


@pytest.mark.asyncio
async def test_local_app_team_gets_record_handling_instructions(db, tmp_path):
    team = [Member(provider="ollama", model=f"test:{n}") for n in range(2)]
    page = """<html><script>
    const list = () => fetch('/api/records');
    const save = (id, body) => fetch(id ? '/api/records/' + id : '/api/records',
      {method: id ? 'PATCH' : 'POST', body, headers: {'Content-Type':'application/json'}});
    const remove = id => fetch('/api/records/' + id, {method:'DELETE'});
    </script></html>"""
    hub = Hub(tmp_path, ['{"tasks":["review"]}', "Review notes", page])
    turn = await run(db, plan(mode="app", members=team, limit=3), hub)
    assert turn["state"] == "done"
    report = db.build_report(turn["id"])
    assert "Records API references" in report["source_checks"]
    assert "Record display checks" in report["source_checks"]
    assert report["matches_review"] is True
    assert "textContent" in hub.calls[1][1]
    assert hub.calls[2][1].rindex("textContent =") > hub.calls[2][1].index(
        "Review notes"
    )


@pytest.mark.asyncio
async def test_team_parallel_and_integration(db, tmp_path):
    class Parallel(Hub):
        def __init__(self, path):
            super().__init__(path)
            self.seen = set()
            self.both = asyncio.Event()

        async def call(self, m, prompt, **kw):
            self.calls.append((m, prompt))
            if len(self.calls) == 1:
                return '{"tasks":["layout","edge cases"]}'
            if m == lead:
                assert "draft A" in prompt and "draft B" in prompt
                return "finished"
            assert ("layout" if m == design else "edge cases") in prompt
            self.seen.add(m.model)
            if len(self.seen) == 2:
                self.both.set()
            await asyncio.wait_for(self.both.wait(), 1)
            return "draft A" if m == design else "draft B"

    item = await run(db, plan(members=[lead, design, qa], limit=4), Parallel(tmp_path))
    assert (item["state"], item["answer"], item["used"]) == ("done", "finished", 4)


@pytest.mark.asyncio
async def test_failed_specialist_visible(db, tmp_path):
    hub = Hub(tmp_path, ["invalid plan", Problem("offline"), "useful advice", "final"])
    item = await run(db, plan(members=[lead, design, qa], limit=4), hub)
    assert item["steps"][1]["state"] == "failed"
    assert item["answer"] == "final"
    assert "useful advice" in hub.calls[-1][1]


@pytest.mark.asyncio
async def test_repairs_and_last_good_snapshot(db, tmp_path):
    p = plan(mode="code", limit=2)
    hub = Hub(
        tmp_path,
        [
            '{"answer":"draft","files":{"one.py":"a="}}',
            '{"answer":"fixed","files":{"one.py":"n=1"}}',
        ],
    )
    item = await run(db, p, hub)
    assert (item["used"], item["state"]) == (2, "done")
    assert "syntax" in hub.calls[-1][1]
    follow = plan(mode="code", chat=p.id, revise_from=p.id)
    item = await run(db, follow, Hub(tmp_path, ["bad"]))
    assert item["state"] == "failed"
    messages, files = db.context(str(p.id))
    assert files == {"one.py": "n=1"}
    assert len(messages) == 1
    next_step = plan(mode="code", chat=p.id, revise_from=p.id)
    item = await run(
        db,
        next_step,
        Hub(
            tmp_path, ['{"answer":"done","files":{"two.py":"n=2"},"remove":["one.py"]}']
        ),
    )
    assert item["files"] == ["two.py"]
    assert db.artifact(str(p.id))[1] == files


@pytest.mark.asyncio
async def test_stop(db, tmp_path):
    class Delayed(Hub):
        started = asyncio.Event()

        async def call(self, *a, **kw):
            self.started.set()
            await asyncio.sleep(100)

    hub = Delayed(tmp_path)
    engine = Engine(db, hub)
    rid = engine.submit(plan())
    task = engine.tasks[rid]
    await hub.started.wait()
    engine.stop(rid)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert db.conversation(rid)[0]["state"] == "cancelled"
    assert db.conversation(rid)[0]["steps"][0]["state"] == "stopped"


@pytest.mark.asyncio
async def test_native_folder_deleted_after_capture(db, tmp_path):
    class Files(Hub):
        async def call(self, m, prompt, workspace, **kw):
            self.folder = workspace
            (workspace / "example.py").write_text("x=5")
            return "Ready"

    hub = Files(tmp_path)
    item = await run(db, plan(mode="code", native=True), hub)
    assert not hub.folder.exists()
    assert item["files"] == ["example.py"]


@pytest.mark.asyncio
async def test_http_boundaries_and_zip(tmp_path):
    auth = Access()
    origin = "http://127.0.0.1:7420"
    app = make_app(tmp_path, tmp_path, "http://127.0.0.1:11434", 7420, auth)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=origin,
        headers={"X-Mate": "1", "Origin": origin},
    )
    assert (await client.get("/api/chats")).status_code == 401
    assert (await client.post("/launch")).status_code == 403
    code = (
        await client.post("/launch", headers={"X-Mate-Launch": auth.launch})
    ).json()["code"]
    for bad in [
        {"Origin": "null"},
        {"Origin": "https://invalid.test"},
        {"Host": "invalid.test"},
        {"X-Mate": "0"},
    ]:
        assert (
            await client.post("/api/unlock", json={"code": code}, headers=bad)
        ).status_code == 403
    assert (await client.post("/api/unlock", json={"code": code})).status_code == 200
    assert (await client.post("/api/unlock", json={"code": code})).status_code == 409
    assert (await client.get("/api/chats")).json() == []
    bad = await client.post("/api/runs", json={"token": "secret-string"})
    assert bad.status_code == 422 and "secret-string" not in bad.text
    p = plan(mode="app")
    rid = str(p.id)
    db = app.state.engine.db
    db.submit(p)
    db.finish(rid, "done", "ok", {"index.html": "<html>Hello</html>"})
    prefix = "/api/runs/" + rid
    assert (await client.get(prefix + "/preview")).status_code == 403
    preview = await client.get(
        prefix + "/preview", headers={"sec-fetch-dest": "iframe"}
    )
    csp = preview.headers["content-security-policy"]
    assert "sandbox" in csp and "allow-same-origin" not in csp
    assert "window.fetch" in preview.text
    with zipfile.ZipFile(
        io.BytesIO((await client.get(prefix + "/download")).content)
    ) as z:
        assert set(z.namelist()) == {
            "index.html",
            "server.py",
            "Start.cmd",
            "MATE-README.txt",
        }
        assert b"window.fetch" not in z.read("index.html")
    assert len((await client.get("/api/library")).json()) == 1
    assert (await client.delete("/api/chats/" + rid)).status_code == 200
    assert not (await client.get("/api/library")).json()
    await client.post("/api/lock")
    assert (await client.get("/api/providers")).status_code == 401

    await client.aclose()
