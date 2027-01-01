"""Hosted GLM and DeepSeek use explicit, separate credentials and text-only replies."""

import sys

import httpx
import pytest

from mate.domain import Member, Problem
from mate.providers import Providers
from mate.store import Store

CASES = [
    (
        "zai",
        "ZAI_API_KEY",
        "https://api.z.ai/api/paas/v4/chat/completions",
        ["glm-5.3-flash", "glm-5.4", "glm-5.3", "glm-4.7"],
    ),
    (
        "deepseek",
        "DEEPSEEK_API_KEY",
        "https://api.deepseek.com/chat/completions",
        ["deepseek-flash", "deepseek-v4-pro"],
    ),
]


@pytest.fixture(params=CASES, ids=["zai", "deepseek"])
def hosted(request, tmp_path, monkeypatch):
    name, env, endpoint, models = request.param
    monkeypatch.setattr("mate.providers.executable", lambda *_: None)
    for _, key, _, _ in CASES:
        monkeypatch.delenv(key, raising=False)
    hub = Providers(
        Store(tmp_path / "db"), tmp_path, "http://127.0.0.1:11434", tmp_path
    )
    return hub, Member(provider=name, model=models[0]), env, endpoint, models


@pytest.mark.asyncio
async def test_hosted_catalog_and_chat(hosted, monkeypatch):
    hub, member, env, endpoint, models = hosted
    key = member.provider
    entries = {p["id"]: p for p in hub.catalog()}
    assert key in entries
    entry = entries[key]
    assert entry["api"] and not entry["local"] and not entry["native"]
    assert not entry["usable"] and entry["state"] == "Add key"
    assert entry["efforts"] == ["default"]
    assert all(model in entry["models"] for model in models)
    with pytest.raises(Problem, match="API key"):
        hub.check(member)
    monkeypatch.setenv(env, "only-for-" + key)
    with pytest.raises(Problem, match="effort"):
        hub.check(member.model_copy(update={"effort": "xhigh"}))

    async def post(self, url, *, headers, json):
        assert url == endpoint
        assert headers["Authorization"] == "Bearer only-for-" + key
        assert json["model"] == models[0]
        assert json["messages"] == [{"role": "user", "content": "public example"}]
        assert json["max_tokens"] > 0
        assert "reasoning_effort" not in json
        assert "tools" not in json and not json.get("stream")
        message = {"content": "final", "reasoning_content": "private scratch"}
        return httpx.Response(
            200, json={"choices": [{"message": message, "finish_reason": "stop"}]}
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert await hub.call(member, "public example") == "final"
    assert hub.states[key] == "Verified"
    assert "only-for-" not in str(hub.catalog())


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["low", "high", "max"])
async def test_hosted_model_efforts(hosted, monkeypatch, effort):
    hub, member, env, endpoint, models = hosted
    monkeypatch.setenv(env, "mock")
    entry = next(p for p in hub.catalog() if p["id"] == member.provider)
    sent = []

    async def post(self, url, **kw):
        assert url == endpoint
        sent.append(kw["json"]["reasoning_effort"])
        part = {"message": {"content": "done"}, "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [part]})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    for name in [*models, "custom"]:
        m = member.model_copy(update={"model": name, "effort": effort})
        if name in {"glm-4.7", "custom"}:
            assert name not in entry["levels"]
            with pytest.raises(Problem, match="effort"):
                hub.check(m)
        else:
            assert entry["levels"][name] == ["default", "low", "high", "max"]
            assert await hub.call(m, "example") == "done"
            assert sent.pop() == effort


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_hosted_saved_key_precedence_and_clear(hosted, monkeypatch):
    hub, member, env, _, _ = hosted
    name = member.provider
    monkeypatch.setenv(env, "test-environment-value")
    hub.set_key(name, "test-saved-value")
    assert b"test-saved-value" not in hub.store.setting("key/" + name)
    assert hub.key(name) == "test-saved-value"
    hub.set_key(name, "")
    assert hub.key(name) == "test-environment-value"


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["length", "content_filter", "tool_calls", None])
async def test_reject_partial_answer(hosted, monkeypatch, reason):
    hub, member, env, _, _ = hosted
    monkeypatch.setenv(env, "test-environment-value")

    async def post(self, url, **kwargs):
        part = {"message": {"content": "partial output"}, "finish_reason": reason}
        return httpx.Response(200, json={"choices": [part]})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(Problem, match="incomplete|output limit") as exc:
        await hub.call(member, "example")
    assert "partial output" not in str(exc.value)
    assert member.provider not in hub.states


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 429])
async def test_provider_errors_are_redacted(hosted, monkeypatch, status):
    hub, member, env, _, _ = hosted
    monkeypatch.setenv(env, "test-environment-value")

    async def post(self, url, **kwargs):
        return httpx.Response(
            status, headers={"Retry-After": "45"}, text="sensitive error details"
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(Problem, match="HTTP 401|usage limit") as exc:
        await hub.call(member, "example")
    assert "sensitive" not in str(exc.value)
    assert "test-environment-value" not in str(exc.value)
    assert (member.provider in hub.cooldowns) == (status == 429)
    if status == 401:
        entry = next(p for p in hub.catalog() if p["id"] == member.provider)
        assert not entry["usable"] and entry["state"] == "Key rejected"
        assert not entry["verified_models"]
