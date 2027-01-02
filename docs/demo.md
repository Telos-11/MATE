# One brief, two local models

[Watch in your browser](https://telos-11.github.io/MATE/#demo) · [Download the MP4](https://github.com/Telos-11/MATE/releases/download/v1.9.1/MATE-1.9.1-demo.mp4) · [Get the Windows build](https://github.com/Telos-11/MATE/releases/tag/v1.9.1) · [Read the recorded report](examples/field-kit-report.json)

MATE built a single-page packing checklist for a photographer. The recording shows a real run of the portable executable on Windows 11 with an empty app profile. The footage shortens typing and waiting time. The model output is unchanged.

[![Qwen assigns a visual design task to Gemma in the Windows app](images/field-kit.png)](https://github.com/Telos-11/MATE/releases/download/v1.9.1/MATE-1.9.1-demo.mp4)

## Try the same brief

1. Start Ollama with `qwen2.5-coder:7b` and `gemma3:4b` installed. Use a browser supported by the [setup guide](../README.md#run-on-windows). This test machine also had Node.js available for syntax checks.
2. Open **My team**. Select Qwen as lead and Gemma for design, both through local Ollama. Wait for the two models to be available.
3. Choose **Website** and enter the brief below. On the approval screen, verify the two recipients and a limit of three local requests. Leave extra recovery requests off.

> Build a website called Field Kit for a photographer packing for a shoot. Show five checkboxes for camera, lens, SD card, battery and tripod. Start empty. Show a live count, progress bar and Reset button. Use a compact two-column layout, big editorial heading and a cream page. Use a large forest-green card with cream type, a bold progress bar and a small amber accent. Use accessible labels. No other controls.

## What happens on screen

| Stage | What to look for |
| --- | --- |
| Request | The user specifies the controls, their starting state and the layout. |
| Approval | The card shows the team and the maximum number of project requests before any of them runs. |
| Plan | Qwen assigns the design work to Gemma. |
| Design | Gemma gives layout guidance. Its role is advisory. |
| Build | Qwen combines the brief and design guidance into a single HTML file. |
| Check | MATE records the source and browser evidence with the file fingerprint. |
| Preview | The checklist runs inside the preview. The result and build report can be downloaded separately. |

## What passed

The original build passed the path, file size, HTML and JavaScript syntax checks. Chromium reported no overflow at 1280, 390 and 320 pixels and no uncaught JavaScript errors. The exported HTML matched the recorded SHA-256. The downloaded report matched the chat verdict.

In a separate browser interaction, the counter advanced from 0/5 to 5/5 and returned to 0/5 on reset. All five checkboxes cleared. A fresh retest passed without a new model request.

| Model | Assignment | Elapsed time | Generated tokens |
| --- | --- | ---: | ---: |
| Qwen2.5 Coder 7B | Plan | 6.32 s | 55 |
| Gemma 3 4B | Design advice | 130.33 s | 152 |
| Qwen2.5 Coder 7B | Build | 304.81 s | 1,019 |

The recording measured about **7 min 50 s** from approval to the result, including checks. The run used **three local project requests and zero online requests**. Initial model readiness probes are separate. This is one machine and one run. Model loading can dominate elapsed time.

## What the checks missed

The generated heading says “Essential Gear Checklist.” The page omitted the requested two-column arrangement and most of the cream and forest-green palette. The recording shows the unchanged result. A reviewer still needs to decide whether it meets the visual brief. The verdict covers the specific automated checks listed in the report.

This example is a website. It does not exercise a Python backend, SQL storage, subscription billing or hosted providers. See the [Windows verification record](verification.md) and [ten-brief comparison](experiment.md) for separate evidence.

What would you want checked before you used the output? [Share one suggestion on GitHub](https://github.com/Telos-11/MATE/issues/1) or [try a starter task](https://github.com/Telos-11/MATE/labels/good%20first%20issue).
