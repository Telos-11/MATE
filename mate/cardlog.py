"""Separate per-experiment SQLite journal. No migrations of the user's live chat DB."""

import json
import sqlite3
import time
from pathlib import Path

from .cardproviders import Hold
from .codecheck import canonical


class Journal:
    def __init__(self, path: Path, settings):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS events(
             id INTEGER PRIMARY KEY, brief TEXT, arm TEXT, step TEXT, kind TEXT, model TEXT,
             version TEXT, online INTEGER, started REAL, seconds REAL, status TEXT,
             incoming INTEGER, outgoing INTEGER, cached INTEGER, usage_percent REAL,
             payload TEXT, reply TEXT, reason TEXT, UNIQUE(brief,arm,step));
          CREATE TABLE IF NOT EXISTS results(
             brief TEXT,arm TEXT,status TEXT,reason TEXT,seconds REAL,
             checks INTEGER, files TEXT, human_edits INTEGER DEFAULT 0, PRIMARY KEY(brief,arm));
        """)
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO config VALUES(1,?)", (canonical(settings),)
            )
        if self.db.execute("SELECT value FROM config").fetchone()[0] != canonical(
            settings
        ):
            self.db.close()
            raise Hold("Configuration changed. Start a separate comparison.")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def read(self, key, step):
        return self.db.execute(
            "SELECT * FROM events WHERE brief=? AND arm=? AND step=?", (*key, step)
        ).fetchone()

    def events(self, key):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM events WHERE brief=? AND arm=? ORDER BY id", key
            )
        ]

    def pin(self, model, version):
        previous = self.db.execute(
            "SELECT 1 FROM events WHERE kind='call' AND model=? AND version<>? LIMIT 1",
            (model, version),
        ).fetchone()
        if previous:
            raise Hold("Model version changed. Start a separate comparison.")

    def begin(
        self,
        key,
        step,
        kind,
        payload,
        *,
        model="",
        version="",
        online=False,
        percent=None,
        limits=(0, 0),
    ):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if kind == "call":
                self.pin(model, version)
                n = self.db.execute(
                    "SELECT COUNT(*) FROM events WHERE brief=? AND arm=? AND kind='call' AND online=?",
                    (*key, int(online)),
                ).fetchone()[0]
                if n >= limits[int(online)]:
                    raise Hold("Approved request maximum reached")
            self.db.execute(
                """INSERT INTO events(brief,arm,step,kind,model,version,online,
            started,status,payload,usage_percent) VALUES(?,?,?,?,?,?,?,?,'pending',?,?)""",
                (
                    *key,
                    step,
                    kind,
                    model,
                    version,
                    int(online),
                    time.time(),
                    canonical(payload),
                    percent,
                ),
            )

    def finish(self, key, step, status, seconds, reply="", reason="", metrics=None):
        with self.db:
            res = self.db.execute(
                """UPDATE events SET status=?,seconds=?,reply=?,reason=?,
             incoming=?,outgoing=?,cached=? WHERE brief=? AND arm=? AND step=? AND status='pending'""",
                (
                    status,
                    seconds,
                    reply,
                    reason,
                    *(metrics or (None, None, None)),
                    *key,
                    step,
                ),
            )
            if res.rowcount != 1:
                raise Hold("Journal changed while running")

    def completed(self, key):
        return self.db.execute(
            "SELECT * FROM results WHERE brief=? AND arm=?", key
        ).fetchone()

    def record(self, key, status, reason, files, checks, elapsed):
        with self.db:
            self.db.execute(
                "INSERT INTO results(brief,arm,status,reason,seconds,checks,files) VALUES(?,?,?,?,?,?,?)",
                (*key, status, reason, elapsed, checks, canonical(files)),
            )

    def summary(self, key):
        result = self.completed(key)
        rows = self.events(key)
        locked = self.read(key, "public.lock")
        blind = self.read(key, "independent")
        stats = {
            "brief": key[0],
            "arm": key[1],
            "status": result["status"]
            if result
            else (
                "unverified"
                if rows and rows[-1]["status"] == "unverified"
                else "incomplete"
            ),
            "seconds": round(result["seconds"], 2) if result else None,
            "reason": result["reason"]
            if result
            else (rows[-1]["reason"] if rows else ""),
            "human_edits": result["human_edits"] if result else None,
            "checks": result["checks"] if result else 0,
        }
        for mode, label in [(1, "paid"), (0, "local")]:
            part = [e for e in rows if e["kind"] == "call" and e["online"] == mode]
            stats[label + "_requests"] = len(part)
            for field in (
                ["incoming", "outgoing", "cached"] if mode else ["incoming", "outgoing"]
            ):
                vals = [e[field] for e in part]
                stats[label + "_" + field] = sum(vals) if None not in vals else None
        if locked:
            stats["public_passed"] = locked["status"] == "passed"
            stats["hidden_failed"] = None
            stats["wrong_answers"] = None
            stats["execution_errors"] = None
            if blind and blind["status"] in ("passed", "failed"):
                issues = [
                    s for group in json.loads(blind["reply"]).values() for s in group
                ]
                stats["hidden_failed"] = blind["status"] == "failed"
                stats["wrong_answers"] = issues.count("wrong answer")
                stats["execution_errors"] = issues.count("execution error")
        return stats

    def measured(self, task_type, choices):
        # Do not blame a worker for a different card, an untested result or an outage.
        wins = {model: [0, 0] for model in choices}
        for row in self.db.execute("""SELECT e.model,e.payload,e.status,b.status AS blind FROM events e
            JOIN results r ON r.brief=e.brief AND r.arm=e.arm
            LEFT JOIN events b ON b.brief=e.brief AND b.arm=e.arm
              AND b.step=replace(e.step,'.result','.blind')
            WHERE e.kind='card' AND r.status IN ('passed','failed')"""):
            p = json.loads(row["payload"])
            if row["model"] not in wins or p["task_type"] != task_type:
                continue
            if row["status"] == "passed" and row["blind"] is None:
                continue
            score = wins[row["model"]]
            score[1] += 1
            if row["blind"] == "passed" and p["attempts"] == 1:
                score[0] += 1
        return wins
