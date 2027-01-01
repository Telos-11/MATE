import json
import os
from functools import partial
from pathlib import Path

import httpx
import pytest

from mate import providers
from mate.domain import Member, Problem
from mate.store import Store


@pytest.fixture
def hub(tmp_path):
    h = providers.Providers(
        Store(tmp_path / "state"), tmp_path, "http://127.0.0.1:12345", tmp_path
    )
    h.models["ollama"] = ["qwen2.5:1.5b", "auto", "foo:cloud"]
    for key in providers.LOCAL_CLIENTS.values():
        h.binaries[key] = key + ".exe"
        h.states[key] = "Sign in"
    return h


def mock_ollama(monkeypatch, chunks, *, thinking=False):
    calls = []

    async def stream():
        for chunk in chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def reply(request):
        calls.append(request)
        if request.url.path == "/api/show":
            capabilities = ["thinking"] if thinking else ["completion"]
            return httpx.Response(200, json={"capabilities": capabilities})
        return httpx.Response(
            200,
            headers={"Content-Type": "application/x-ndjson"},
            content=stream(),
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(reply)),
    )
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "thinking,short,limit",
    [(False, True, 192), (True, True, 1536), (True, False, 4096)],
)
async def test_direct_reasoning_model_has_room_for_an_answer(
    hub, monkeypatch, thinking, short, limit
):
    # Transport boundaries can split a line or combine several events.
    calls = mock_ollama(
        monkeypatch,
        [
            b'{"done":false,"message":{"thinking":"hidden"}}\n{"done":false,',
            b'"message":{"content":"fin"}}\n{"done":false,"message":{"content":"al"}}\n',
            b'{"done":true,"done_reason":"stop","message":{"content":""}}\n',
        ],
        thinking=thinking,
    )
    member = Member(provider="ollama", model=hub.models["ollama"][0])
    assert await hub.call(member, "example", short=short) == "final"
    assert [(r.method, str(r.url)) for r in calls] == [
        ("POST", hub.url + "/api/show"),
        ("POST", hub.url + "/api/chat"),
    ]
    assert json.loads(calls[0].content)["model"] == member.model
    payload = json.loads(calls[1].content)
    assert payload["model"] == member.model and payload["stream"] is True
    assert payload["options"]["num_predict"] == limit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ending,error",
    [
        ([], "incomplete"),
        (
            [b'{"done":true,"done_reason":"length","message":{"content":""}}\n'],
            "output limit",
        ),
        ([httpx.ReadTimeout("private details")], "timed out"),
    ],
    ids=["missing-done", "output-limit", "read-timeout"],
)
async def test_direct_model_rejects_interrupted_answers(
    hub, monkeypatch, ending, error
):
    calls = mock_ollama(
        monkeypatch,
        [b'{"done":false,"message":{"content":"partial"}}\n', *ending],
    )
    member = Member(provider="ollama", model=hub.models["ollama"][0])
    with pytest.raises(Problem, match=error) as exc:
        await hub.call(member, "example", short=False)
    assert "sign-in" not in str(exc.value).lower()
    assert "private details" not in str(exc.value)
    assert "partial" not in str(exc.value)
    assert hub.states.get("ollama") != "Verified"
    assert len(calls) == 2


@pytest.mark.parametrize("key", providers.LOCAL_CLIENTS)
@pytest.mark.asyncio
async def test_local_invocation_no_account_or_shared_profile(hub, key, monkeypatch):
    tool = providers.LOCAL_CLIENTS[key]
    model = "qwen2.5:1.5b"
    member = Member(provider=key, model=model)
    for k in (
        "COPILOT_PROVIDERS_CONFIG",
        "GH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.setenv(k, "sensitive")

    async def show(self, url, **kw):
        assert url == hub.url + "/api/show" and kw["json"]["model"] == model
        return httpx.Response(200, json={}, request=httpx.Request("POST", url))

    folders = []

    async def run(args, cwd, data, seconds, *, env):
        folders.append(Path(cwd))
        assert os.path.isdir(cwd) and data == "private prompt"
        assert "private prompt" not in str(args) and "sensitive" not in str(env)
        assert args[0] == tool + ".exe" and args[args.index("--model") + 1] == model
        assert env["USERPROFILE"] == cwd
        if tool == "claude":
            assert env["ANTHROPIC_BASE_URL"] == hub.url
            assert env["CLAUDE_CONFIG_DIR"] == cwd
            assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
            assert args[args.index("--tools") + 1] == ""
            return 0, '{"result":"ok"}', ""
        assert env["COPILOT_OFFLINE"] == "true" and env["COPILOT_MODEL"] == model
        assert env["COPILOT_PROVIDER_BASE_URL"] == hub.url + "/v1"
        assert env["COPILOT_HOME"] == cwd and "-p" not in args
        assert "--disable-client-telemetry" in args and "mate_no_tools" in args
        return 0, "ok", ""

    monkeypatch.setattr(providers, "process", run)
    monkeypatch.setattr(httpx.AsyncClient, "post", show)
    assert hub.gates[key] is hub.gates["ollama"]
    assert await hub.call(member, "private prompt") == "ok"
    assert not folders[0].exists()
    by_id = {p["id"]: p for p in hub.catalog()}
    assert by_id[tool]["state"] == "Sign in"
    assert by_id[key]["local"] and by_id[key]["state"] == "Verified"
    assert not by_id[key]["native"] and not by_id[key]["login"]


@pytest.mark.parametrize("key", providers.LOCAL_CLIENTS)
@pytest.mark.asyncio
async def test_refuse_remote_and_account_fallback(hub, key, monkeypatch):
    async def remote(self, url, **kw):
        return httpx.Response(
            200, json={"remote_model": "external"}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", remote)
    member = Member(provider=key, model="qwen2.5:1.5b")
    with pytest.raises(Problem, match="Only local"):
        await hub.call(member, "sample")
    with pytest.raises(Problem, match="local Ollama address"):
        providers.local_command(
            "cli", member, "sample", "https://example.org", str(hub.work), False
        )
    for name in ("auto", "foo:cloud", "missing"):
        with pytest.raises(Problem, match="unavailable"):
            hub.check(Member(provider=key, model=name))
    hub.binaries[providers.LOCAL_CLIENTS[key]] = None
    with pytest.raises(Problem, match="Install"):
        hub.check(member)
