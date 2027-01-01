"""Ollama queue tests use synthetic NDJSON streams and isolated SQLite stores."""

import asyncio
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from mate import downloads
from mate.downloads import MODELS, QUEUE_KEY, Downloads
from mate.server import Access, make_app
from mate.store import Store

pytestmark = pytest.mark.asyncio
CODER, GEMMA, QWEN = MODELS[:3]


class PausedStream(httpx.AsyncByteStream):
    def __init__(self):
        self.waiting = asyncio.Event()
        self.closed = False

    async def __aiter__(self):
        yield b'{"digest":"first","completed":5,"total":10}\n'
        yield b'{"digest":"first","completed":9,"total":10}\n'
        yield b'{"digest":"second","completed":3,"total":5}\n'
        self.waiting.set()
        await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


@pytest.fixture
def fake(tmp_path, monkeypatch):
    installed, requests, replies = [], [], []
    provider = SimpleNamespace(
        store=Store(tmp_path / "test.sqlite3"),
        models={"ollama": []},
        url="http://127.0.0.1:62235",
    )

    async def scan(key):
        if key == "ollama":
            provider.models[key] = installed.copy()

    provider.discover = AsyncMock(side_effect=scan)

    def handle(request):
        assert request.method == "POST"
        assert str(request.url) == provider.url + "/api/pull"
        data = json.loads(request.content)
        assert data == {"model": data["model"], "stream": True}
        requests.append(data["model"])
        if replies:
            return replies.pop(0)
        installed.append(data["model"])
        return httpx.Response(200, content=b'{"status":"success"}\n')

    factory = partial(httpx.AsyncClient, transport=httpx.MockTransport(handle))
    monkeypatch.setattr(downloads, "AsyncClient", factory)
    monkeypatch.setattr(downloads, "BACKOFF", (0, 0))
    return SimpleNamespace(
        provider=provider, requests=requests, installed=installed, replies=replies
    )


async def finish(queue):
    await asyncio.wait_for(queue.worker, 3)


async def test_sequential_durable_queue_and_cancel(fake):
    store = fake.provider.store
    store.save = Mock(wraps=store.save)
    queue = Downloads(fake.provider)
    paused = PausedStream()
    fake.replies.append(httpx.Response(200, stream=paused))
    queue.start()
    assert queue.worker is None
    assert queue.enqueue(CODER)["state"] == "queued"
    queue.enqueue(GEMMA)
    queue.enqueue(QWEN)
    await asyncio.wait_for(paused.waiting.wait(), 3)
    assert fake.requests == [CODER]
    assert json.loads(store.setting(QUEUE_KEY)) == [CODER, GEMMA, QWEN]
    head = queue.enqueue(CODER)
    assert head["state"] == "downloading"
    assert (head["completed"], head["total"]) == (12, 15)
    assert store.save.call_count == 3
    assert (await queue.cancel(GEMMA))["state"] == "available"
    assert not paused.closed
    assert (await queue.cancel(CODER))["state"] == "available"
    assert paused.closed
    await finish(queue)
    assert fake.requests == [CODER, QWEN]
    assert store.setting(QUEUE_KEY) is None
    assert queue.enqueue(QWEN)["state"] == "installed"
    assert store.save.call_count == 6


async def test_restart_preflight_skips_installed_and_disallowed(fake):
    store = fake.provider.store
    store.save(QUEUE_KEY, json.dumps([GEMMA, "private:bad", GEMMA, CODER]).encode())
    fake.installed.append(GEMMA)
    paused = PausedStream()
    fake.replies.append(httpx.Response(200, stream=paused))
    first = Downloads(fake.provider)
    first.start()
    await asyncio.wait_for(paused.waiting.wait(), 3)
    await first.shutdown()
    assert paused.closed and json.loads(store.setting(QUEUE_KEY)) == [CODER]
    second = Downloads(fake.provider)
    second.start()
    await finish(second)
    assert fake.requests == [CODER, CODER]
    assert fake.provider.models["ollama"] == [GEMMA, CODER]
    assert store.setting(QUEUE_KEY) is None
    assert [r["state"] for r in second.snapshot()["models"][:3]] == [
        "installed",
        "installed",
        "available",
    ]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503),
        httpx.Response(429),
        httpx.Response(200, json={"status": "pulling manifest"}),
        httpx.Response(200, json={"error": "temporary error https://secret"}),
        httpx.Response(200, content=b"{bad-json"),
    ],
)
async def test_transient_failure_recovers(fake, response):
    fake.replies.append(response)
    queue = Downloads(fake.provider)
    queue.enqueue(CODER)
    await finish(queue)
    assert fake.requests == [CODER, CODER]
    assert queue.snapshot()["models"][0]["state"] == "installed"


async def test_error_redaction_and_manual_retry(fake):
    fake.replies.extend(
        [
            httpx.Response(200, json={"error": "not enough space secret"}),
            *[httpx.Response(200, json={"error": "oops secret"}) for _ in range(3)],
        ]
    )
    queue = Downloads(fake.provider)
    for name in (CODER, GEMMA, QWEN):
        queue.enqueue(name)
    await finish(queue)
    assert fake.requests == [CODER, GEMMA, GEMMA, GEMMA, QWEN]
    a, b, c = queue.snapshot()["models"][:3]
    assert a["state"] == b["state"] == "failed"
    assert "space" in a["message"]
    assert "secret" not in str(queue.snapshot())
    assert c["state"] == "installed"
    assert queue.enqueue(CODER)["state"] == "queued"
    await finish(queue)
    assert queue.snapshot()["models"][0]["state"] == "installed"


async def test_api_boundary_and_startup_resume(tmp_path, fake):
    auth = Access()
    Store(tmp_path / "mate.sqlite3").save(QUEUE_KEY, json.dumps([QWEN]).encode())
    app = make_app(tmp_path, tmp_path, fake.provider.url, 7733, auth)
    queue = app.state.downloads
    queue.providers.discover = fake.provider.discover
    queue.providers.models = fake.provider.models
    origin = "http://127.0.0.1:7733"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=origin,
            headers={"Origin": origin, "X-Mate": "1"},
        ) as client,
    ):
        await finish(queue)
        assert fake.requests == [QWEN]
        path = "/api/downloads"
        model = path + "/" + CODER
        assert (await client.get(path)).status_code == 401
        assert (await client.post(model)).status_code == 401
        assert (
            await client.post("/api/unlock", json={"code": auth.issue()})
        ).is_success
        assert (await client.post(model, headers={"Origin": "null"})).status_code == 403
        assert (await client.post(model, headers={"X-Mate": "0"})).status_code == 403
        assert (await client.post(path + "/other:cloud")).status_code == 409
        assert (await client.post(path + "/other/cancel")).status_code == 409
        states = (await client.get(path)).json()["models"]
        assert [row["name"] for row in states] == list(MODELS)
        assert states[2]["state"] == "installed"
        paused = PausedStream()
        fake.replies.append(httpx.Response(200, stream=paused))
        assert (await client.post(model)).json()["state"] == "queued"
        await asyncio.wait_for(paused.waiting.wait(), 3)
        assert (await client.post(model + "/cancel")).json()["state"] == "available"
        assert paused.closed


async def test_cancel_while_retrying_and_requeue(fake, monkeypatch):
    queue = Downloads(fake.provider)
    monkeypatch.setattr(downloads, "BACKOFF", (90,))
    fake.replies.append(httpx.Response(503))
    queue.enqueue(CODER)
    queue.enqueue(GEMMA)
    async with asyncio.timeout(3):
        while "Retrying" not in queue.snapshot()["models"][0]["message"]:
            await asyncio.sleep(0)
        stopping = asyncio.create_task(queue.cancel(CODER))
        await asyncio.sleep(0)
        assert queue.enqueue(CODER)["state"] == "queued"
        await stopping
        await finish(queue)
    assert fake.requests == [CODER, GEMMA, CODER]
    assert fake.provider.store.setting(QUEUE_KEY) is None


async def test_no_implicit_download_on_corrupt_settings(fake):
    for raw in (b"broken", b"42", b'["other:cloud"]', b"[null]"):
        fake.provider.store.save(QUEUE_KEY, raw)
        queue = Downloads(fake.provider)
        queue.start()
        assert queue.worker is None
        assert {r["state"] for r in queue.snapshot()["models"]} == {"available"}
    assert not fake.requests


@pytest.mark.parametrize("name", MODELS[3:])
async def test_expanded_download_catalog(fake, name):
    queue = Downloads(fake.provider)
    assert queue.enqueue(name)["state"] == "queued"
    await finish(queue)
    assert fake.requests == [name]
    assert (
        next(row for row in queue.snapshot()["models"] if row["name"] == name)["state"]
        == "installed"
    )
