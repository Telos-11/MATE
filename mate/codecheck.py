"""Only source and input values enter the guest. Host-owned expected values stay outside."""

import asyncio
import json
from dataclasses import dataclass

from . import isolated


@dataclass(frozen=True)
class Result:
    status: str
    count: int = 0
    reason: str = ""


# The supervisor runs inside the same offline, read-only image as app checks.
# Each generated module is evaluated by a separate bounded child process.
_CHILD = r"""
import ast,contextlib,io,sys,json,traceback
payload=json.load(sys.stdin)
ns={'__name__':'solution'}
try:
    with contextlib.redirect_stdout(io.StringIO()):
        for key,source in payload['files'].items():
            required={'prepare':'normalize','report':'solve'}[key]
            tree=ast.parse(source,filename=key+'.py')
            defs=[n for n in tree.body if isinstance(n,ast.FunctionDef)]
            if len(defs)!=1 or defs[0].name!=required:
                raise TypeError(f'Expected one function {required}(data), found {[f.name for f in defs]}')
            args=defs[0].args
            if [a.arg for a in args.args]!=['data'] or args.defaults or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg:
                raise TypeError(f'Expected {required}(data) with exactly one argument')
            if any(not isinstance(n,(ast.FunctionDef,ast.Import,ast.ImportFrom)) for n in tree.body):
                raise ValueError('Only imports and the assigned function are allowed')
            if len(source.splitlines())>25:
                raise ValueError('Maximum 25 lines')
            if key=='report' and not any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='normalize' for n in ast.walk(defs[0])):
                raise ValueError('missing normalize call')
            previous=ns.get('normalize')
            exec(compile(source,key+'.py','exec'),ns)
            if key=='report' and ns.get('normalize') is not previous:
                raise ValueError('Do not overwrite normalize')
        fn=ns[{'prepare':'normalize','report':'solve'}[payload['card']]]
        original=json.dumps(payload['inputs'])
        values=[fn(row) for row in payload['inputs']]
        if original!=json.dumps(payload['inputs']):raise ValueError('mutated input')
    print(json.dumps({'values':values},allow_nan=False))
except BaseException as exc:
    line=getattr(exc,'lineno',0)
    for f in traceback.extract_tb(exc.__traceback__):
        if f.filename in ('prepare.py','report.py'):line=f.lineno
    print(json.dumps({'error':type(exc).__name__,'line':line,'detail':str(exc)[:90]}))
"""
_DRIVER = r"""
import sys,json,subprocess,os
os.chdir('/work')
payload=sys.stdin.readline()
print("READY",flush=True)
try:
    p=subprocess.run([sys.executable,'-I','-B','-c',CHILD],input=payload.encode(),
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4)
    if p.returncode or len(p.stdout)>64000: raise ValueError()
    print(json.dumps(json.loads(p.stdout)),flush=True)
except subprocess.TimeoutExpired:
    print('{"error":"Timeout","line":0}',flush=True)
except Exception:
    print('{"error":"InvalidResult","line":0}',flush=True)
"""


class _Python(isolated.Runner):
    driver = "CHILD=" + repr(_CHILD) + "\n" + _DRIVER

    def __init__(self, files, card, inputs):
        super().__init__()
        self.files = {"files": files, "card": card, "inputs": inputs}


def canonical(value):
    return json.dumps(
        value, sort_keys=True, allow_nan=False, ensure_ascii=True, separators=(",", ":")
    )


async def check(files, card, cases):
    if (
        not cases
        or card not in ("prepare", "report")
        or not files
        or not set(files) <= {"prepare", "report"}
    ):
        return Result("unverified", reason="Missing contract or checks")
    payload = [c["data"] for c in cases]
    try:
        async with _Python(files, card, payload) as guest:
            async with asyncio.timeout(8):
                raw = await guest.proc.stdout.readline()
            parsed = json.loads(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
            line = parsed.get("line")
            return Result(
                "failed",
                reason=f"{parsed['error'][:60]} at line {line if type(line) is int else 0}: {str(parsed.get('detail', ''))[:90]}",
            )
        values = parsed.get("values") if isinstance(parsed, dict) else None
        if not isinstance(values, list) or len(values) != len(cases):
            return Result("failed", reason="Invalid function result count")
        for i, (case, actual) in enumerate(zip(cases, values)):
            if canonical(actual) != canonical(case["expected"]):
                return Result(
                    "failed",
                    i,
                    f"Example {i + 1} expected {canonical(case['expected'])[:200]} got {canonical(actual)[:200]}",
                )
        return Result("passed", len(cases))
    except (
        isolated.Unavailable,
        isolated.InvalidBackend,
        OSError,
        TimeoutError,
        ValueError,
        RecursionError,
    ):
        return Result("unverified", reason="Docker or isolated result unavailable")


# One short-lived container per phase, independent process per example.
# No expected outputs, logs or prompts are sent into the container.
_BATCH = r"""
import sys,json,subprocess,os,time
os.chdir('/work')
batch=json.loads(sys.stdin.readline())
print("READY",flush=True)
results=[]
deadline=time.monotonic()+10
for job in batch:
    try:
        p=subprocess.run([sys.executable,'-I','-B','-c',CHILD],
            input=json.dumps(job).encode(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            timeout=max(.01,min(2,deadline-time.monotonic())))
        if p.returncode or len(p.stdout)>16384:raise ValueError()
        results.append(json.loads(p.stdout))
    except subprocess.TimeoutExpired:
        results.append({"error":"Timeout"})
    except Exception:
        results.append({"error":"InvalidResult"})
print(json.dumps(results),flush=True)
"""


class _Matrix(isolated.Runner):
    driver = "CHILD=" + repr(_CHILD) + "\n" + _BATCH

    def __init__(self, jobs):
        super().__init__()
        self.files = jobs


async def matrix(files, cases):
    """Return every failed example by card. Missing coverage must never look green."""
    if (
        not cases
        or set(files) != set(cases)
        or not set(cases) <= {"prepare", "report"}
        or any(not rows for rows in cases.values())
    ):
        raise isolated.Unavailable()
    tasks = [(k, i, c) for k, rows in cases.items() for i, c in enumerate(rows, 1)]
    batch = [
        {
            "files": {"prepare": files["prepare"]} if k == "prepare" else files,
            "card": k,
            "inputs": [c["data"]],
        }
        for k, i, c in tasks
    ]
    try:
        async with _Matrix(batch) as guest:
            async with asyncio.timeout(15):
                outputs = json.loads(await guest.proc.stdout.readline())
        if not isinstance(outputs, list) or len(outputs) != len(tasks):
            raise isolated.Unavailable()
        problems = {k: [] for k in cases}
        for (k, i, c), result in zip(tasks, outputs):
            if not isinstance(result, dict):
                raise isolated.Unavailable()
            if "error" in result:
                problems[k].append(
                    f"Example {i}: {str(result['error'])[:50]} at line {str(result.get('line', 0))[:8]} {str(result.get('detail', ''))[:100]}"
                )
                continue
            vals = result.get("values")
            if not isinstance(vals, list) or len(vals) != 1:
                raise isolated.Unavailable()
            expected, got = canonical(c["expected"]), canonical(vals[0])
            if expected != got:
                problems[k].append(
                    f"Example {i}: expected {expected[:160]}, got {got[:160]}"
                )
        return problems
    except (OSError, TimeoutError, ValueError, RecursionError, isolated.InvalidBackend):
        raise isolated.Unavailable() from None
