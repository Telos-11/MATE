<p align="center"><img src="web/mark.svg" width="58" alt=""></p>
<h1 align="center">MATE</h1>
<p align="center">A Windows app that coordinates local Ollama models and optional online tools to build and test small apps.</p>

<p align="center">
  <a href="https://github.com/Telos-11/MATE/releases/download/v1.9.1/MATE-1.9.1-Windows-x64.zip"><strong>Download for Windows x64</strong></a> ·
  <a href="https://telos-11.github.io/MATE/#demo"><strong>Watch in your browser</strong></a> ·
  <a href="https://github.com/Telos-11/MATE/contribute">Starter issues</a> ·
  <a href="docs/verification.md">Test results</a> ·
  <a href="docs/experiment.md">Model comparison</a> ·
  <a href="LICENSE">MIT license</a>
</p>

[![Windows checks](https://github.com/Telos-11/MATE/actions/workflows/windows-checks.yml/badge.svg?branch=main)](https://github.com/Telos-11/MATE/actions/workflows/windows-checks.yml)

**What can a passing check miss?** Qwen planned and built a packing checklist. Gemma advised on design. The counter worked, but the two-column layout was missing. [Explore the actual run](https://telos-11.github.io/MATE/) and [suggest one more check](https://github.com/Telos-11/MATE/issues/1). You can review it without installing anything.

[![Qwen assigns the layout to Gemma in a real MATE run](docs/images/field-kit.png)](https://telos-11.github.io/MATE/#demo)

MATE is a single-user Windows application. A Python process serves the interface on loopback, stores chats and versions in SQLite, and coordinates the tools you choose. You can inspect the proposed team, the request limit and the files a repair would share.

The [architecture guide](docs/architecture.md) follows a request from the browser to the workers and back. The [verification record](docs/verification.md) covers the release tests and an unsuccessful live Codex repair.

<details>
<summary>See Qwen and Gemma build a checklist together on Windows</summary>

[![Accelerated preview of a two-model build and browser retest](docs/images/field-kit-demo.gif)](docs/demo.md)

[64-second video (MP4)](https://github.com/Telos-11/MATE/releases/download/v1.9.1/MATE-1.9.1-demo.mp4) · [Exact brief and limitations](docs/demo.md) · [Build report](docs/examples/field-kit-report.json)

</details>

## Run on Windows

### Portable download

1. Get [MATE 1.9.1 for Windows x64](https://github.com/Telos-11/MATE/releases/download/v1.9.1/MATE-1.9.1-Windows-x64.zip) and the [checksums](https://github.com/Telos-11/MATE/releases/download/v1.9.1/SHA256SUMS.txt). The executable is unsigned. In PowerShell, compare `Get-FileHash .\MATE-1.9.1-Windows-x64.zip -Algorithm SHA256` with the release value.
2. Extract the entire ZIP to a new writable folder. Open `MATE.exe` as a normal user. It opens a paired browser tab. Start the executable again if you close that tab.
3. Open **Connections** and choose your tools. You supply the models or provider accounts. For local use, install Ollama and a model first. Edge, Chrome or Playwright Chromium can run the browser checks.

See [release notes and limitations](https://github.com/Telos-11/MATE/releases/tag/v1.9.1). For a first run without paid services, try the [local checklist demo](docs/demo.md).

### From source

Use 64-bit Windows with Python 3.14. Open PowerShell in the repository root.

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt
& $python -m playwright install chromium
& $python launch.py
```

The launcher opens a paired browser tab. Run the last command again to reopen it. For a different browser, run `& $python launch.py --pair` and enter the temporary code on this PC. The packaged launcher scripts expect an executable and are unnecessary for a source checkout.

## Choose a team

Open **Connections** to see what is available on your machine. Start with a lead. Add a specialist when you have a distinct job for it. Each request shows the selected recipients and call limit before you approve it.

| Connection | What you supply | Release evidence |
| --- | --- | --- |
| Ollama | Installed local models | Qwen2.5 Coder 7B and Gemma 3 4B worked together in the [recorded run](docs/demo.md). |
| Codex, Claude Code, GitHub Copilot or Antigravity | An installed tool and your own authorized access | [Adapters](mate/providers.py) are included. The release demo used no hosted accounts. |
| OpenAI, Anthropic, Gemini, GLM via Z.AI or DeepSeek | Your own API credentials | Availability depends on the provider and account. Live API billing was outside this test. |

For custom Python backends and SQL, [prepare Docker Desktop](docs/verification.md#prepare-the-runner).

### Does a team save tokens?

On [ten small coding briefs](docs/experiment.md), both approaches passed all ten. Starting locally and calling Codex for repairs used **18.7% fewer online tokens** and took **81.5% longer** than Codex alone. That missed the 40% savings goal. This comparison measures Python functions. A full app needs a separate trial.

## Try a small project

> Build an equipment loan tracker for a camera club. Start with no records. Add a loan, search by borrower, mark it returned and keep the return date after a restart. Use Python and SQLite.

1. Choose **Full-stack app** and **Build from scratch**. Leave Docker testing enabled for the custom backend.
2. Review who receives the brief and how many requests you are allowing. A request to a command-line tool can involve several model turns.
3. Open **Verification details** after the run. Read the recorded steps and download the build report alongside the source.
4. If MATE offers a Codex repair, expand **Review the exact message**. You can keep the draft or authorize one combined repair for that run.

A browser can render a form even when its server fails to save a record. MATE tracks those checks separately. A confirmed failure yields **FAILED**. Missing evidence yields **UNVERIFIED** when no failure is known. **PASSED** requires every required check to pass for the files under review.

## What stays on this PC

The portable app creates `Home` beside the executable. The source launcher creates it beside the checkout. Set `MATE_CORE_HOME` before launching to select a separate data directory. Chats and saved files live in an unencrypted SQLite database. Online tools can receive prompts, earlier context, drafts and code. Review the recipients before submitting anything sensitive.

Read the [data and execution boundaries](SECURITY.md) before running generated code or enabling native tools.

## Development

### Your first contribution

| If you like | Start here |
| --- | --- |
| Trying software | [Tell us which check would help you use the result](https://github.com/Telos-11/MATE/issues/1). Feedback on the recording alone is welcome. |
| JavaScript and accessibility | [Explain the limits of a website verdict](https://github.com/Telos-11/MATE/issues/2) in the interface. |
| Python and testing | [Test a real build report against the verdict rules](https://github.com/Telos-11/MATE/issues/3). No model, browser or GPU required. |

Browse [all open starter issues](https://github.com/Telos-11/MATE/labels/good%20first%20issue) and check for existing work before beginning a change.

Install `dev-requirements.txt` and follow the [test guide](CONTRIBUTING.md). The [verification record](docs/verification.md) explains what the suite covers. A separate [ten-brief experiment](docs/experiment.md) measured whether starting locally saved enough online tokens to justify the extra time.

## License

MATE's original code and documentation are available under the [MIT License](LICENSE). Third-party components keep their own licenses. See [licenses](licenses/), [web](web/) and the individual [library](library/) folders. [The library index](library/index.json) records the upstream sources and pinned revisions.
