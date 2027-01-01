import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote

import pytest

from mate import signin
from mate.domain import Problem

BASE = "https://claude.ai/oauth/authorize?code=true&response_type=code&redirect_uri="
CLAUDE = BASE + quote("http://localhost:51234/callback", safe="")
DEVICE = (
    b"To authenticate, visit https://github.com/login/device and enter code ABCD-1234\n"
)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    providers = SimpleNamespace(
        states={"claude": "Sign in", "copilot": "Sign in"},
        binaries={"claude": "claude.exe", "copilot": "copilot.exe"},
        work=tmp_path,
        discover=AsyncMock(),
        call=AsyncMock(return_value="OK"),
    )
    spawn = AsyncMock()
    monkeypatch.setattr(signin.asyncio, "create_subprocess_exec", spawn)

    return signin.SignIns(providers), providers, spawn


class FakeProcess:
    def __init__(self, *chunks, exit_code=0):
        self.kill = Mock()
        self.returncode = None
        self.exit_code = exit_code
        self.stream = asyncio.Queue()
        self.stdout = self
        for chunk in chunks:
            self.stream.put_nowait(chunk)

    async def read(self, size):
        return await self.stream.get()

    async def wait(self):
        self.returncode = self.exit_code
        return self.exit_code


@pytest.mark.asyncio
async def test_device_stream(fixture):
    manager, hub, spawn = fixture
    proc = FakeProcess(
        DEVICE[:32], DEVICE[32:55], DEVICE[55:65], DEVICE[65:], b"no-sensitive-data\n"
    )
    spawn.return_value = proc
    assert (await manager.start("copilot"))["state"] == "starting"
    await asyncio.sleep(0)
    view = await manager.start("copilot")
    assert view["state"] == "waiting" and view["code"] == "ABCD-1234"
    assert view["url"] == signin.DEVICE and view["expires_at"] > 0
    assert "no-sensitive-data" not in str(view)
    assert spawn.await_count == 1
    assert spawn.await_args.args == ("copilot.exe", "login", "--device-code")
    proc.stream.put_nowait(b"")
    await manager._tasks["copilot"]
    assert manager.snapshot("copilot")["state"] == "verified"
    assert not manager.snapshot("copilot")["code"]
    hub.discover.assert_awaited_once_with("copilot")
    assert hub.call.await_args.args[0].model == "auto"


@pytest.mark.asyncio
async def test_claude_flow(fixture):
    manager, hub, spawn = fixture
    proc = FakeProcess((CLAUDE + "\n").encode())
    spawn.return_value = proc
    await manager.start("claude")
    await asyncio.sleep(0)
    assert manager.snapshot("claude")["url"] == CLAUDE
    assert spawn.await_args.args == ("claude.exe", "auth", "login", "--claudeai")
    hub.states["claude"] = "Signed in"
    proc.stream.put_nowait(b"")
    await manager._tasks["claude"]
    assert manager.snapshot("claude")["state"] == "verified"
    assert not manager.snapshot("claude")["url"]
    assert hub.call.await_args.args[0].model == "sonnet"


@pytest.mark.parametrize(
    "url",
    [
        CLAUDE.replace("claude.ai", "claude.ai.evil.test"),
        CLAUDE.replace("claude.ai", "user@claude.ai"),
        CLAUDE.replace("localhost", "example.org"),
        CLAUDE.replace("https://", "http://"),
        CLAUDE + "&access_token=secret",
        CLAUDE + "&redirect_uri=http://other",
        CLAUDE + "#fragment",
        CLAUDE.replace("code=true", "code=secret"),
        "https://github.com/login/device",
    ],
)
def test_deny_untrusted_url(url):
    assert not signin._claude_url(url)


@pytest.mark.asyncio
async def test_cancel_busy_and_retry(fixture):
    manager, hub, spawn = fixture
    spawn.return_value = FakeProcess(DEVICE)
    await manager.start("copilot")
    await asyncio.sleep(0)
    view = await manager.cancel("copilot")
    assert view["state"] == "cancelled" and not view["code"]
    spawn.return_value.kill.assert_called_once_with()
    spawn.return_value = FakeProcess(DEVICE, b"secret expired", b"", exit_code=1)
    await manager.start("copilot")
    await manager._tasks["copilot"]
    view = manager.snapshot("copilot")
    assert view["state"] == "failed" and not view["code"]
    assert "expired" in view["message"] and "secret" not in str(view)
    hub.call.assert_not_called()
    await manager.shutdown()
    assert manager.snapshot("copilot")["state"] == "idle"


@pytest.mark.asyncio
async def test_no_reply_no_verification(fixture):
    manager, hub, spawn = fixture
    spawn.return_value = FakeProcess(DEVICE, b"")
    hub.call.side_effect = Problem("secret")
    await manager.start("copilot")
    await manager._tasks["copilot"]
    view = manager.snapshot("copilot")
    assert view["state"] == "failed" and "secret" not in str(view)


@pytest.mark.asyncio
async def test_timeout(fixture, monkeypatch):
    manager, hub, spawn = fixture
    monkeypatch.setattr(signin, "LIFETIME", 0.01)
    spawn.return_value = FakeProcess(DEVICE)
    await manager.start("copilot")
    await manager._tasks["copilot"]
    assert manager.snapshot("copilot")["state"] == "failed"
    spawn.return_value.kill.assert_called_once_with()
    hub.call.assert_not_called()


@pytest.mark.asyncio
async def test_only_known_clients(fixture):
    manager, hub, spawn = fixture
    with pytest.raises(Problem):
        await manager.start("unknown")
    hub.binaries["claude"] = None
    with pytest.raises(Problem):
        await manager.start("claude")
    spawn.assert_not_called()
