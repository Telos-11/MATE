# From a brief to a saved result

MATE runs as one desktop process. The browser talks to a loopback server. The server owns the run state, so closing a tab does not make a new request or erase the record of a previous one.

```mermaid
flowchart LR
    UI["Browser"] -->|Approved request| API["FastAPI"]
    API --> Engine["Run engine"]
    Engine <-->|Run, files, budget| DB[("SQLite")]
    Engine -->|Assignments| Workers["Selected providers"]
    Workers -->|Drafts| Engine
    Engine --> Checks["Source, browser and isolated checks"]
    Checks --> Verdict["Verification"]
    Verdict -->|Report| UI
```

## A custom app

Consider a camera club that needs to record who borrowed a lens. A plan has to settle the field names and server actions before separate workers can implement a form and an API that agree. The custom path divides the work into four files.

| File | Responsibility | An example of evidence |
| --- | --- | --- |
| `index.html` | Structure, labels and layout | The form fits a narrow screen |
| `app.js` | Interaction and requests | A submitted loan appears after reloading |
| `server.py` | Request handling and validation | A rejected write leaves stored records unchanged |
| `schema.sql` | SQLite structure | The schema can be applied twice to one disposable database |

The examples depend on the workflow MATE can exercise. The report lists the checks that actually ran. A built-in records app takes a different path using the bundled records server.

## Who decides what

| Concern | Source |
| --- | --- |
| Start or reopen a local session | [Launcher](../launch.py) and [routes](../mate/server.py) |
| Suggest assignments and constrain local model work | [Manager](../mate/manager.py), [coordination](../mate/coordination.py) and [provider adapters](../mate/providers.py) |
| Track a request and keep its checkpoints | [Engine](../mate/engine.py) and [SQLite store](../mate/store.py) |
| Assemble a custom app | [Custom build](../mate/custom.py) and [role guides](../skills/) |
| Run checks | [Source checks](../mate/source_checks.py), [browser checks](../mate/browsercheck.py), [Docker runner](../mate/isolated.py) and [SQL driver](../mate/sql_runner.py) |
| Derive the result and prepare a repair | [Verification](../mate/verification.py) and [repair](../mate/repair.py) |

## Why a repair stays counted after a crash

For an eligible Codex-led run, MATE groups public failures and selected source excerpts into one proposed message. A decision applies to the saved proposal. Declining keeps the existing files. Missing infrastructure alone is insufficient to offer a repair.

On approval, the desktop checks the selected model and effort, then rechecks the saved decision in a SQLite write transaction. The attempt marker and the request debit commit together before dispatch. Another tab cannot reserve the same repair. A restart cannot reopen it either.

If Windows stops between the commit and the send, the run loses its repair allowance even if the provider never received anything. MATE cannot safely infer that the first send failed. Only the provider can confirm a charge.

The response must describe edits against the approved excerpts. MATE checks the resulting files again. A rejected patch keeps the original draft. Request limits for initial generation, local corrections and other providers have separate rules.

## Evidence has a scope

A page that opens successfully says little about persistence. For a custom app, source, browser, backend and SQL evidence all matter. File fingerprints tie evidence to saved bytes. Retesting records another observation and leaves the original result intact. See [verification](verification.md) for the decision rules.
