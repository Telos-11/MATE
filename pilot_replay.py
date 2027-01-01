"""Re-score the frozen answers in the pinned Docker image without any model calls."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from mate import codecheck, isolated


def load_inputs(folder, candidates):
    config = json.loads((folder / "freeze.json").read_bytes())
    if config["image"] != isolated.IMAGE:
        raise ValueError("Python image mismatch")
    for name, digest in config["protocol"].items():
        if (
            hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
            != digest
        ):
            raise ValueError("Protocol mismatch")
    for file, field in (("briefs.json", "public"), ("heldout.json", "hidden")):
        if hashlib.sha256((folder / file).read_bytes()).hexdigest() != config[field]:
            raise ValueError("Case file mismatch")
    answers = json.loads(candidates.read_bytes())
    if [[r["brief"], r["mode"]] for r in answers] != config["order"]:
        raise ValueError("Missing or out-of-order candidates")
    inputs = json.loads((folder / "briefs.json").read_bytes())
    public = {b["id"]: {c["id"]: c["checks"] for c in b["cards"]} for b in inputs}
    hidden = json.loads((folder / "heldout.json").read_bytes())
    return answers, public, hidden


async def score(row, public, hidden):
    key = row["brief"]
    for name, checks in (("public", public[key]), ("hidden", hidden[key])):
        errors = await codecheck.matrix(row["files"], checks)
        if set(errors) != set(checks):
            raise isolated.Unavailable()
        if any(errors.values()):
            return f"failed {name}"
    return "passed"


async def main(folder, candidates):
    answers, public, hidden = load_inputs(folder, candidates)
    await isolated.Runner().preflight()
    passed = 0
    for index in range(0, len(answers), 2):
        pair = answers[index : index + 2]
        scores = await asyncio.gather(*(score(r, public, hidden) for r in pair))
        for row, result in zip(pair, scores):
            print(row["brief"], row["mode"], result, flush=True)
            passed += int(result == "passed")
    print(f"{passed}/{len(answers)} locked answers passed. Zero model calls.")
    return int(passed != len(answers))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("candidates", type=Path)
    args = parser.parse_args()
    try:
        raise SystemExit(asyncio.run(main(args.folder, args.candidates)))
    except isolated.Unavailable:
        raise SystemExit("Unverified. Isolated execution unavailable.") from None
