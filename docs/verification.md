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

The **1.9.1** source passed **696 tests** on Windows 11 x64 with Python 3.14.4 and pytest 9.2.0. The final run took 478.30 seconds. There were 620 cases under `tests` and 76 under `qa`, with zero failures and zero skips. The previous development run had 692 cases. The four additions check release metadata, the sign-in boundary, malformed versions and packaged notices.

| Boundary | What was exercised |
| --- | --- |
| [SQL isolation](../tests/test_source_checks.py) | Inspected the running process on the pinned image. Only loopback was present. An external route was unavailable and Docker removed the container after use. |
| [Repair budget](../tests/test_batch_repair.py) | Exercised real SQLite files with simulated provider responses. Covered concurrent approval, decline, stop, shutdown and a process exit after reservation but before dispatch. |
| [Restore](../tests/test_backup.py) | Restored saved reviews, request counts and attempt markers in a disposable database. |
| [Report parity](../qa/test_browser_report.py) | Checked the browser interface, approval states and report evidence. |
| [Retesting](../tests/test_browser_retest.py) | Checked prior evidence, missing infrastructure and failures when the page alone still works. |
| [Saved local builds](../tests/test_core.py) | Confirmed that websites and records apps retain structured source checks and fingerprints for the exported files. |
| [Windows packaging](../tests/test_windows_release.py) | Matched the version resource to the Python package and exercised notice collection on Windows. |

## What the packaged app did

I extracted the portable ZIP to a new directory, verified the files against the package and launched the executable with a disposable profile. The version resource and health endpoint both showed 1.9.1. The app refused an unpaired request for chat history, accepted a paired browser and reused the running instance on a second launch.

An earlier candidate ran the website source checks but stored only their text summary. Its downloadable report correctly showed **UNVERIFIED**. Two assertions reproduced the missing evidence on websites and records apps. New builds now save the check names and file fingerprints. The final executable reopened the earlier checklist, and a separate retest passed without changing the original report or using a model request. The test also selected all five items, checked the count and progress after each change, then reset the list.

The [recording and reproduction steps](demo.md) cover the local build workflow. The archive is unsigned. The Windows checks were run on one machine, with a separate app profile and installed prerequisites.

## Limits of these results

The source suite cannot establish live model performance. In a separate signed-in trial, one approved Codex request returned no usable patch. The original draft was retained. A later browser check with generation disabled blocked the unavailable model before reservation. A successful live repair and its provider cost remain unverified.

These tests measure MATE’s behavior. To assess how often it produces a working app, run separate trials on fresh briefs. See [the test commands](../CONTRIBUTING.md) and [the separate model comparison](experiment.md).
