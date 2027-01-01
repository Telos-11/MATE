<p align="center"><img src="web/mark.svg" width="58" alt=""></p>
<h1 align="center">MATE</h1>
<p align="center">Build small apps with local and online models. See which checks ran before you use the result.</p>

<p align="center">
  <a href="#run-on-windows">Setup</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/verification.md">Test results</a> ·
  <a href="docs/experiment.md">Model comparison</a>
</p>

![MATE on Windows with an unsent request for an equipment loan tracker](docs/images/workspace.png)

MATE is a single-user Windows application. A Python process serves the interface on loopback, stores chats and versions in SQLite, and coordinates the tools you choose. You can inspect the proposed team, the request limit and the files a repair would share.

**Development preview.** This repository contains source code. The latest Windows checks cover the source build. A successful live Codex repair is still unverified.

## Run on Windows

Use 64-bit Windows with Python 3.14. Open PowerShell in the repository root.

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt
& $python -m playwright install chromium
& $python launch.py
```

The launcher opens a paired browser tab. Run the last command again to reopen it. For a different browser, run `& $python launch.py --pair` and enter the temporary code on this PC. The packaged launcher scripts expect an executable and are unnecessary for a source checkout.

Open **Connections** to choose an installed Ollama model or an online tool you have signed in to. Provider accounts, model weights and API keys are separate from this repository. To check custom Python backends and SQL, [prepare Docker Desktop](docs/verification.md#prepare-the-runner).

## Try a small project

> Build an equipment loan tracker for a camera club. Start with no records. Add a loan, search by borrower, mark it returned and keep the return date after a restart. Use Python and SQLite.

1. Choose **Full-stack app** and **Build from scratch**. Leave Docker testing enabled for the custom backend.
2. Review who receives the brief and how many requests you are allowing. A request to a command-line tool can involve several model turns.
3. Open **Verification details** after the run. Read the recorded steps and download the build report alongside the source.
4. If MATE offers a Codex repair, expand **Review the exact message**. You can keep the draft or authorize one combined repair for that run.

A browser can render a form even when its server fails to save a record. MATE tracks those checks separately. A confirmed failure yields **FAILED**. Missing evidence yields **UNVERIFIED** when no failure is known. **PASSED** requires every required check to pass for the files under review.

## What stays on this PC

The default source layout puts `Home` beside the checkout. Set `MATE_CORE_HOME` before launching to select a separate data directory. Chats and saved files live in an unencrypted SQLite database. Online tools can receive prompts, earlier context, drafts and code. Review the recipients before submitting anything sensitive.

Read the [data and execution boundaries](SECURITY.md) before running generated code or enabling native tools.

## Development

Install `dev-requirements.txt` and follow the [test guide](CONTRIBUTING.md). The [verification record](docs/verification.md) explains what the suite covers. A separate [ten-brief experiment](docs/experiment.md) measured whether starting locally saved enough online tokens to justify the extra time.

Third-party notices are in [licenses](licenses/), [web](web/) and the individual [library](library/) folders. [The library index](library/index.json) records the upstream sources and pinned revisions.
