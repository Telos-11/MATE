# How to read a build report

A report is specific to the saved files. Start with the overall verdict and the required checks, then open the recorded steps. A high model score cannot compensate for a missing backend test.

| Output | Required evidence |
| --- | --- |
| Website | Source checks and browser checks |
| Built-in records app | Source checks and a browser workflow that exercises records |
| Custom full-stack app | Source, browser, isolated backend and isolated SQL |
| Code project | Source and runtime evidence. Arbitrary projects may have no supported runtime check. |

**FAILED** takes precedence when a check confirms a problem. **UNVERIFIED** means required evidence is incomplete and no confirmed failure takes precedence. **PASSED** requires the full set. A change to the saved files invalidates prior matching evidence.

For example, if the browser opens a custom app and Docker is missing, the browser result cannot establish that the SQL schema loaded or that a write survived a restart. Check the individual results and retest the saved files after fixing the environment.

## Prepare the runner

Install Docker Desktop for Windows and start its Linux container engine. The runner uses the pinned image in [mate/isolated.py](../mate/isolated.py). To inspect the reference and explicitly download it if needed, run these commands from the repository root with the project environment installed.

```powershell
$python = ".\.venv\Scripts\python.exe"
$image = & $python -c "from mate.isolated import IMAGE; print(IMAGE)"
docker image inspect $image --format '{{.Id}}'
# Only if the image is absent
docker pull $image
```

MATE uses `--pull=never` during checks. The SQL runner starts as UID and GID 65534 with external networking disabled, a read-only root filesystem, a temporary work area, one CPU, 160 MiB of memory and a 24-process limit. It applies the schema twice and records the observed table count. It has no desktop SQL fallback.

Select **Test in Docker** on an eligible custom project to recheck the saved files. Retesting itself sends no model request. Keep the per-check output when investigating failures.

## Windows test record

The development source passed **692 tests** on Windows with Python 3.14.4 and pytest 9.2.0. The run took 386.86 seconds. There were 616 cases under `tests` and 76 under `qa`, with zero failures and zero skips. The 49 focused checks also ran separately and are included in the total.

| Boundary | What was exercised |
| --- | --- |
| [SQL isolation](../tests/test_source_checks.py) | Inspected the running process on the pinned image. Only loopback was present. An external route was unavailable and Docker removed the container after use. |
| [Repair budget](../tests/test_batch_repair.py) | Exercised real SQLite files with simulated provider responses. Covered concurrent approval, decline, stop, shutdown and a process exit after reservation but before dispatch. |
| [Restore](../tests/test_backup.py) | Restored saved reviews, request counts and attempt markers in a disposable database. |
| [Report parity](../qa/test_browser_report.py) | Checked the browser interface, approval states and report evidence. |
| [Retesting](../tests/test_browser_retest.py) | Checked prior evidence, missing infrastructure and failures when the page alone still works. |

The source suite cannot establish live model performance. In a separate signed-in trial, one approved Codex request returned no usable patch. The original draft was retained. A later browser check with generation disabled blocked the unavailable model before reservation. A successful live repair and its provider cost remain unverified.

These tests measure MATE’s behavior. To assess how often it produces a working app, run separate trials on fresh briefs. See [the test commands](../CONTRIBUTING.md) and [the separate model comparison](experiment.md).
