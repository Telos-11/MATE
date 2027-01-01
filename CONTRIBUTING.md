# Working on MATE

Use Windows x64 and a fresh checkout. A separate data directory prevents a development launch from opening your normal workspace.

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r dev-requirements.txt
& $python -m playwright install chromium
$env:MATE_CORE_HOME = Join-Path $PWD ".mate-dev"
```

For custom SQL and backend tests, [prepare Docker Desktop and the pinned image](docs/verification.md#prepare-the-runner). Node.js is used for JavaScript syntax checks when available.

## Test a change

Run a focused check first. The following selection exercises verdicts, SQLite recovery and consent without a live model request.

```powershell
& $python -B -m pytest -p no:cacheprovider -q -ra tests/test_verification.py tests/test_batch_repair.py tests/test_backup.py
```

Run both test directories before merging. The default pytest configuration discovers only `tests`. Passing `qa` explicitly includes the browser cases.

```powershell
& $python -B -m pytest -p no:cacheprovider --collect-only -q tests qa
& $python -B -m pytest -p no:cacheprovider -q -ra --durations=5 -vv --tb=short tests qa
```

Report missing prerequisites and skipped tests. Keep live provider checks separate. The account and team trial helpers can send requests through signed-in tools. Use synthetic inputs and an explicit budget for any live trial.

## Review checklist

- Add a regression test for a behavior change. Explain the failure it catches.
- Check both the browser result and downloadable report if verification changes.
- For a change that can spend credits, test cancellation, restart and competing approvals against SQLite.
- Keep private cases out of repair messages. Use a new experiment for changes to a frozen comparison.
- Leave local databases, credentials, browser profiles, generated apps and build outputs out of commits.
- Preserve upstream attribution in [library](library/) and [licenses](licenses/).

The [architecture guide](docs/architecture.md) maps these checks to the source.
