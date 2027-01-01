"""Run a public demo with Codex coordinating four specialist providers in MATE."""

import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx

from connect_accounts import discover, session
from mate.domain import Member, RequestPlan

TEAM = [
    Member(provider="codex", model="gpt-6-sol", effort="medium"),
    Member(provider="agy", model="gemini-4-hydrogen-low", specialty="Design"),
    Member(provider="claude", model="sonnet", specialty="Engineering"),
    Member(provider="copilot", model="auto", specialty="Quality"),
    Member(provider="ollama", model="qwen2.5-coder:7b", specialty="Strategy"),
]
DELIVERABLES = {"app.py", "index.html", "test_app.py", "README.md"}


def build():
    request = RequestPlan(
        id=uuid4(),
        prompt=Path(__file__).with_name("team_trial.txt").read_text(encoding="utf8"),
        mode="code",
        members=TEAM,
        limit=len(TEAM) + 1,
    )
    print(request.prompt)
    print("\nCoordinator", TEAM[0].provider, "/", TEAM[0].model, "/", TEAM[0].effort)
    for worker in TEAM[1:]:
        print(worker.specialty, "·", worker.provider, "/", worker.model)
    print(
        "New chat. Codex assigns work and reviews the assembled files. Native tools off."
    )
    print(
        "Only Ollama runs locally. Claude Code and Copilot use their hosted accounts."
    )
    print(
        f"Up to {request.limit} project calls and 2 short account checks. Provider usage charges may apply."
    )
    if (
        "--approve" not in sys.argv
        and input("Type RUN to approve or Enter to cancel. ").strip() != "RUN"
    ):
        return 1
    with session() as client:
        states = discover(client)
        for m in TEAM:
            if (
                not states[m.provider]["usable"]
                or m.model not in states[m.provider]["models"]
            ):
                print("Model unavailable", m.provider, m.model)
                return 1
        for m in TEAM:
            if m.provider in {"claude", "copilot"}:
                test = client.post("/api/test", json=m.model_dump())
                if not test.is_success:
                    print(
                        "Connection unavailable", m.provider, test.json().get("error")
                    )
                    return 1
        submitted = client.post("/api/runs", json=request.model_dump(mode="json"))
        if not submitted.is_success:
            print(submitted.json().get("error", "Request could not start."))
            return 1
        chat = submitted.json()["chat"]
        print("Dayboard is in your MATE chat history.")
        last = None
        while True:
            turn = client.get("/api/chats/" + chat).json()[0]
            summary = [
                (TEAM[s["member"]].provider, s["title"], s["state"])
                for s in turn["steps"]
            ]
            if summary != last:
                print(" | ".join(" ".join(x) for x in summary), flush=True)
                last = summary
            if turn["state"] not in ("queued", "running"):
                break
            time.sleep(2)
        if turn["state"] != "done":
            print("Run failed", turn["error"])
            return 1
        if not all_contributed(turn):
            print("Partial team. Inspect failed steps in MATE.")
            return 1
        if set(turn["files"]) != DELIVERABLES:
            print("Unexpected file list. Inspect Dayboard in MATE.")
            return 1
        print(
            "All specialists delivered. Codex scored the project. See the review in chat."
        )
        print("MATE saved the project under My files.")
        print("Review and test the downloaded source before use.")
        return 0


def all_contributed(turn):
    steps = turn["steps"]
    # Codex plans first and reviews last. Workers may complete in any order.
    return (
        turn["state"] == "done"
        and bool(turn["files"])
        and len(steps) == len(TEAM) + 1
        and all(s["state"] == "done" for s in steps)
        and steps[0]["member"] == steps[-1]["member"] == 0
        and {s["member"] for s in steps[1:-1]} == set(range(1, len(TEAM)))
    )


if __name__ == "__main__":
    try:
        raise SystemExit(build())
    except (OSError, httpx.HTTPError, KeyError, IndexError, ValueError):
        print(
            "Check that MATE.exe is running and open Recent to review any pending work."
        )
        raise SystemExit(1)
