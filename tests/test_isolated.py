"""Offline Docker boundary, disabled-engine behavior and restart checks."""

import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from mate import browsercheck, isolated, workflow
from mate.domain import BadOutput

FILES = {
    "server.py": "raise RuntimeError('test-only-marker')",
    "schema.sql": "",
    "index.html": "<body>Offline</body>",
    "app.js": "void 0",
}
PLAN = {
    "collection": "/api/log",
    "create": "/api/add",
    "fields": ["title"],
    "rows": "items",
    "form": "entry",
}


@pytest.mark.parametrize(
    "payload",
    [b"{}", b"no", b'{"id":false}', b'{"id":"private"}', b'{"id":7,"other":0}'],
)
def test_row_action_reports_only_static_instructions(tmp_path, payload):
    check = browsercheck._Check("custom", tmp_path)
    check.probe = workflow.Probe(**PLAN, delete="/api/remove", delete_button="Delete")
    check.check_action("POST", "/api/add", payload)
    check.check_action("POST", "/api/remove", b'{"id":7}')
    assert not check.issues
    check.check_action("POST", "/api/remove", payload)
    assert len(check.issues) == 1 and "numeric id" in check.issues[0]
    assert "private" not in check.issues[0]


@pytest.mark.parametrize(
    "bad",
    [
        {"fields": []},
        {"collection": "https://example.com/"},
        {"form": "input.value"},
        {"rows": "#items"},
        {"transition": "/api/edit"},
        {"delete_button": "Remove"},
        {"fields": ["same", "same"]},
    ],
)
def test_plan_is_data_only(bad):
    with pytest.raises(ValidationError):
        workflow.Probe(**(PLAN | bad))


@pytest.mark.asyncio
async def test_runner_does_not_run_without_docker(monkeypatch):
    monkeypatch.setattr(isolated.shutil, "which", lambda _: None)
    with pytest.raises(isolated.Unavailable):
        async with isolated.Runner(FILES):
            pytest.fail()
    result = await browsercheck.check_browser(
        FILES, "custom", isolated_test=True, probe=workflow.Probe(**PLAN)
    )
    if result["status"] == "unavailable":
        pytest.skip("No Chromium installed")
    assert result["isolated"] is False and result["status"] == "partial"
    assert "Docker" in result["issues"][0]


@pytest.mark.asyncio
async def test_disposable_runner_and_cleanup(monkeypatch):
    runner = isolated.Runner(FILES)
    calls = []

    class Proc:
        returncode = 0

        async def wait(self):
            return self.returncode

        class stdin:
            @staticmethod
            def close():
                pass

    async def spawn(*args, **kwargs):
        calls.append(args)
        return Proc()

    monkeypatch.setattr(isolated.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(runner, "_spawn", spawn)
    exchange = AsyncMock(side_effect=isolated.InvalidBackend())
    monkeypatch.setattr(runner, "_exchange", exchange)
    with pytest.raises(isolated.InvalidBackend):
        async with runner:
            pytest.fail()
    assert calls[0] == ("image", "inspect", isolated.IMAGE)
    args = calls[1]
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("--user") + 1] == "65534:65534"
    assert {
        "--read-only",
        "--pull=never",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--tmpfs",
        "--memory=160m",
        "--cpus=1",
        "--pids-limit=24",
    } <= set(args)
    assert not {"--mount", "--volume", "--privileged", "--publish"} & set(args)
    assert not any(FILES["server.py"] in a for a in args)
    assert calls[-1] == ("rm", "-f", runner.name)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "//external", b""),
        ("GET", "https://example.com", b""),
        ("CONNECT", "/", b""),
        ("POST", "/api/data", b"x" * 65537),
    ],
)
async def test_request_limits(method, path, body):
    with pytest.raises(isolated.InvalidBackend):
        await isolated.Runner(FILES).request(method, path, body)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", [None, "restarting", "unknown id", "save each", "non-text", "boolean"]
)
async def test_verify_restart_detects_lost_records(monkeypatch, fault):
    class Fake:
        def __init__(self, files):
            self.items = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def request(self, method, path, body=None):
            if method == "POST":
                if path == "/api/remove":
                    item_id = json.loads(body)["id"]
                    if isinstance(item_id, bool) and fault != "boolean":
                        return (
                            400,
                            "application/json",
                            b'{"error":"ID must be an integer"}',
                        )
                    if not any(i["id"] == item_id for i in self.items):
                        if fault == "unknown id":
                            return 404, "text/html", b"missing"
                        return 404, "application/json", b'{"error":"Missing"}'
                    self.items = [i for i in self.items if i["id"] != item_id]
                    return 200, "application/json", b"{}"
                if fault != "non-text" and any(
                    type(v) is not str for v in json.loads(body).values()
                ):
                    return 400, "application/json", b'{"error":"Text only"}'
                self.items.append({**json.loads(body), "id": len(self.items) + 1})
                if fault == "save each":
                    return 200, "application/json", b"not JSON"
                return 201, "application/json", b"{}"
            return 200, "application/json", json.dumps(self.items).encode()

        async def restart(self):
            if fault == "restarting":
                self.items.clear()

    monkeypatch.setattr(workflow, "Runner", Fake)
    probe = workflow.Probe(**PLAN, delete="/api/remove", delete_button="Delete")
    if fault:
        with pytest.raises(BadOutput, match=fault):
            await workflow.backend_check(FILES, probe, strict_types=True)
    else:
        await workflow.backend_check(FILES, probe, strict_types=True)


@pytest.mark.asyncio
async def test_pinned_runtime_with_real_process_and_no_host_state():
    source = """import os,http.server
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(str(os.getuid()).encode())
http.server.HTTPServer(('127.0.0.1',8765),Handler).serve_forever()"""
    try:
        async with isolated.Runner(FILES | {"server.py": source}) as r:
            for _ in range(2):
                status, mime, body = await r.request("GET", "/api/test")
                assert (status, mime, body) == (200, "application/json", b"65534")
                await r.restart()
    except isolated.Unavailable:
        pytest.skip("Pinned Docker image not installed")


@pytest.mark.asyncio
async def test_browser_click_reaches_disposable_backend_and_reloads(monkeypatch):
    # A form must be able to dispatch its own submit event. Network navigation
    # remains blocked by form-action and all requests use the offline route.
    files = {
        **FILES,
        "index.html": '<form id="entry"><input id="title"><button>Save</button></form><ul id="items"></ul><script src="/app.js"></script>',
        "app.js": """async function refresh(){
           const records=await (await fetch('/api/log')).json();
           items.replaceChildren(...records.map(r=>{
             const li=document.createElement("li");li.textContent=r.title;return li
           }))
        }
        entry.onsubmit=async e=>{
          e.preventDefault()
          await fetch('/api/add',{method:'POST',body:JSON.stringify({title:document.querySelector('#title').value})})
          await refresh()
        }
        refresh()""",
    }
    seen = []

    class Guest:
        def __init__(self, source):
            self.items = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def request(self, method, path, body=None):
            seen.append((method, path))
            if path == "/":
                return 200, "text/html", files["index.html"].encode()
            if path == "/app.js":
                return 200, "text/javascript", files["app.js"].encode()
            if method == "POST":
                self.items.append(json.loads(body))
            return 200, "application/json", json.dumps(self.items).encode()

        async def restart(self):
            seen.append(("restart", ""))

    monkeypatch.setattr(isolated, "Runner", Guest)
    report = await browsercheck.check_browser(
        files, "custom", isolated_test=True, probe=workflow.Probe(**PLAN)
    )
    if report["status"] == "unavailable":
        pytest.skip("Chromium missing")
    assert report["status"] == "passed", report
    assert seen.count(("POST", "/api/add")) == 2 and seen.count(("restart", "")) == 1
