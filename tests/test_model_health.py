"""Model discovery and health checks use only simulated local and hosted responses."""

import asyncio
import json
from functools import partial
from unittest.mock import AsyncMock

import httpx
import pytest

from mate.domain import Member, Problem
from mate.providers import Providers
from mate.store import Store

pytestmark = pytest.mark.asyncio
MODEL = "test:4b"
SIBLING = "test:7b"


def catalog(hub, key="ollama"):
    return next(p for p in hub.catalog() if p["id"] == key)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr("mate.providers.executable", lambda *_: None)
    tags = [{"name": MODEL, "digest": "a" * 64}, {"name": SIBLING, "digest": "b" * 64}]
    replies = []

    def send(request):
        assert request.url.host == "127.0.0.1"
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": tags})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={})
        assert request.url.path == "/api/chat"
        value = replies.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            return httpx.Response(value, json={"error": "sensitive details"})
        return httpx.Response(200, json={"done": True, "message": {"content": value}})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(send)),
    )
    db = Store(tmp_path / "health.db")

    async def restart():
        hub = Providers(db, tmp_path, "http://127.0.0.1:1234", tmp_path)
        await hub.discover("ollama")
        return hub

    return restart, tags, replies


async def test_success_specific_to_model_and_digest(setup):
    restart, tags, replies = setup
    hub = await restart()
    assert hub.needs_probe(MODEL)
    assert not hub.needs_probe("unknown")
    replies.append("private reply")
    assert await hub.probe_local(MODEL)
    assert not hub.needs_probe(MODEL)
    assert hub.needs_probe(SIBLING)
    hub = await restart()
    assert catalog(hub)["verified_models"] == [MODEL]
    assert not catalog(hub, "copilot_local")["verified_models"]
    raw = hub.store.setting("model-health/ollama/v1")
    assert b"private" not in raw
    tags[0]["digest"] = "c" * 64
    await hub.discover("ollama")
    assert hub.needs_probe(MODEL)
    assert not catalog(hub)["verified_models"]


async def test_two_failures_hide_only_bad_model_then_manual_test_recovers(setup):
    restart, _tags, replies = setup
    hub = await restart()
    replies.extend(["", ""])
    assert not await hub.probe_local(MODEL)
    assert not replies
    hub = await restart()
    assert hub.models["ollama"] == [MODEL, SIBLING]
    assert catalog(hub)["models"] == [SIBLING]
    assert catalog(hub)["unavailable_models"] == [MODEL]
    assert not hub.needs_probe(MODEL)
    replies.append("OK")
    await hub.call(Member(provider="ollama", model=MODEL), "Manual retest", short=True)
    hub = await restart()
    assert catalog(hub)["models"] == [MODEL, SIBLING]
    assert not hub.unavailable["ollama"]
    assert catalog(hub)["verified_models"] == [MODEL]


async def test_failed_digest_can_be_replaced(setup):
    restart, tags, replies = setup
    hub = await restart()
    replies.extend([400, 400])
    assert not await hub.probe_local(MODEL)
    assert MODEL in hub.unavailable["ollama"]
    tags[0]["digest"] = "d" * 64
    hub = await restart()
    assert hub.needs_probe(MODEL)
    assert MODEL in catalog(hub)["models"]


async def test_confirmed_failure_replaces_earlier_success(setup):
    restart, _, replies = setup
    hub = await restart()
    replies.extend(["OK", 400, 400])
    assert await hub.probe_local(MODEL)
    assert not await hub.probe_local(MODEL)
    after = catalog(await restart())
    assert after["unavailable_models"] == [MODEL]
    assert not after["verified_models"]


@pytest.mark.parametrize(
    "error", [httpx.ReadTimeout("private"), httpx.ConnectError("private"), 503, 429]
)
async def test_outage_never_persists_model_failure(setup, error):
    restart, _, replies = setup
    hub = await restart()
    replies.extend([error, error])
    assert not await hub.probe_local(MODEL)
    assert hub.needs_probe(MODEL)
    assert not hub.unavailable["ollama"]
    assert (await restart()).needs_probe(MODEL)


async def test_probe_retries_then_succeeds_and_coalesces(setup, monkeypatch):
    restart, _, _ = setup
    hub = await restart()
    calls = []

    async def call(member, task, *, short):
        assert member == Member(provider="ollama", model=MODEL)
        assert task == "Reply with OK." and short
        calls.append(member)
        await asyncio.sleep(0)
        if len(calls) == 1:
            raise Problem("invalid")
        return "OK"

    monkeypatch.setattr(hub, "call", call)
    assert all(await asyncio.gather(hub.probe_local(MODEL), hub.probe_local(MODEL)))
    assert len(calls) == 2
    assert not (await restart()).needs_probe(MODEL)


async def test_obsolete_result_never_verifies_new_digest(setup, monkeypatch):
    restart, tags, _ = setup
    hub = await restart()

    async def changed(*args, **kwargs):
        tags[0]["digest"] = "d" * 64
        await hub.discover("ollama")
        return "OK"

    monkeypatch.setattr(hub, "local", changed)
    assert not await hub.probe_local(MODEL)
    assert hub.needs_probe(MODEL)
    assert (await restart()).needs_probe(MODEL)


async def test_missing_digest_and_malformed_health_safe(setup):
    restart, tags, replies = setup
    hub = await restart()
    hub.store.save("model-health/ollama/v1", b"{")
    del tags[0]["digest"]
    hub = await restart()
    replies.append("OK")
    assert await hub.probe_local(MODEL)
    assert not hub.needs_probe(MODEL)
    assert (await restart()).needs_probe(MODEL)


async def test_hosted_verification_does_not_cover_other_models(setup, monkeypatch):
    restart, _, _ = setup
    hub = await restart()
    monkeypatch.setattr(hub, "key", lambda _: "mock")
    monkeypatch.setattr(hub, "online", AsyncMock(return_value="private"))
    key = "deepseek"
    m = Member(provider=key, model=hub.models[key][0])
    await hub.call(m, "Sample")
    assert catalog(hub, key)["verified_models"] == [m.model]
    assert not catalog(hub, "zai")["verified_models"]
    assert not catalog(hub, "codex")["native"]
    assert not catalog(hub)["verified_models"]
    assert "private" not in json.dumps(hub.catalog())
