# Did starting locally save enough?

**No.** The target was a 40% reduction in reported online tokens without losing correctness. On ten frozen coding briefs, starting locally saved 18.7% and took 81.5% longer. The experiment is closed.

| Measure | Local-first | Codex alone |
| --- | ---: | ---: |
| Briefs passing public and hidden checks | 10 / 10 | 10 / 10 |
| Briefs that passed public checks but failed hidden checks | 0 | 0 |
| Wrong answers in 100 hidden cases | 0 | 0 |
| Local requests | 28 | 0 |
| Codex requests | 8 | 10 |
| Reported input tokens including cached input | 118,193 | 144,966 |
| Cached subset of input | 93,952 | 116,480 |
| Reported output tokens | 703 | 1,194 |
| Total online tokens | 118,896 | 146,160 |
| Active time, including checks | 275.99 s | 152.08 s |

## What happened

Each brief required two related Python functions. In the local-first arm, Qwen2.5 Coder 7B drafted the functions. A failed public check allowed one local patch. Any remaining public failures went to Codex together. The comparison arm gave each brief directly to Codex. Neither arm had a planning or grading call.

Two briefs finished locally. Every one of the eight local patches still needed a Codex repair. Hidden checks ran only after the candidate was fixed for evaluation. Their results never entered the repair message.

The totals count cached input once. Active time excludes an account-availability pause before the last baseline request. Provider pricing and internal prompt composition cannot be inferred from these totals.

## Relevance to the desktop app

This trial measured small functions. It does not establish whether a team will finish a new full-stack app in one unattended run. The desktop repair path borrows the one-batch limit. The experiment remains a separate [command-line runner](../code_pilot.py).

The original journals, held-out answers and machine-specific inputs are excluded from this repository. [Control tests](../tests/test_local_first_controls.py) cover the boundary between public repairs and hidden evaluation. They can be run without repeating the paid experiment.
