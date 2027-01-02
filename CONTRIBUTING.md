# Working on MATE

You can get started by watching [the recorded demo](https://telos-11.github.io/MATE/#demo). Compare the requested layout with the result and [suggest a missing check](https://github.com/Telos-11/MATE/discussions/4). Say whether you reviewed the recording or tested the app yourself.

For code changes, check [open issues](https://github.com/Telos-11/MATE/issues) for work in progress or try one of the [first contributions](#useful-first-contributions) below. Keep the change on a branch in your fork. Link any related issue in your pull request and explain how you checked the result.

Use Windows x64 and a fresh checkout. A separate data directory prevents a development launch from opening your normal workspace.

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r dev-requirements.txt
& $python -m playwright install chromium
$env:MATE_CORE_HOME = Join-Path $PWD ".mate-dev"
```

For Python-only verification tests, skip the Chromium download. For custom SQL and backend tests, [prepare Docker Desktop and the pinned image](docs/verification.md#prepare-the-runner). Node.js is used for JavaScript syntax checks when available.

## Test a change

Run a focused check first. The following selection exercises verdicts, SQLite recovery and consent without a live model request.

```powershell
& $python -B -m pytest -p no:cacheprovider -q -ra tests/test_verification.py tests/test_batch_repair.py tests/test_backup.py
```

The [Windows workflow](.github/workflows/windows-checks.yml) runs these three modules and the browser report checks on pull requests. Reproduce the browser checks locally with Chromium installed.

```powershell
& $python -B -m pytest -p no:cacheprovider -q -ra qa/test_browser_report.py
```

If a change needs other checks you cannot run, such as the Docker suite, describe the gap in your pull request.

Run both test directories before merging. The default pytest configuration discovers only `tests`. Passing `qa` explicitly includes the browser cases.

```powershell
& $python -B -m pytest -p no:cacheprovider --collect-only -q tests qa
& $python -B -m pytest -p no:cacheprovider -q -ra --durations=5 -vv --tb=short tests qa
```

Report missing prerequisites and skipped tests. Keep live provider checks separate. The account and team trial helpers can send requests through signed-in tools. Use synthetic inputs and an explicit budget for any live trial.

## Build the Windows package

Use a clean Python 3.14 x64 environment with the development dependencies above. From the repository root, choose a new output directory so a previous build cannot contribute files.

```powershell
$out = Join-Path $PWD "dist\portable"
if (Test-Path -LiteralPath $out) { throw "Choose an empty destination" }
.\build.ps1 -Python $python -Destination $out
Get-ChildItem -LiteralPath $out
Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $out "MATE.exe")
```

Distribute the whole folder, including the license and dependency notices. Test a copy in a writable directory with a separate `MATE_CORE_HOME`. Starting the app creates private state. Never package a directory after launching from it with the default settings.

## Useful first contributions

You can work on the [report test](tests/test_verification.py) without a GPU, browser, Docker or model account. The first command reads the real [Field Kit report](docs/examples/field-kit-report.json). It checks both the recorded result and an in-memory copy with a missing screen width.

```powershell
& $python -B -m pytest -q tests/test_verification.py -k field_kit
& $python -B -m pytest -q qa/test_browser_report.py -k only_websites
```

The second command needs Chromium. It checks both website and records-app results on a 320-pixel screen, including keyboard retests.

- Run the [two-model example](docs/demo.md) on a different Windows setup. Report a reproducible difference in a specific check, with the model tags, browser and build version.
- Pick a keyboard workflow such as opening a saved version and returning to the composer. If focus gets lost, add a failing browser case under `qa` that needs no provider account.
- For a misleading verification result, send a synthetic example with the expected and actual verdicts. Include the corresponding report fields without attaching the whole chat.

## Review checklist

- Add a regression test for a behavior change. Explain the failure it catches.
- Check both the browser result and downloadable report if verification changes.
- For a change that can spend credits, test cancellation, restart and competing approvals against SQLite.
- Keep private cases out of repair messages. Use a new experiment for changes to a frozen comparison.
- Leave local databases, credentials, browser profiles, generated apps and build outputs out of commits.
- Preserve upstream attribution in [library](library/) and [licenses](licenses/).

The [architecture guide](docs/architecture.md) maps these checks to the source.
