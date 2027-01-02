"""A saved step, score or browser headline is never a complete verification."""

import json
from pathlib import Path

import pytest

from mate import verification

SOURCE_OK = ("PASSED", None)


def test_field_kit_report_needs_every_recorded_viewport():
    fixture = (
        Path(__file__).resolve().parents[1] / "docs/examples/field-kit-report.json"
    )
    report = json.loads(fixture.read_text(encoding="utf-8"))

    def verdict(runtime):
        return verification.original(
            report["mode"],
            runtime,
            report["source_checks"],
            report["matches_review"],
            report.get("public_checks"),
        )

    runtime = report["runtime"]
    assert verdict(runtime) == report["verification"]
    assert report["verification"]["status"] == "PASSED"
    # Keep the positive headline and step text, but omit the narrow viewport.
    incomplete = {**runtime, "widths": runtime["widths"].copy()}
    incomplete["widths"].remove(320)
    result = verdict(incomplete)
    assert result["status"] == "UNVERIFIED"
    assert result["checks"] == {"source": "PASSED", "browser": "UNVERIFIED"}
    assert result["missing"] == ["browser"]


def rendered():
    return {
        "status": "passed",
        "widths": [1280, 390, 320],
        "checks": [
            "Rendered without overflow at 1280px",
            "Rendered without overflow at 390px",
            "Rendered without overflow at 320px",
            "No uncaught JavaScript errors observed",
        ],
        "issues": [],
    }


@pytest.mark.parametrize(
    "browser",
    [
        None,
        {},
        {"status": "passed"},
        {**rendered(), "status": "partial"},
        {**rendered(), "status": "unavailable"},
        {**rendered(), "status": "unexpected"},
        {**rendered(), "checks": []},
        {**rendered(), "widths": [1280]},
        {**rendered(), "issues": ["Inconsistent evidence"]},
        {"status": "failed", "issues": ["Launch isolated browser did not complete."]},
    ],
)
def test_missing_or_incomplete_browser_evidence_is_unverified(browser):
    result = verification.assess("build", browser, source=SOURCE_OK)
    assert result["status"] == "UNVERIFIED"
    assert result["missing"] == ["browser"]
    assert result["reasons"]


@pytest.mark.parametrize("source", [None, ("SKIPPED", "Not run"), ("UNKNOWN", None)])
def test_complete_browser_cannot_replace_missing_or_invalid_source_evidence(source):
    verdict = verification.assess("build", rendered(), source=source)
    assert verdict["status"] == "UNVERIFIED"
    assert verdict["missing"] == ["source"]
    assert verdict["checks"] == {"source": "UNVERIFIED", "browser": "PASSED"}
    assert verdict["reasons"]


def test_every_required_browser_step_is_indispensable():
    browser = rendered()
    for step in browser["checks"]:
        incomplete = {**browser, "checks": [s for s in browser["checks"] if s != step]}
        assert (
            verification.assess("build", incomplete, source=SOURCE_OK)["status"]
            == "UNVERIFIED"
        )


def test_only_a_complete_set_of_required_checks_passes():
    browser = rendered()
    assert verification.assess("build", browser, source=SOURCE_OK)["status"] == "PASSED"
    assert (
        verification.assess("app", browser, source=SOURCE_OK)["status"] == "UNVERIFIED"
    )
    browser["checks"].extend(
        [
            "Created one SQLite record",
            "Reloaded the stored record",
            "Cancelled an edit without writing",
            "Updated the same SQLite record",
            "Deleted and reloaded the empty list",
        ]
    )
    assert verification.assess("app", browser, source=SOURCE_OK)["status"] == "PASSED"
    browser["checks"].pop()
    assert (
        verification.assess("app", browser, source=SOURCE_OK)["status"] == "UNVERIFIED"
    )


def test_failed_browser_step_and_unrun_sql_are_both_visible():
    browser = {**rendered(), "status": "failed", "issues": ["Blank page."]}
    result = verification.assess("custom", browser)
    assert result["status"] == "FAILED"
    assert result["checks"]["browser"] == "FAILED"
    assert result["checks"]["sql"] == "UNVERIFIED"
    assert verification.SQL_REASON in result["reasons"]


def test_absent_source_and_empty_backend_results_never_count_as_passes():
    browser = {**rendered(), "isolated": True}
    result = verification.retest("custom", browser, backend_checks=[])
    assert result["status"] == "UNVERIFIED"
    # Rendering alone gives no evidence of records surviving a server restart.
    assert result["verification"]["missing"] == ["source", "browser", "backend", "sql"]
    assert verification.SQL_REASON in result["verification"]["reasons"]


def test_studio_record_flow_needs_a_verified_restart():
    browser = rendered()
    browser["checks"].extend(
        [
            "Created one SQLite record",
            "Reloaded the stored record",
            "Cancelled an edit without writing",
            "Updated the same SQLite record",
            "Found a record by partial title and cleared the search",
            "Deleted one record and reloaded the other unchanged",
        ]
    )
    assert (
        verification.assess("app", browser, source=SOURCE_OK)["status"] == "UNVERIFIED"
    )
    browser["checks"].append(
        "Restarted the test server and verified the edit and deletion via the API"
    )
    assert verification.assess("app", browser, source=SOURCE_OK)["status"] == "PASSED"


def test_saved_page_only_and_static_only_cannot_certify_an_app():
    for mode in ("custom", "code"):
        result = verification.original(mode, rendered(), ["File paths and size"])
        assert result["status"] == "UNVERIFIED"
        assert result["missing"]


def test_saved_build_needs_source_checks_and_no_file_mismatch():
    checks = ["File paths and size", "HTML structure"]
    assert verification.original("build", rendered(), [])["status"] == "UNVERIFIED"
    result = verification.original("build", rendered(), checks)
    assert result["status"] == "PASSED"
    result = verification.original("build", rendered(), checks, matches_review=False)
    assert result["status"] == "UNVERIFIED"
    assert "files" in result["missing"]
