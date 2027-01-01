"""Generated SQLite apps should display saved fields as text."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from mate.artifact import check
from mate.domain import BadOutput, Member, RequestPlan
from mate.engine import Engine
from mate.store import Store


def document(render):
    return f"""<!doctype html><html><body><script>
    const list = () => fetch('/api/records');
    const api = (method, path, body) => fetch('/api/records' + path, {{
        method, body, headers: {{'Content-Type':'application/json'}}
    }});
    const create = body => api('POST', '', body);
    const edit = (id, body) => api('PATCH', '/' + id, body);
    const remove = id => api('DELETE', '/' + id);
    function render(row, book) {{
        {render}
    }}
    </script></body></html>"""


@pytest.mark.parametrize(
    "script",
    [
        "fetch('/api/records'); // POST PATCH DELETE",
        "fetch('/api/records'); const methods = ['POST','PATCH','DELETE'];",
        "fetch('/api/records'); console.log('POST', 'PATCH', 'DELETE');",
        "fetch('/api/records'); const text = \"fetch(url, {method:'DELETE'}) POST PATCH\";",
        "/* fetch('/api/records', {method:'POST'}); */",
        (
            "fetch('/api/records', {method:'POST'}); fetch('/api/records/1', {method:'PATCH'}); "
            "fetch('/api/records/1', {method:'DELETE'});"
        ),
        (
            "fetch('/api/records'); fetch('/books', {method:'POST'}); "
            "fetch('/books/1', {method:'PATCH'}); fetch('/books/1', {method:'DELETE'});"
        ),
    ],
)
def test_require_actual_request_evidence(tmp_path, script):
    page = f"<html><script>{script}</script></html>"
    with pytest.raises(BadOutput, match="records API"):
        check({"index.html": page}, "app", tmp_path)


def test_allow_fetch_alias_and_options(tmp_path):
    page = """<html><script>
        const base = '/api/records';
        const load = () => window.fetch(base, {headers:{Accept:'application/json'}});
        const remove = id => fetch(`${base}/${id}`, {"method": "DELETE"});
        const save = (id, body) => {
            const method = id ? 'PATCH' : 'POST';
            return fetch(id ? base + '/' + id : base,
                {method, body, headers: {'Content-Type':'application/json'}});
        };
    </script></html>"""
    check({"index.html": page}, "app", tmp_path)


@pytest.mark.parametrize(
    "render",
    [
        "row.innerHTML = book.title;",
        "row.outerHTML = '<p>' + book.title + '</p>';",
        "row.innerHTML = `\n<span>${book.title}</span>\n`;",
        "row.innerHTML += book.title;",
        "row.insertAdjacentHTML('beforeend', book.title);",
        "row.insertAdjacentHTML('beforeend', `<b>${book.title}</b>`);",
    ],
)
def test_reject_dynamic_record_markup(tmp_path, render):
    with pytest.raises(BadOutput, match="textContent"):
        check({"index.html": document(render)}, "app", tmp_path)


@pytest.mark.parametrize(
    "render",
    [
        "row.textContent = book.title;",
        "row.innerHTML = '';",
        "row.innerHTML = '<span>Empty list</span>';",
        "row.outerHTML = `<p>Empty list</p>`;",
        "row.insertAdjacentHTML('beforeend', '<b>Title</b>');",
        "const original = row.innerHTML;",
        "// row.innerHTML = book.title;\nrow.textContent = book.title;",
        "/* row.outerHTML = book.title; */ row.textContent = book.title;",
        "row.textContent = 'row.innerHTML = book.title;';",
    ],
)
def test_allow_literal_markup_and_text(tmp_path, render):
    check({"index.html": document(render)}, "app", tmp_path)


def test_reject_reassignment_of_saved_list(tmp_path):
    page = document("records = records.filter(record => record.id !== book.id);")
    page = page.replace("<script>", "<script>const records = [];")
    with pytest.raises(BadOutput, match="const"):
        check({"index.html": page}, "app", tmp_path)


@pytest.mark.parametrize(
    "code",
    [
        "records.push(book); records[0].read = true;",
        "let records = []; records = [book];",
        "function update(records) { records = [book]; }",
        "const update = records => { records = [book]; };",
        "const update = ({ records }) => { records = [book]; };",
    ],
)
def test_allow_mutation_or_shadowing_of_top_level_constant(tmp_path, code):
    page = document(code).replace("<script>", "<script>const records = [];")
    check({"index.html": page}, "app", tmp_path)


def test_record_check_does_not_apply_to_static_sites(tmp_path):
    html = document("row.innerHTML = book.title;")
    check({"index.html": html}, "build", tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 2])
async def test_record_repair_respects_call_limit(tmp_path, limit):
    bad = document("row.innerHTML = `<span>${book.title}</span>`;")
    fixed = document("row.textContent = book.title;")
    hub = SimpleNamespace(
        work=tmp_path,
        tools=tmp_path,
        check=Mock(),
        call=AsyncMock(side_effect=[bad, fixed]),
    )
    db = Store(tmp_path / "test.sqlite3")
    engine = Engine(db, hub)
    plan = RequestPlan(
        id=uuid4(),
        prompt="Build a reading list.",
        mode="app",
        members=[Member(provider="ollama", model="test:1")],
        limit=limit,
    )
    chat = engine.submit(plan)
    await engine.tasks[str(plan.id)]
    turn = db.conversation(chat)[0]
    assert turn["used"] == hub.call.await_count == limit
    if limit == 1:
        assert turn["state"] == "failed"
        assert "textContent" in turn["error"]
        assert not turn["files"]
    else:
        assert turn["state"] == "done"
        data = json.loads(hub.call.await_args.args[1].rsplit("\n\n", 1)[1])
        assert "textContent" in data["correction"]
        assert data["previous_attempt"] == bad
        assert list(data)[-1] == "correction"
        assert "textContent =" in data["correction"]
        assert "createElement(" in data["deliverable"]
        assert db.artifact(str(plan.id)) == ("app", {"index.html": fixed})
