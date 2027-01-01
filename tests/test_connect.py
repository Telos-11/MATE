from unittest.mock import Mock

import connect_accounts as helper


def test_github_retests_stale_state(monkeypatch):
    client = Mock()
    client.post.return_value.is_success = True
    login = Mock()
    monkeypatch.setattr(helper.subprocess, "call", login)
    assert helper.connect(client, "copilot", {"copilot": {"state": "Sign in"}}, True)
    client.post.assert_called_once_with(
        "/api/test", json={"provider": "copilot", "model": "auto"}
    )
    login.assert_not_called()


def test_no_sign_in_for_missing_tool(monkeypatch):
    client = Mock()
    assert not helper.connect(client, "claude", {"claude": {"state": "Not installed"}})
    client.post.assert_not_called()


def test_claude_verify_after_login(monkeypatch):
    client = Mock()
    client.post.return_value.is_success = True
    monkeypatch.setattr(helper, "executable", lambda k, t: "client")
    monkeypatch.setattr(
        helper, "discover", lambda c: {"claude": {"state": "Signed in"}}
    )
    login = Mock(return_value=0)
    monkeypatch.setattr(helper.subprocess, "call", login)
    assert helper.connect(client, "claude", {"claude": {"state": "Sign in"}})
    assert login.call_args.args[0] == ["client", "auth", "login", "--claudeai"]
    client.post.assert_called_once_with(
        "/api/test", json={"provider": "claude", "model": "sonnet"}
    )


def test_github_device_flow_requires_live_reply(monkeypatch):
    client = Mock()
    client.post.return_value.is_success = False
    client.get.return_value.json.return_value = {
        "providers": [{"id": "copilot", "state": "Sign in"}]
    }
    client.post.return_value.json.return_value = {"error": "Not authorized"}
    monkeypatch.setattr(helper, "executable", lambda k, t: "client")
    monkeypatch.setattr(helper, "discover", lambda c: {"copilot": {"state": "Sign in"}})
    monkeypatch.setattr(helper.time, "sleep", lambda _: None)
    login = Mock(return_value=0)
    monkeypatch.setattr(helper.subprocess, "call", login)
    assert not helper.connect(client, "copilot", {"copilot": {"state": "Sign in"}})
    assert login.call_args.args[0] == ["client", "login", "--device-code"]
    assert client.post.call_count == 2


def test_require_every_provider_and_deliverable():
    from team_trial import TEAM, all_contributed

    assert {m.provider for m in TEAM} == {"codex", "claude", "copilot", "ollama", "agy"}
    turn = {
        "state": "done",
        "files": ["app.py"],
        "steps": [{"member": i, "state": "done"} for i in [0, 1, 2, 3, 4, 0]],
    }
    assert all_contributed(turn)
    turn["steps"][3]["state"] = "failed"
    assert not all_contributed(turn)
    turn["steps"][3]["state"] = "done"
    turn["files"] = []
    assert not all_contributed(turn)
