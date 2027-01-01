import ast
import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager

from . import repair
from .domain import Problem, Quota, RequestPlan, object_reply
from .manager import file_plan

ACTIVE = ("queued", "running")
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
 id TEXT PRIMARY KEY, chat TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
 state TEXT NOT NULL, request TEXT NOT NULL, budget INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0,
 answer TEXT NOT NULL DEFAULT '', files TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '',
 CHECK(used BETWEEN 0 AND budget)
);
CREATE INDEX IF NOT EXISTS by_chat ON runs(chat,created);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_per_chat ON runs(chat) WHERE state IN ('queued','running');
CREATE TABLE IF NOT EXISTS steps(
 id INTEGER PRIMARY KEY, run TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
 title TEXT NOT NULL, member INTEGER, started REAL NOT NULL, ended REAL,
 state TEXT NOT NULL, note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS step_order ON steps(run,id);
CREATE TABLE IF NOT EXISTS recovery(
 run TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE, wake REAL, automatic INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS checkpoints(
 run TEXT NOT NULL REFERENCES recovery(run) ON DELETE CASCADE, name TEXT NOT NULL,
 reply TEXT NOT NULL, actor INTEGER NOT NULL, PRIMARY KEY(run,name)
);
CREATE TABLE IF NOT EXISTS attempts(
 step INTEGER PRIMARY KEY REFERENCES steps(id) ON DELETE CASCADE, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approved_retries(
 step INTEGER PRIMARY KEY REFERENCES steps(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS step_metrics(
 step INTEGER PRIMARY KEY REFERENCES steps(id) ON DELETE CASCADE,
 prompt_tokens INTEGER NOT NULL, generated_tokens INTEGER NOT NULL, output_cap INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews(
 run TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value BLOB NOT NULL);
"""


class Store:
    def __init__(self, path):
        self.path = path
        with self.tx(None) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
        with self.tx() as c:
            c.execute(
                "UPDATE runs SET state='interrupted',error='MATE closed during this request. An unfinished call may have been charged.' WHERE state IN ('queued','running')"
            )
            c.execute(
                "UPDATE steps SET state='interrupted', ended=? WHERE state='running'",
                (time.time(),),
            )

    @contextmanager
    def tx(self, write=True):
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA foreign_keys=ON")
            if write is not None:
                c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def setting(self, key):
        with self.tx(False) as c:
            row = c.execute(
                "SELECT value FROM settings WHERE name=?", (key,)
            ).fetchone()
            return row[0] if row else None

    def local_history(self):
        from .manager import stats

        with self.tx(False) as c:
            return stats(
                c.execute("""
                SELECT json_extract(r.request,'$.members['||s.member||'].model'),
                       s.title,s.state,instr(lower(s.note),'output limit')>0,m.generated_tokens
                FROM steps s JOIN runs r ON r.id=s.run
                LEFT JOIN step_metrics m ON m.step=s.id
                WHERE s.member >= 0 AND s.state IN ('done','failed')
                AND json_extract(r.request,'$.members['||s.member||'].provider')='ollama'
                ORDER BY s.id DESC LIMIT 240
            """)
            )

    def save(self, key, value):
        with self.tx() as c:
            if value is None:
                c.execute("DELETE FROM settings WHERE name=?", (key,))
            else:
                c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, value))

    def submit(self, plan):
        rid = str(plan.id)
        chat = str(plan.chat or plan.id)
        payload = plan.model_dump_json()
        with self.tx() as c:
            existing = c.execute(
                "SELECT request FROM runs WHERE id=?", (rid,)
            ).fetchone()
            if existing:
                if (
                    existing[0] != payload
                    and RequestPlan.model_validate_json(existing[0]) != plan
                ):
                    raise Problem("This request ID is already in use.")
                return False
            if (
                plan.chat
                and not c.execute("SELECT 1 FROM runs WHERE chat=?", (chat,)).fetchone()
            ):
                raise Problem("Conversation not found.")
            if plan.chat and plan.mode != "ask":
                # SQLite serializes inserts. Use their order across every chat query
                # so a clock correction cannot make an older version current again.
                latest = c.execute(
                    "SELECT id, json_extract(request,'$.mode') FROM runs "
                    "WHERE chat=? AND state='done' AND files!='{}' ORDER BY rowid DESC LIMIT 1",
                    (chat,),
                ).fetchone()
                if (latest or plan.revise_from) and (
                    not latest
                    or str(plan.revise_from) != latest[0]
                    or plan.mode != latest[1]
                ):
                    raise Problem(
                        "Request changes on the latest project version and review again."
                    )
            if c.execute(
                "SELECT 1 FROM runs WHERE chat=? AND state='paused'", (chat,)
            ).fetchone():
                raise Problem("Continue or stop the paused request first.")
            if (
                c.execute(
                    "SELECT count(*) FROM runs WHERE state IN ('queued','running')"
                ).fetchone()[0]
                >= 6
            ):
                raise Problem("Six requests are active. Wait for a request to finish.")
            now = time.time()
            try:
                c.execute(
                    "INSERT INTO runs(id,chat,created,updated,state,request,budget) VALUES(?,?,?,?,'queued',?,?)",
                    (rid, chat, now, now, payload, plan.limit),
                )
                if not plan.native:
                    c.execute("INSERT INTO recovery(run) VALUES(?)", (rid,))
            except sqlite3.IntegrityError:
                raise Problem("This conversation is already working.") from None
            return True

    def history(self):
        with self.tx(False) as c:
            return [
                dict(row)
                for row in c.execute("""
            WITH ordered AS (
                SELECT chat, state, created, id, rowid AS sequence,
                first_value(substr(json_extract(request,'$.prompt'),1,76)) OVER(PARTITION BY chat ORDER BY rowid) title,
                row_number() OVER(PARTITION BY chat ORDER BY rowid DESC) AS pos FROM runs)
            SELECT chat,state,created,id,title FROM ordered WHERE pos=1 ORDER BY sequence DESC""")
            ]

    def conversation(self, chat):
        with self.tx(False) as c:
            rows = []
            for row in c.execute(
                "SELECT * FROM runs WHERE chat=? ORDER BY rowid", (chat,)
            ):
                obj = dict(row)
                obj["request"] = json.loads(row["request"])
                obj["files"] = list(json.loads(row["files"]))
                review = c.execute(
                    "SELECT data FROM reviews WHERE run=?", (row["id"],)
                ).fetchone()
                if review:
                    obj["review"] = json.loads(review[0])
                obj["steps"] = [
                    dict(i)
                    for i in c.execute(
                        """SELECT s.*,m.prompt_tokens,m.generated_tokens,m.output_cap FROM steps s
                           LEFT JOIN step_metrics m ON m.step=s.id WHERE s.run=? ORDER BY s.id""",
                        (row["id"],),
                    )
                ]
                rows.append(obj)
            if rows and rows[-1]["state"] in ("paused", "interrupted"):
                obj = rows[-1]
                info = self._recovery(c, obj)
                if info:
                    obj.update(info)
            return rows

    @staticmethod
    def _legacy_errors(c, rid, members):
        """Only inspect saved local source. Never run a file or alter a checkpoint on read."""
        for key, raw, actor in c.execute(
            "SELECT name,reply,actor FROM checkpoints WHERE run=? AND name NOT LIKE 'archived/%'",
            (rid,),
        ):
            slot = key.split("/", 1)[0]
            if (
                not slot.isdigit()
                or not 0 < int(slot) < len(members)
                or members[int(slot)]["provider"] != "ollama"
            ):
                continue
            try:
                files = object_reply(raw)
            except Problem:
                continue
            broken = []
            for name, source in files.items():
                if name.endswith(".py") and isinstance(source, str):
                    try:
                        ast.parse(source)
                    except (SyntaxError, ValueError, RecursionError):
                        broken.append(name)
            if broken:
                yield key, actor, files, broken

    @staticmethod
    def _recovery(c, row):
        rid = row["id"]
        meta = c.execute(
            "SELECT wake,automatic FROM recovery WHERE run=?", (rid,)
        ).fetchone()
        if meta is None:
            return None
        saved = c.execute(
            "SELECT count(*) FROM checkpoints WHERE run=? AND name NOT LIKE 'archived/%'",
            (rid,),
        ).fetchone()[0]
        pending = Store._pending(c, row["id"])
        if pending:
            _, _, _, proposal = pending
            return {
                "batch_repair": {**proposal, "spent": Store._spent(c, row["id"])},
                "saved_steps": saved,
                "can_resume": False,
                "resume_at": None,
            }
        members = row["request"]["members"]
        expected = len(members) + 1 if len(members) > 1 else 1
        if row["request"].get("local_review"):
            expected -= 1
        split = {}
        repair = []
        if row["request"]["mode"] == "code" and members[0]["provider"] == "codex":
            repair = sorted(
                name
                for *_, broken in Store._legacy_errors(c, rid, members)
                for name in broken
            )
            expected += len(repair)
            lead = c.execute(
                "SELECT reply FROM checkpoints WHERE run=? AND name='0/1/Assign specialist work'",
                (rid,),
            ).fetchone()
            if lead:
                keys = {
                    r[0]
                    for r in c.execute(
                        "SELECT name FROM checkpoints WHERE run=?", (rid,)
                    )
                }
                try:
                    split = file_plan(members, object_reply(lead[0])["tasks"], keys)
                except (Problem, KeyError, IndexError, TypeError):
                    # A pre-validation checkpoint from an older build.
                    pass
                expected += sum(len(names) - 1 for names in split.values())
        extra = max(0, row["used"] + max(1, expected - saved) - row["budget"])
        blocked = None
        if row["request"].get("protect_credits"):
            # Only an unfinished lead assignment may receive another approval.
            blocked = c.execute(
                """
                SELECT s.id FROM steps s JOIN attempts a ON s.id=a.step
                WHERE s.run=? AND s.member=0 AND s.state IN ('failed','interrupted')
                AND NOT EXISTS (SELECT 1 FROM checkpoints WHERE run=s.run AND name=a.name)
                AND NOT EXISTS (SELECT 1 FROM approved_retries WHERE step=s.id)
                ORDER BY s.id DESC LIMIT 1""",
                (rid,),
            ).fetchone()
        return {
            **({"retry_online": blocked[0]} if blocked else {}),
            "saved_steps": saved,
            **({"repair_files": repair} if repair else {}),
            **({"file_count": sum(map(len, split.values()))} if split else {}),
            "extra": extra,
            "can_resume": row["budget"] + extra <= 18,
            "resume_at": meta["wake"]
            if not repair and not blocked and not extra and meta["automatic"] < 3
            else None,
        }

    def used_calls(self, rid):
        with self.tx(False) as c:
            return c.execute("SELECT used FROM runs WHERE id=?", (rid,)).fetchone()[0]

    def progress(self, rid):
        with self.tx(False) as c:
            saved = {
                r["name"]: (r["reply"], r["actor"])
                for r in c.execute(
                    "SELECT * FROM checkpoints WHERE run=? AND name NOT LIKE 'archived/%'",
                    (rid,),
                )
            }
            history = {}
            for r in c.execute(
                "SELECT name,member FROM attempts JOIN steps ON step=id WHERE run=? AND state IN ('failed','interrupted') ORDER BY id",
                (rid,),
            ):
                history.setdefault(r[0], []).append(r[1])
            return saved, history

    def last_check(self, rid, key):
        with self.tx(False) as c:
            row = c.execute(
                "SELECT note FROM attempts JOIN steps ON step=id WHERE run=? AND name=? AND state='failed' ORDER BY id DESC LIMIT 1",
                (rid, key),
            ).fetchone()
            if row and row[0].startswith(
                ("Browser test failed. ", "The isolated server could not ")
            ):
                return row[0][:320]
            return ""

    def backend_progress(self, rid, key):
        # A backend that made it to a later check has already passed earlier checks.
        stages = (
            "return an empty",
            "save each",
            "change just",
            "delete only",
            "keep saved",
        )
        best = {}
        with self.tx(False) as c:
            for actor, note in c.execute(
                "SELECT member,note FROM attempts JOIN steps ON step=id WHERE run=? AND name=? AND state='failed'",
                (rid, key),
            ):
                for score, stage in enumerate(stages, 1):
                    if note.startswith("The isolated server could not " + stage):
                        best[actor] = max(best.get(actor, 0), score)
        return best

    def pause(self, rid, reason, wake=None):
        with self.tx() as c:
            if c.execute(
                "UPDATE runs SET state='paused',error=?,updated=? WHERE id=? AND state='running'",
                (reason, time.time(), rid),
            ).rowcount:
                c.execute("UPDATE recovery SET wake=? WHERE run=?", (wake, rid))

    def due(self):
        with self.tx(False) as c:
            return [
                r[0]
                for r in c.execute(
                    """
                SELECT run FROM recovery JOIN runs ON run=id
                WHERE state='paused' AND wake<=? AND automatic<3 AND used<budget
                AND budget-used+(SELECT count(*) FROM checkpoints WHERE checkpoints.run=runs.id)
                  >= CASE json_array_length(request,'$.members') WHEN 1 THEN 1 ELSE json_array_length(request,'$.members')+1 END
                  - COALESCE(json_extract(request,'$.local_review'),0)
                """,
                    (time.time(),),
                )
            ]

    def resume(
        self, rid, extra=0, *, automatic=False, retry_online=None, repair_files=None
    ):
        with self.tx() as c:
            row = c.execute(
                "SELECT * FROM runs WHERE id=? AND state IN ('paused','interrupted') AND id=(SELECT id FROM runs WHERE chat=(SELECT chat FROM runs WHERE id=?) ORDER BY rowid DESC LIMIT 1)",
                (rid, rid),
            ).fetchone()
            if not row:
                raise Problem("This request is no longer waiting.")
            info = self._recovery(c, {**row, "request": json.loads(row["request"])})
            if (
                not info
                or not info["can_resume"]
                or extra != info["extra"]
                or info.get("retry_online") != retry_online
                or info.get("repair_files") != repair_files
                or (
                    automatic
                    and (not info["resume_at"] or info["resume_at"] > time.time())
                )
            ):
                raise Problem("Review the remaining allowance before continuing.")
            if (
                c.execute(
                    "SELECT count(*) FROM runs WHERE state IN ('running','queued')"
                ).fetchone()[0]
                >= 6
            ):
                raise Problem("Wait for a request to finish.")
            plan = RequestPlan.model_validate_json(row["request"])
            if repair_files:
                # Keep the old response until publication. Reuse all valid siblings.
                members = json.loads(row["request"])["members"]
                for key, actor, files, broken in list(
                    self._legacy_errors(c, rid, members)
                ):
                    c.execute(
                        "UPDATE checkpoints SET name='archived/'||name WHERE run=? AND name=?",
                        (rid, key),
                    )
                    c.execute(
                        """UPDATE steps SET state='failed',note='Saved Python did not pass syntax checks.'
                                 WHERE run=? AND state='done' AND id IN (SELECT step FROM attempts WHERE name=?)""",
                        (rid, key),
                    )
                    slot = int(key.split("/")[0])
                    lead = c.execute(
                        "SELECT reply FROM checkpoints WHERE run=? AND name='0/1/Assign specialist work'",
                        (rid,),
                    ).fetchone()
                    owned = next(
                        t["owns"]
                        for t in object_reply(lead[0])["tasks"]
                        if t["slot"] == slot
                    )
                    for visit, name in enumerate(owned, 1):
                        if name in files and name not in broken:
                            c.execute(
                                "INSERT INTO checkpoints VALUES(?,?,?,?)",
                                (
                                    rid,
                                    f"{slot}/{visit}/{name}",
                                    json.dumps({name: files[name]}),
                                    actor,
                                ),
                            )
            if retry_online is not None:
                c.execute("INSERT INTO approved_retries VALUES(?)", (retry_online,))
            plan.limit = row["budget"] + extra
            c.execute(
                "UPDATE recovery SET wake=NULL,automatic=automatic+? WHERE run=?",
                (int(automatic), rid),
            )
            c.execute(
                "UPDATE runs SET state='queued',error='',budget=?,updated=? WHERE id=?",
                (plan.limit, time.time(), rid),
            )
            return plan

    def context(self, chat):
        with self.tx(False) as c:
            last = c.execute(
                "SELECT files FROM runs WHERE chat=? AND state='done' AND files!='{}' ORDER BY rowid DESC LIMIT 1",
                (chat,),
            ).fetchone()
            rows = c.execute(
                "SELECT request,answer FROM runs WHERE chat=? AND state='done' ORDER BY rowid DESC LIMIT 6",
                (chat,),
            )
            messages = [
                {
                    "user": json.loads(r["request"])["prompt"][:1800],
                    "brief": json.loads(r["request"]).get("brief", {}),
                    "reply": r["answer"][:2400],
                }
                for r in rows
            ]
        return messages[::-1], json.loads(last[0]) if last else {}

    def artifact(self, rid):
        with self.tx(False) as c:
            row = c.execute(
                "SELECT request,files FROM runs WHERE id=? AND state='done' AND files!='{}'",
                (rid,),
            ).fetchone()
            if not row:
                raise Problem("No completed files for this request.")
            return json.loads(row[0])["mode"], json.loads(row[1])

    def test_plan(self, rid):
        with self.tx(False) as c:
            row = c.execute("SELECT data FROM reviews WHERE run=?", (rid,)).fetchone()
            return json.loads(row[0]).get("probe") if row else None

    def build_report(self, rid):
        """Recompute file fingerprints without copying prompts, paths outside the project or replies."""
        with self.tx(False) as c:
            row = c.execute(
                """SELECT request,files,budget,data FROM runs JOIN reviews ON run=runs.id
                              WHERE runs.id=? AND state='done' AND files!='{}'""",
                (rid,),
            ).fetchone()
            if row is None:
                raise Problem("This version has no completed build report.")
            request = json.loads(row["request"])
            review = json.loads(row["data"])
            actors = [
                {
                    "model": m["model"],
                    "provider": m["provider"],
                    "accepted": 0,
                    "attempts": 0,
                }
                for m in request["members"]
            ]
            usage = {"local": 0, "online": 0, "failed": 0, "limit": row["budget"]}
            for slot, state in c.execute(
                "SELECT member,state FROM steps WHERE run=?", (rid,)
            ):
                if slot is None or not 0 <= slot < len(actors):
                    continue
                actor = actors[slot]
                actor["attempts"] += 1
                actor["accepted"] += int(state == "done")
                usage[
                    "local"
                    if actor["provider"] in {"ollama", "claude_local", "copilot_local"}
                    else "online"
                ] += 1
                usage["failed"] += int(state in {"failed", "interrupted"})
            runtime = review.get("browser") or {}
            hashes = {
                k: hashlib.sha256(v.encode()).hexdigest()
                for k, v in json.loads(row["files"]).items()
            }
            recorded = review.get("file_digests")
            return {
                "format": "mate-build-report-v1",
                "mode": request["mode"],
                "usage": usage,
                "participants": actors,
                "usage_unit": "MATE requests, not provider billing units",
                "skills_enabled": bool(review.get("skill_pack")),
                "advisory_score": review.get("overall"),
                "local_review": bool(request.get("local_review")),
                "source_checks": review.get("checks", []),
                "public_checks": {
                    key: value
                    for key, value in (review.get("public_checks") or {}).items()
                    if key
                    in (
                        "source_issues",
                        "sql",
                        "backend_checks",
                        "rejected",
                        "unavailable",
                    )
                }
                if recorded == hashes
                else {},
                "runtime": {
                    k: runtime[k]
                    for k in ("status", "checks", "issues", "widths", "isolated")
                    if k in runtime
                },
                "scope": "Original build only. Rechecks and later versions are separate.",
                "hash_algorithm": "SHA-256",
                "files": hashes,
                "matches_review": recorded == hashes if recorded else None,
            }

    def start(self, rid):
        with self.tx() as c:
            return c.execute(
                "UPDATE runs SET state='running' WHERE id=? AND state='queued'", (rid,)
            ).rowcount

    @staticmethod
    def _spent(c, rid):
        # Approved retries do not erase a repair. The marker survives recovery cleanup.
        return (
            c.execute(
                "SELECT 1 FROM steps s JOIN attempts a ON a.step=s.id WHERE s.run=? AND a.name=?",
                (rid, repair.MARKER),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _pending(c, rid):
        row = c.execute(
            """SELECT request,reply FROM runs JOIN checkpoints ON run=id
               WHERE id=? AND name=? AND state IN ('paused','interrupted')""",
            (rid, repair.PENDING),
        ).fetchone()
        if not row:
            return None
        plan = RequestPlan.model_validate_json(row["request"])
        snapshot = json.loads(row["reply"])
        files, review = snapshot["files"], snapshot["review"]
        proposal = repair.proposal(plan, files, review)
        if not proposal:
            raise Problem("This draft is no longer eligible for repair.")
        return plan, files, review, proposal

    def offer_repair(self, plan, files, review):
        """Persist a private draft. Merely offering a repair does not reserve a call."""
        rid = str(plan.id)
        snapshot = repair.public_snapshot(files, review)
        if snapshot["file_digests"] != review.get("file_digests"):
            return False
        if not repair.proposal(plan, files, snapshot):
            return False
        with self.tx() as c:
            if self._spent(c, rid):
                return False
            if plan.protect_credits:
                count = c.execute(
                    """SELECT count(*) FROM steps JOIN attempts ON step=id WHERE run=? AND member=0
                       AND NOT EXISTS (SELECT 1 FROM approved_retries WHERE step=steps.id)""",
                    (rid,),
                ).fetchone()[0]
                if count >= 2:
                    return False
            updated = c.execute(
                """UPDATE runs SET state='paused',updated=?,error='Public checks failed. Review one optional Codex repair.'
                   WHERE id=? AND state='running' AND used<budget""",
                (time.time(), rid),
            )
            if not updated.rowcount:
                return False
            c.execute("UPDATE recovery SET wake=NULL WHERE run=?", (rid,))
            c.execute(
                "INSERT INTO checkpoints VALUES(?,?,?,0)",
                (rid, repair.PENDING, json.dumps({"files": files, "review": snapshot})),
            )
            return True

    @classmethod
    def _decision(cls, c, rid, digest, approve):
        pending = cls._pending(c, rid)
        if not pending or digest != pending[3]["digest"] or type(approve) is not bool:
            raise Problem("This repair is no longer available. Refresh the chat.")
        if approve and (not repair.eligible(pending[0]) or cls._spent(c, rid)):
            raise Quota("This batch cannot send another repair.")
        return pending

    def repair_preflight(self, rid, digest):
        with self.tx(False) as c:
            return self._decision(c, rid, digest, True)[0]

    def decide_repair(self, rid, digest, approve):
        """BEGIN IMMEDIATE covers consent, the attempt marker and budget debit."""
        with self.tx() as c:
            plan, files, review, proposal = self._decision(c, rid, digest, approve)
            if not c.execute(
                """UPDATE runs SET state='running',updated=?,error=''
                   WHERE id=? AND rowid=(SELECT max(rowid) FROM runs WHERE chat=?)""",
                (time.time(), rid, str(plan.chat or plan.id)),
            ).rowcount:
                raise Problem("Only the latest waiting version can be repaired.")
            step = None
            if approve:
                step = self._reserve(
                    c,
                    rid,
                    "Repair public failures",
                    0,
                    repair.MARKER,
                    plan.protect_credits,
                )
            return plan, files, review, proposal, step

    def reserve(self, rid, title, member, *, name=None, protect=False):
        if name == repair.MARKER:
            raise Quota("Review the batch and approve the repair first.")
        with self.tx() as c:
            return self._reserve(c, rid, title, member, name, protect)

    @staticmethod
    def _reserve(c, rid, title, member, name, protect):
        if protect and member == 0:
            local_review = c.execute(
                "SELECT json_extract(request,'$.local_review') FROM runs WHERE id=?",
                (rid,),
            ).fetchone()
            if (
                local_review
                and local_review[0]
                and name != "0/1/Assign specialist work"
            ):
                raise Quota("Local review allows only the online planning step.")
            attempts = c.execute(
                "SELECT name FROM steps JOIN attempts ON step=id WHERE run=? AND member=0 AND NOT EXISTS (SELECT 1 FROM approved_retries WHERE step=steps.id)",
                (rid,),
            ).fetchall()
            if (
                not name
                or len(attempts) >= 2
                or any(a["name"] == name for a in attempts)
            ):
                raise Quota(
                    "Codex already attempted this step. Credit protection stopped another online request."
                )
        n = c.execute(
            "UPDATE runs SET used=used+1,updated=? WHERE id=? AND state='running' AND used<budget",
            (time.time(), rid),
        )
        if not n.rowcount:
            raise Quota("No calls remain or the run has stopped.")
        step = c.execute(
            "INSERT INTO steps(run,title,member,started,state) VALUES(?,?,?,?,'running')",
            (rid, title, member, time.time()),
        ).lastrowid
        if name:
            c.execute("INSERT INTO attempts VALUES(?,?)", (step, name))
        return step

    def result(self, step, state, note, *, reply=None, metrics=None):
        with self.tx() as c:
            updated = c.execute(
                "UPDATE steps SET state=?,ended=?,note=? WHERE id=? AND state='running'",
                (state, time.time(), note[:2400], step),
            )
            if updated.rowcount and metrics:
                c.execute(
                    "INSERT INTO step_metrics VALUES(?,?,?,?)",
                    (
                        step,
                        metrics["prompt_tokens"],
                        metrics["generated_tokens"],
                        metrics["output_cap"],
                    ),
                )
            if updated.rowcount and state == "done" and reply is not None:
                c.execute(
                    "INSERT INTO checkpoints SELECT run,name,?,member FROM steps JOIN attempts ON step=id WHERE id=?",
                    (reply, step),
                )

    def finish(self, rid, state, answer="", files=None, error="", *, review=None):
        with self.tx() as c:
            now = time.time()
            n = c.execute(
                """UPDATE runs SET state=?,updated=?,answer=?,files=?,error=?
                         WHERE id=? AND (state IN ('queued','running') OR (?='cancelled' AND state IN ('paused','interrupted')))""",
                (state, now, answer, json.dumps(files or {}), error, rid, state),
            )
            if n.rowcount:
                if state != "interrupted":
                    c.execute("DELETE FROM recovery WHERE run=?", (rid,))
                if state == "done" and review:
                    c.execute(
                        "INSERT INTO reviews(run,data) VALUES(?,?)",
                        (rid, json.dumps(review)),
                    )
                c.execute(
                    "UPDATE steps SET state='stopped',ended=? WHERE run=? AND state='running'",
                    (now, rid),
                )
            return n.rowcount

    def delete(self, chat):
        with self.tx() as c:
            if c.execute(
                "SELECT 1 FROM runs WHERE chat=? AND state IN ('running','queued')",
                (chat,),
            ).fetchone():
                raise Problem("Stop the current run before deleting this conversation.")
            c.execute("DELETE FROM runs WHERE chat=?", (chat,))
