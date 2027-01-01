import pytest

from mate import codecheck, isolated


@pytest.mark.asyncio
async def test_missing_docker_is_unverified_even_when_source_looks_correct(monkeypatch):
    monkeypatch.setattr(isolated.shutil, "which", lambda _: None)
    result = await codecheck.check(
        {"prepare": "def normalize(data): return data"},
        "prepare",
        [{"data": [], "expected": []}],
    )
    assert result.status == "unverified"
    assert result.count == 0


@pytest.mark.asyncio
async def test_no_automatic_pass_without_checks():
    assert (await codecheck.check({}, "prepare", [])).status == "unverified"


@pytest.mark.asyncio
async def test_real_guest_enforces_contract_and_reports_actual_results():
    try:
        await isolated.Runner().preflight()
    except isolated.Unavailable:
        pytest.skip("Offline Docker image unavailable")
    files = {
        "prepare": "def normalize(data): return sorted(data)",
        "report": "def solve(data): return normalize(data)[0]",
    }
    assert (
        await codecheck.check(files, "report", [{"data": [3, 2], "expected": 2}])
    ).status == "passed"
    actual = await codecheck.check(files, "report", [{"data": [3, 2], "expected": 4}])
    assert actual.status == "failed" and "expected 4 got 2" in actual.reason
    files["report"] += "\ndef normalize(data): return data"
    assert (
        await codecheck.check(files, "report", [{"data": [3, 2], "expected": 3}])
    ).status == "failed"
