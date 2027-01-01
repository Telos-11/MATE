"""Read-only export for the frozen local-first / codex-alone protocol."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
from pathlib import Path


def breakdown(prompt, encoder):
    """Assign boundary tokens to the component containing the first byte.

    The encoding is an offline approximation. The CLI's reported totals remain
    authoritative. Do not infer that the remainder belongs to a specific tool.
    """
    rules, keys, context = prompt.split("\n", 2)
    start = len(rules) + len(keys) + 2
    spans = []

    def mark(a, b, group):
        spans.append((len(prompt[:a].encode()), len(prompt[:b].encode()), group))

    mark(0, len(rules) + 1, "rules")
    mark(len(rules) + 1, start, "output_contract")
    fields = {
        "examples": "public_examples",
        "input_output_example": "public_examples",
        "lines": "draft",
        "addition_excerpt": "draft",
        "drafts": "draft",
        "error": "diagnostics",
        "errors": "diagnostics",
    }
    decoder = json.JSONDecoder()

    def walk(i):
        if context[i] not in "[{":
            return decoder.raw_decode(context, i)[1]
        obj = context[i] == "{"
        i += 1
        while context[i] not in "]}":
            a = i
            key = None
            if obj:
                key, i = decoder.raw_decode(context, i)
                if context[i] != ":":
                    raise ValueError("Expected canonical JSON")
                i += 1
            if key in fields:
                _, i = decoder.raw_decode(context, i)
                mark(start + a, start + i, fields[key])
            else:
                i = walk(i)
            if context[i] == ",":
                i += 1
        return i + 1

    if walk(0) != len(context):
        raise ValueError("Unexpected data after prompt")
    counts = dict.fromkeys(
        [
            "rules",
            "output_contract",
            "task_and_json",
            "public_examples",
            "draft",
            "diagnostics",
        ],
        0,
    )
    off = 0
    for token in encoder.encode_ordinary(prompt):
        name = next((k for a, b, k in spans if a <= off < b), "task_and_json")
        counts[name] += 1
        off += len(encoder.decode_single_token_bytes(token))
    if off != len(prompt.encode()):
        raise ValueError("Prompt encoding mismatch")
    return counts


def exact_sum(values):
    values = list(values)
    return None if None in values else sum(values)


def summarize(rows):
    settled = [r for r in rows if r["status"] in {"failed", "passed"}]
    totals = {
        k: exact_sum(r[k] for r in rows)
        for k in (
            "online_requests",
            "local_requests",
            "online_input",
            "cached_input",
            "online_output",
            "online_tokens",
            "local_input",
            "local_output",
            "local_patches",
            "repairs",
        )
    }
    return {
        **totals,
        "assigned": len(rows),
        "finished": len(settled),
        "passed": sum(r["status"] == "passed" for r in settled),
        "public_passed": sum(r["public_passed"] for r in settled),
        "public_pass_hidden_fail": sum(r["hidden_failed"] is True for r in settled),
        "wrong_answers": sum(r["wrong_answers"] or 0 for r in settled),
        "hidden_execution_errors": sum(
            r["hidden_execution_errors"] or 0 for r in settled
        ),
        "seconds": round(sum(r["seconds"] for r in settled), 2),
    }


def inspect_trial(folder, db_path, encoder=None):
    folder = Path(folder)
    manifest = json.loads((folder / "freeze.json").read_text("utf8"))
    for f, k in [("briefs", "public"), ("heldout", "hidden")]:
        if (
            hashlib.sha256((folder / (f + ".json")).read_bytes()).hexdigest()
            != manifest[k]
        ):
            raise ValueError("Case file changed")
    names = {
        b["id"]: b["cards"][0]["title"]
        for b in json.loads((folder / "briefs.json").read_text("utf8"))
    }
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows, calls = [], []
    try:
        conn.execute("BEGIN")
        if (
            json.loads(conn.execute("SELECT value FROM config").fetchone()[0])
            != manifest
        ):
            raise ValueError("Manifest does not match journal")
        for task, mode in manifest["order"]:
            result = conn.execute(
                "SELECT * FROM results WHERE brief=? AND arm=?", (task, mode)
            ).fetchone()
            events = {
                e["step"]: e
                for e in conn.execute(
                    "SELECT * FROM events WHERE brief=? AND arm=? ORDER BY id",
                    (task, mode),
                )
            }
            key = {"brief": task, "mode": mode}
            by_type = [[], []]
            locked = events.get("public.lock")
            independent = events.get("independent")
            for e in events.values():
                if e["kind"] != "call":
                    continue
                if locked and e["id"] > locked["id"]:
                    raise ValueError("Model request after lock")
                if e["step"] not in (
                    {"build"}
                    if mode == "codex-alone"
                    else {
                        "prepare.build",
                        "report.build",
                        "local.patch",
                        "brief.repair",
                    }
                ):
                    raise ValueError("Unexpected request")
                by_type[e["online"]].append(e)
                row = {
                    **key,
                    **{
                        k: e[k]
                        for k in (
                            "step",
                            "model",
                            "version",
                            "online",
                            "status",
                            "incoming",
                            "cached",
                            "outgoing",
                            "seconds",
                        )
                    },
                }
                if e["online"] and encoder is not None:
                    counts = breakdown(json.loads(e["payload"])["prompt"], encoder)
                    visible = sum(counts.values())
                    row.update(
                        counts,
                        approx_visible=visible,
                        unattributed_est=e["incoming"] - visible
                        if e["incoming"] is not None
                        else None,
                    )
                calls.append(row)
            local, online = by_type
            if len(online) > 1 or len(local) > (0 if mode == "codex-alone" else 3):
                raise ValueError("Budget exceeded")
            passed = locked is not None and locked["status"] == "passed"
            graded = independent is not None and independent["status"] in (
                "passed",
                "failed",
            )
            if independent and (not passed or independent["id"] <= locked["id"]):
                raise ValueError("Out-of-order independent checks")
            if result and (
                not locked
                or passed != graded
                or (result["status"] == "passed")
                != (graded and independent["status"] == "passed")
            ):
                raise ValueError("Inconsistent result")
            issues = (
                [
                    v
                    for group in json.loads(independent["reply"]).values()
                    for v in group
                ]
                if graded
                else []
            )

            def count(group, field):
                return exact_sum(e[field] for e in group)

            a, b = count(online, "incoming"), count(online, "outgoing")
            rows.append(
                {
                    **key,
                    "title": names[task],
                    "status": result["status"] if result else "incomplete",
                    "public_passed": passed,
                    "hidden_failed": bool(issues) if graded else None,
                    "wrong_answers": issues.count("wrong answer") if graded else None,
                    "hidden_execution_errors": issues.count("execution error")
                    if graded
                    else None,
                    "online_requests": len(online),
                    "local_requests": len(local),
                    "local_patches": int("local.patch" in events),
                    "repairs": int("brief.repair" in events),
                    "online_input": a,
                    "cached_input": count(online, "cached"),
                    "online_output": b,
                    "online_tokens": exact_sum([a, b]),
                    "local_input": count(local, "incoming"),
                    "local_output": count(local, "outgoing"),
                    "seconds": result["seconds"] if result else None,
                    "reason": result["reason"] if result else "Pending or unverified",
                }
            )
        if (
            len(calls)
            != conn.execute("SELECT COUNT(*) FROM events WHERE kind='call'").fetchone()[
                0
            ]
        ):
            raise ValueError("Unaccounted request")
    finally:
        conn.close()
    return (
        rows,
        calls,
        {m: summarize([r for r in rows if r["mode"] == m]) for m in manifest["arms"]},
    )


def export(folder, db_path, dest, encoder=None):
    rows, calls, summary = inspect_trial(folder, db_path, encoder)
    dest.mkdir(exist_ok=True, parents=True)
    for name, data in [("results", rows), ("calls", calls)]:
        keys = list(dict.fromkeys(k for row in data for k in row))
        with (dest / (name + ".csv")).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=keys)
            writer.writeheader()
            for row in data:
                writer.writerow(
                    {
                        k: (
                            "'" + v
                            if isinstance(v, str) and v.startswith(("=", "+", "-", "@"))
                            else v
                        )
                        for k, v in row.items()
                    }
                )
    (dest / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--db", default="comparison.sqlite3")
    p.add_argument(
        "--tokens",
        action="store_true",
        help="Optional o200k_base prompt estimate using installed tiktoken.",
    )
    args = p.parse_args()
    tokenizer = None
    if args.tokens:
        import tiktoken

        tokenizer = tiktoken.get_encoding("o200k_base")
    print(
        json.dumps(
            export(
                args.folder, args.folder / args.db, args.folder / "evidence", tokenizer
            ),
            indent=2,
        )
    )
