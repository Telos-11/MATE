"""Check generated schemas only in the existing pinned, offline Docker guest."""

import json

from . import isolated
from .domain import BadOutput, Correctable

UNAVAILABLE = (
    "SQL was not tested. Start Docker Desktop with Linux containers, "
    "check the pinned Python image in the README, then select Test in Docker."
)

# Fixed code only. The schema arrives separately as a JSON value on stdin.
_DRIVER = r"""
import base64, json, sqlite3, sys, time
from contextlib import closing

class BadOutput(Exception): pass
class Correctable(BadOutput): pass

# This is deliberately a schema loader, not a general SQL runner. SQLite writes
# sqlite_master and reindexes as part of ordinary CREATE TABLE and CREATE INDEX.
_DDL = {
    sqlite3.SQLITE_CREATE_TABLE,
    sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_REINDEX,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_TRANSACTION,
}
_FUNCTIONS = {
    "abs",
    "coalesce",
    "current_date",
    "current_time",
    "current_timestamp",
    "date",
    "datetime",
    "ifnull",
    "instr",
    "json_valid",
    "length",
    "lower",
    "ltrim",
    "max",
    "min",
    "nullif",
    "round",
    "rtrim",
    "strftime",
    "substr",
    "time",
    "trim",
    "typeof",
    "unixepoch",
    "upper",
}


def _authorize(action, arg1, arg2, database, _trigger):
    if database not in (None, "main"):
        return sqlite3.SQLITE_DENY
    allowed = (
        action in _DDL
        or (
            action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE)
            and arg1 == "sqlite_master"
        )
        or (
            action == sqlite3.SQLITE_PRAGMA
            and arg1.lower() == "foreign_keys"
            and (arg2 or "").lower() in {"1", "on", "true", "yes"}
        )
        or (action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _FUNCTIONS)
    )
    return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY


def check_schema(source):
    deadline = time.monotonic() + 1.0
    ticks = 0

    def interrupted():
        nonlocal ticks
        ticks += 1
        return ticks > 5000 or time.monotonic() >= deadline

    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 512_000)
            db.setlimit(sqlite3.SQLITE_LIMIT_VDBE_OP, 20_000)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 128)
            db.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 64)
            db.executescript(
                "PRAGMA temp_store=MEMORY; PRAGMA trusted_schema=OFF;"
                "PRAGMA foreign_keys=ON; PRAGMA max_page_count=1024;"
            )
            db.set_progress_handler(interrupted, 100)
            db.set_authorizer(_authorize)
            db.executescript(source)
            if db.in_transaction:
                raise BadOutput("Finish the transaction in schema.sql with COMMIT.")
            # Startup loads the schema on the existing database. Reapply it under
            # the same restrictions and shared execution budget, without a reset.
            try:
                db.executescript(source)
            except sqlite3.Error:
                raise BadOutput(
                    "schema.sql failed on the second startup. Use IF NOT EXISTS for every table and index."
                ) from None
            if db.in_transaction:
                raise BadOutput("Finish the transaction in schema.sql with COMMIT.")
            db.set_authorizer(None)
            count = db.execute(
                "SELECT count(*) FROM sqlite_schema WHERE type='table' "
                "AND name NOT GLOB 'sqlite_*'"
            ).fetchone()[0]
            if interrupted():
                raise BadOutput("schema.sql exceeded the schema check time limit.")
            if not count:
                raise BadOutput(
                    "schema.sql must create at least one application table."
                )
            return count
    except sqlite3.OperationalError as exc:
        if "check" in str(exc).lower() and "syntax" in str(exc).lower():
            raise Correctable(
                "SQLite rejected a CHECK constraint. Put each CHECK inside the table definition next to its column, before the closing parenthesis."
            ) from None
        raise BadOutput(
            "schema.sql failed the in-memory SQLite check. Define only tables and indexes without inserting data."
        ) from None
    except (sqlite3.Error, MemoryError, ValueError):
        raise BadOutput(
            "schema.sql failed the in-memory SQLite check. Define only tables and indexes without inserting data."
        ) from None

source = json.loads(sys.stdin.readline())["schema"]
print("READY", flush=True)
sys.stdin.readline()
try:
    value = {"tables": check_schema(source)}
except BadOutput as exc:
    value = {"error": str(exc), "correctable": isinstance(exc, Correctable)}
payload = base64.b64encode(json.dumps(value).encode()).decode()
print(json.dumps([200, "application/json", payload]), flush=True)
"""


class _Schema(isolated.Runner):
    driver = _DRIVER

    def __init__(self, schema):
        super().__init__()
        self.files = {"schema": schema}


async def check(schema):
    """Return a positive table count, or distinguish rejection from missing evidence."""
    if not isinstance(schema, str) or len(schema.encode()) > 320000:
        raise BadOutput("Invalid schema.sql size or type.")
    try:
        async with _Schema(schema) as guest:
            code, mime, data = await guest.request("POST", "/validate")
            if code != 200 or mime != "application/json":
                raise isolated.Unavailable()
            result = json.loads(data)
    except (OSError, TimeoutError, ValueError, TypeError, isolated.InvalidBackend):
        raise isolated.Unavailable() from None
    if isinstance(result, dict):
        count = result.get("tables")
        if set(result) == {"tables"} and type(count) is int and count > 0:
            return count
        if set(result) == {"error", "correctable"} and isinstance(result["error"], str):
            error = Correctable if result["correctable"] else BadOutput
            raise error(result["error"])
    raise isolated.Unavailable()


def description(count):
    return f"SQLite schema applied twice to the same in-memory database ({count} {'table' if count == 1 else 'tables'})"


async def evidence(schema):
    try:
        count = await check(schema)
    except isolated.Unavailable:
        return {"status": "UNVERIFIED", "reason": UNAVAILABLE}
    except BadOutput as exc:
        return {"status": "FAILED", "reason": str(exc)}
    return {"status": "PASSED", "tables": count}
