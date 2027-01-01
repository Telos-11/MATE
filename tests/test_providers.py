import os
import sys
import time
from functools import partial

import httpx
import pytest

from mate.domain import Member, Problem
from mate.providers import Providers, cli_args, cli_output, environment, process
from mate.store import Store


@pytest.fixture
def hub(tmp_path):
    return Providers(
        Store(tmp_path / "db"), tmp_path, "http://127.0.0.1:11434", tmp_path
    )


@pytest.mark.parametrize("provider", ["codex", "agy", "claude", "copilot"])
def test_cli_permissions(provider):
    m = Member(provider=provider, model="demo", effort="high")
    for write in [False, True]:
        if provider == "codex" and write:
            with pytest.raises(Problem, match="coordinates"):
                cli_args("program", m, "sample", write)
            continue
        args, stdin = cli_args("program", m, "data with spaces & pipes |", write)
        assert "data with spaces & pipes |" in stdin
        assert not any("data with spaces" in a for a in args)
        assert not set(args) & {
            "--dangerously-skip-permissions",
            "--allow-all-tools",
            "--yolo",
            "--dangerously-bypass-approvals-and-sandbox",
        }
        if provider == "codex":
            assert "read-only" in args and "features.shell_tool=false" in args
        if provider == "agy":
            assert ("accept-edits" if write else "plan") in args
            assert ("--sandbox" in args) == write
        if provider == "claude":
            assert "--restricted" in args
            assert ("acceptEdits" if write else "dontAsk") in args
        if provider == "copilot":
            assert ("--allow-tool" in args) == write


def test_tool_output():
    assert (
        cli_output(
            "agy",
            '{"event":"progress"}\n{"event":"result","result":{"status":"SUCCESS","response":"hello"}}',
        )
        == "hello"
    )
    assert cli_output("claude", '{"is_error":false,"result":"hello"}') == "hello"
    with pytest.raises(Problem):
        cli_output("claude", '{"is_error":true}')
    with pytest.raises(Problem):
        cli_output("agy", '{"event":"result","result":{"status":"ERROR"}}')


@pytest.mark.asyncio
async def test_subprocess_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-value-for-test")
    assert "OPENAI_API_KEY" not in environment()
    code, out, _ = await process(
        [sys.executable, "-c", "import sys;print(sys.stdin.read())"], tmp_path, "test"
    )
    assert (code, out) == (0, "test")
    with pytest.raises(TimeoutError):
        await process(
            [sys.executable, "-c", "import time;time.sleep(5)"], tmp_path, seconds=0.1
        )


@pytest.mark.skipif(os.name != "nt", reason="DPAPI")
def test_store_and_clear(hub, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    value = "fake-key-test-credentials"
    hub.set_key("openai", value)
    assert value.encode() not in hub.store.setting("key/openai")
    assert value not in str(hub.catalog())
    assert hub.key("openai") == value
    hub.set_key("openai", "")
    with pytest.raises(Problem):
        hub.key("openai")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "host", "response"),
    [
        (
            "openai",
            "api.openai.com",
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "ok"}],
                    }
                ],
            },
        ),
        (
            "anthropic",
            "api.anthropic.com",
            {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]},
        ),
        (
            "gemini",
            "generativelanguage.googleapis.com",
            {
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [{"thought": True, "text": "omit"}, {"text": "ok"}]
                        },
                    }
                ]
            },
        ),
        ("ollama", "127.0.0.1", {"done": True, "message": {"content": "ok"}}),
    ],
)
async def test_http_adapters(hub, monkeypatch, provider, host, response):
    def reply(request):
        assert request.method == "POST"
        assert request.url.host == host
        assert "fake-token" not in str(request.url)
        if provider != "ollama":
            assert any("fake-token" in value for value in request.headers.values())
        if request.url.path == "/api/show":
            return httpx.Response(200, json={})
        return httpx.Response(200, json=response)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(reply)),
    )
    monkeypatch.setattr(hub, "key", lambda p: "fake-token")
    hub.models[provider] = ["model"]
    assert await hub.call(Member(provider=provider, model="model"), "hello") == "ok"
    assert hub.states[provider] == "Verified"


@pytest.mark.asyncio
async def test_reject_remote_ollama(hub, monkeypatch):
    async def post(self, url, **kw):
        assert url.endswith("/api/show")
        return httpx.Response(
            200,
            json={"remote_host": "https://example.invalid"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    hub.models["ollama"] = ["model"]
    with pytest.raises(Problem, match="local Ollama"):
        await hub.call(Member(provider="ollama", model="model"), "private")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,when", [(402, ""), (429, "7260"), (429, "date"), (403, "unknown")]
)
async def test_credit_errors_honor_provider_time_without_body_leaks(
    hub, monkeypatch, status, when
):
    from email.utils import formatdate

    from mate.domain import RateLimited

    expected = 7260 if when in {"date", "7260"} else 3600
    raw = formatdate(time.time() + expected, usegmt=True) if when == "date" else when

    async def post(self, url, **kwargs):
        return httpx.Response(
            status, headers={"retry-after": raw}, text="sensitive insufficient_quota"
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(hub, "key", lambda _: "synthetic")
    with pytest.raises(RateLimited) as exc:
        await hub.call(Member(provider="openai", model="example"), "test")
    assert "sensitive" not in str(exc.value)
    assert expected - 3 < exc.value.until - time.time() <= expected


@pytest.mark.asyncio
async def test_rate_limit(hub, monkeypatch):
    async def post(self, url, **kw):
        return httpx.Response(
            429, headers={"retry-after": "90"}, text="do not echo this"
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(hub, "key", lambda p: "fake-token")
    m = Member(provider="openai", model="test")
    with pytest.raises(Problem, match="usage limit") as exc:
        await hub.call(m, "hello")
    assert "echo" not in str(exc.value)
    assert 87 < hub.cooldowns["openai"] - time.time() <= 90
    with pytest.raises(Problem, match="cooling down"):
        hub.check(m)
