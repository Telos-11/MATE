"""Opt-in MATE comparison. Previewing costs nothing. Run only with public/synthetic inputs."""

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

import httpx

from mate import isolated
from mate.briefpilot import MODES, WORKER, check_inputs
from mate.cardlog import Journal
from mate.cardproviders import Hold, Live
from mate.codepilot import Brief, Run, budget


def options():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "folder", type=Path, help="Folder containing briefs.json and heldout.json"
    )
    p.add_argument("--db", default="pilot.sqlite3")
    p.add_argument(
        "--arms",
        nargs="+",
        choices=["A", "B", "C", "D", "auto", "local-first", "codex-alone"],
        default=["auto"],
    )
    p.add_argument("--count", type=int, choices=range(1, 11), default=3)
    p.add_argument("--ollama", default="http://127.0.0.1:11434")
    p.add_argument("--workers", nargs="+", default=["qwen3:4b", "qwen2.5-coder:7b"])
    p.add_argument("--lead", default="gpt-6.2-astra")
    p.add_argument(
        "--freeze",
        action="store_true",
        help="Write a comparison manifest without sending any requests",
    )
    p.add_argument("--approve-online", type=int, default=None, metavar="MAX_REQUESTS")
    return p.parse_args()


async def main(o):
    folder = o.folder.resolve()
    if Path(o.db).name != o.db or not o.db.endswith(".sqlite3"):
        raise ValueError("Choose a separate journal filename")
    public = (folder / "briefs.json").read_bytes()
    private = (folder / "heldout.json").read_bytes()
    cases = [Brief.model_validate(v) for v in json.loads(public)][: o.count]
    blind = json.loads(private)
    comparison = bool(set(o.arms) & MODES)
    if comparison:
        if not set(o.arms) <= MODES or o.lead == WORKER:
            raise ValueError(
                "Use local-first and/or codex-alone in their own comparison"
            )
        o.workers = [WORKER]
        for brief in cases:
            check_inputs(brief, blind.get(brief.id))
    if (
        len(cases) != o.count
        or len({b.id for b in cases}) != len(cases)
        or len(set(o.arms)) != len(o.arms)
        or o.lead in o.workers
    ):
        raise ValueError("Choose distinct tasks, arms and models")
    for b in cases:
        for c in b.cards:
            rows = blind.get(b.id, {}).get(c.id)
            if (
                not isinstance(rows, list)
                or not rows
                or not all(
                    isinstance(r, dict)
                    and set(r) == {"data", "expected"}
                    and r not in c.checks
                    for r in rows
                )
            ):
                raise ValueError(
                    "UNVERIFIED. Missing, malformed or duplicate public checks"
                )
    schedule = [
        (b, a)
        for i, b in enumerate(cases)
        for a in (o.arms if i % 2 == 0 else o.arms[::-1])
    ]
    caps = [
        budget(a, len(b.cards), sum(c.difficulty == "hard" for c in b.cards))
        for b, a in schedule
    ]
    planned = sum(
        (1 if a in ("A", "codex-alone") else 2 if a == "D" else 0)
        + (sum(c.difficulty == "hard" for c in b.cards) if a in ("D", "auto") else 0)
        for b, a in schedule
    )
    paid = sum(x[1] for x in caps)
    local = sum(x[0] for x in caps)
    print(
        f"{len(cases)} tasks x {o.arms}. Online planned {planned}, maximum {paid}. Local maximum {local}.",
        flush=True,
    )
    print(
        f"Codex {o.lead} may receive task definitions, public examples and relevant output. "
        "Use synthetic briefs only. Billing unknown."
        if paid
        else "Local runs only. No online requests."
    )
    config = {
        "lead": o.lead,
        "workers": o.workers,
        "arms": o.arms,
        "count": o.count,
        "revision": 3,
        "image": isolated.IMAGE,
        "public": hashlib.sha256(public).hexdigest(),
        "hidden": hashlib.sha256(private).hexdigest(),
    }
    if comparison:
        config["revision"] = 4
        config["max_online"] = paid
        config["max_local"] = local
        config["order"] = [[b.id, a] for b, a in schedule]
        config["effort"] = "low"
        config["protocol"] = {
            path: hashlib.sha256(
                (Path(__file__).resolve().parent / path).read_bytes()
            ).hexdigest()
            for path in [
                "code_pilot.py",
                "mate/codepilot.py",
                "mate/briefpilot.py",
                "mate/codecheck.py",
                "mate/isolated.py",
                "mate/cardproviders.py",
                "mate/cardlog.py",
                "mate/providers.py",
                "mate/manager.py",
                "mate/domain.py",
            ]
        }
        frozen = folder / "freeze.json"
        if o.freeze:
            with frozen.open("x", encoding="utf8") as f:
                json.dump(config, f, sort_keys=True, indent=2)
            print("Frozen. No requests sent.")
            return 0
        if o.approve_online is not None and (
            not frozen.exists() or json.loads(frozen.read_text("utf8")) != config
        ):
            raise ValueError(
                "Missing or changed freeze.json. Freeze in a fresh experiment directory first."
            )
    if o.approve_online is None or o.freeze:
        return 0
    if o.approve_online != paid:
        raise ValueError("Preview the exact cap first")
    hub = Live(folder, o.ollama, o.lead)
    with Journal(folder / o.db, config) as log:
        if all(log.completed((b.id, a)) for b, a in schedule):
            results = [log.summary((b.id, a)) for b, a in schedule]
            for row in results:
                print(json.dumps(row))
            return int(any(r["status"] != "passed" for r in results))
        try:
            await isolated.Runner().preflight()
        except isolated.Unavailable:
            print("UNVERIFIED. Docker or pinned image unavailable. No requests sent.")
            return 2
        if local:
            try:
                for worker in o.workers if "D" in o.arms else o.workers[:1]:
                    digest, _ = await hub.prepare(worker)
                    log.pin(worker, digest)
            except (Hold, httpx.HTTPError) as exc:
                print(f"UNVERIFIED. Local preflight failed. {exc}")
                return 2
        failed = False
        for b, a in schedule:
            try:
                result = await Run(log, hub, b, a, o.workers).run(blind[b.id])
            except (Hold, httpx.HTTPError) as exc:
                print(f"Paused {b.id} {a}: {exc}", flush=True)
                return 2
            print(json.dumps(result), flush=True)
            failed |= result["status"] != "passed"
        return int(failed)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(options())))
