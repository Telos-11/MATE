"""Derive desktop verdicts from evidence. Never run code or change a saved review."""

import asyncio
import hashlib

from . import artifact, browsercheck, isolated, sql_runner, workflow
from .domain import BadOutput

PASSED = "PASSED"
FAILED = "FAILED"
UNVERIFIED = "UNVERIFIED"
SQL_REASON = (
    "No isolated SQL result was recorded. Select Test in Docker to verify the schema."
)

# Decide coverage before looking at which checks returned evidence.
_REQUIRED = {
    "build": ("source", "browser"),
    "app": ("source", "browser"),
    "custom": ("source", "browser", "backend", "sql"),
    "code": ("source", "runtime"),
}


def _browser(mode, evidence):
    if not isinstance(evidence, dict) or not evidence.get("status"):
        return UNVERIFIED, "No browser test was recorded."
    status = evidence["status"]
    issues = evidence.get("issues")
    if status == "failed":
        if (
            isinstance(issues, list)
            and all(isinstance(issue, str) for issue in issues)
            and browsercheck.infrastructure_failure(evidence)
        ):
            return UNVERIFIED, "The browser test environment did not finish."
        return FAILED, "The browser detected a problem."
    if status == "unavailable":
        return UNVERIFIED, "The test browser was unavailable."
    if status != "passed" or issues != []:
        return UNVERIFIED, "Browser testing was incomplete."

    # A legacy 'passed' flag alone cannot prove which actions ran.
    steps = evidence.get("checks")
    widths = evidence.get("widths")
    if not isinstance(steps, list) or not isinstance(widths, list):
        return UNVERIFIED, "Browser test details are missing."
    required = ["No uncaught JavaScript errors observed"]
    for width in browsercheck._WIDTHS:
        if width not in widths:
            return UNVERIFIED, "Some screen sizes were not checked."
        required.append(f"Rendered without overflow at {width}px")
    if mode == "custom":
        required.extend(
            [
                "Started the generated server in an offline container",
                "Started the generated backend with an empty collection",
                "Saved two distinct records and confirmed both through the generated API",
            ]
        )
        if not any(
            isinstance(step, str)
            and step.startswith(
                "Restarted the server and verified all remaining fields and expected statuses in the page and API"
            )
            for step in steps
        ):
            return (
                UNVERIFIED,
                "The server restart and stored records were not verified.",
            )
    if mode == "app":
        required.extend(
            [
                "Created one SQLite record",
                "Reloaded the stored record",
                "Cancelled an edit without writing",
                "Updated the same SQLite record",
            ]
        )
        if "Deleted and reloaded the empty list" not in steps:
            required.extend(
                [
                    "Found a record by partial title and cleared the search",
                    "Deleted one record and reloaded the other unchanged",
                    "Restarted the test server and verified the edit and deletion via the API",
                ]
            )
    if any(step not in steps for step in required):
        return UNVERIFIED, "Required browser steps are missing."
    return PASSED, None


def fingerprints(files):
    return {
        name: hashlib.sha256(body.encode()).hexdigest() for name, body in files.items()
    }


def _sql(evidence):
    if not isinstance(evidence, dict):
        return UNVERIFIED, SQL_REASON
    status = evidence.get("status")
    count = evidence.get("tables")
    if status == PASSED and type(count) is int and count > 0:
        return PASSED, None
    if status == FAILED:
        return FAILED, evidence.get("reason") or "The isolated schema check failed."
    return UNVERIFIED, evidence.get("reason") or SQL_REASON


def _backend(checks, rejected, unavailable):
    if rejected is not None:
        return FAILED, rejected or "The backend failed validation."
    if unavailable:
        return UNVERIFIED, unavailable
    required = (
        "Rejected malformed JSON and non-object bodies without writing",
        "Rejected writes from a foreign Host and a foreign Origin",
        "Accepted a write with the matching local Origin",
        "Preserved Unicode, quotes and brackets alongside earlier records through a second restart",
    )
    if (
        isinstance(checks, list)
        and all(key in checks for key in required)
        and any(
            isinstance(step, str) and step.startswith("Rejected non-text inputs")
            for step in checks
        )
    ):
        return PASSED, None
    return UNVERIFIED, "Complete isolated backend checks were not recorded."


def assess(mode, browser, *, source=None, backend=None, sql=None, matches_review=None):
    """A confirmed failure remains visible even if another check could not run."""
    results = {}
    if matches_review is False:
        results["files"] = (
            UNVERIFIED,
            "The saved files differ from the reviewed version.",
        )
    results["source"] = source
    if mode in ("build", "app", "custom"):
        results["browser"] = _browser(mode, browser)
    else:
        results["runtime"] = UNVERIFIED, "No automated execution test was recorded."
    if mode == "custom":
        if (
            not isinstance(browser, dict) or browser.get("isolated") is not True
        ) and not (backend and backend[0] == FAILED):
            backend = (
                UNVERIFIED,
                (
                    "No isolated server result. Start Docker Desktop in Linux container mode, "
                    "check the test image and retry the server test."
                ),
            )
        results["backend"] = backend or (
            UNVERIFIED,
            "No separate backend test result was recorded.",
        )
        results["sql"] = _sql(sql)

    required = _REQUIRED.get(mode, ("source", "runtime"))
    for name in required:
        result = results.get(name)
        if (
            not isinstance(result, tuple)
            or len(result) != 2
            or result[0] not in (PASSED, FAILED, UNVERIFIED)
        ):
            results[name] = UNVERIFIED, f"No valid {name} check result was recorded."
    checks = {name: state for name, (state, _) in results.items()}
    missing = [name for name, state in checks.items() if state == UNVERIFIED]
    status = UNVERIFIED
    if FAILED in checks.values():
        status = FAILED
    elif (
        required
        and matches_review is not False
        and all(checks.get(name) == PASSED for name in required)
    ):
        status = PASSED
    return {
        "status": status,
        "checks": checks,
        "missing": missing,
        "reasons": [reason for _, reason in results.values() if reason],
    }


def _source(mode, checks):
    required = ["File paths and size"]
    if mode in ("build", "app"):
        required.append("HTML structure")
    if mode == "app":
        required.extend(["Records API references", "Record display checks"])
    if mode == "custom":
        required.extend(
            [
                "Python syntax",
                "SQLite schema loader and loopback HTTP server structure",
                "Browser fetch call in app.js",
                "Viewport, inline CSS and app.js link",
                "JavaScript syntax",
            ]
        )
    complete = isinstance(checks, list) and all(key in checks for key in required)
    return (
        (PASSED, None)
        if complete
        else (UNVERIFIED, "Required source checks were not recorded.")
    )


def original(mode, browser, checks, matches_review=None, public=None):
    """Use only structured fields shared by chat history and the exported report."""
    public = public if matches_review is True and isinstance(public, dict) else {}
    source = _source(mode, checks)
    if public.get("source_issues"):
        source = FAILED, "Source validation found problems."
    return assess(
        mode,
        browser,
        source=source,
        matches_review=matches_review,
        sql=public.get("sql"),
        backend=_backend(
            public.get("backend_checks"),
            public.get("rejected"),
            public.get("unavailable"),
        ),
    )


def retest(
    mode,
    browser,
    *,
    issues=None,
    source_checks=None,
    backend_checks=None,
    rejected=None,
    unavailable=None,
    sql=None,
):
    """Keep individual browser observations distinct from the overall result."""
    source = _source(mode, source_checks)
    backend = None
    if issues:
        source = FAILED, "Source validation found problems."
    elif mode == "custom" and issues == []:
        source = PASSED, None
    if mode == "custom":
        backend = _backend(backend_checks, rejected, unavailable)
    verdict = assess(mode, browser, source=source, backend=backend, sql=sql)
    result = {
        **browser,
        "browser": browser,
        "status": verdict["status"],
        "verification": verdict,
    }
    if mode == "custom" or issues:
        result["source_issues"] = list(issues or ())
    if mode == "custom":
        result["sql"] = sql
        if rejected:
            result["source_issues"].append(rejected)
        result["backend_checks"] = backend_checks or []
        result["checks"] = [*result["backend_checks"], *browser.get("checks", [])]
    return result


async def inspect_custom(files, probe, *, run_server=True):
    """Test one snapshot from scratch. No prior result survives a changed byte."""
    issues = await asyncio.to_thread(artifact.custom_retest_issues, files, probe)
    sql = (
        await sql_runner.evidence(files["schema.sql"])
        if "schema.sql" in files
        else None
    )
    isolated_test = bool(run_server and sql and sql["status"] == PASSED)
    browser = await browsercheck.check_browser(
        files, "custom", isolated_test=isolated_test, probe=probe
    )
    checks = rejected = unavailable = None
    if not probe:
        unavailable = "No supported backend test plan was recorded."
    elif isolated_test and browser.get("isolated") is True:
        try:
            checks = await workflow.backend_check(
                files, probe, strict_types=True, extended=True, same_origin=True
            )
        except BadOutput as exc:
            rejected = str(exc)
        except isolated.Unavailable:
            unavailable = "The additional server tests were unavailable. Start Docker and check again."
    return browser, {
        "source_issues": issues,
        "sql": sql,
        "backend_checks": checks,
        "rejected": rejected,
        "unavailable": unavailable,
    }
