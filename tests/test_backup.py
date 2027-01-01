"""Validate SQLite backup and restore using disposable data only."""

import sqlite3
from contextlib import closing
from uuid import uuid4

from mate.domain import Member, RequestPlan
from mate.store import Store


def test_restore_preserves_reviews_budget_and_attempts(tmp_path):
    original, backup, restored = (
        tmp_path / name for name in ("original", "backup", "restored")
    )
    store = Store(original)
    plan = RequestPlan(
        id=uuid4(),
        mode="build",
        prompt="Synthetic",
        limit=2,
        members=[Member(provider="ollama", model="sample")],
    )
    rid = str(plan.id)
    store.submit(plan)
    store.start(rid)
    store.result(store.reserve(rid, "Draft", 0, name="draft"), "done", "Saved")
    store.finish(
        rid,
        "done",
        "Synthetic",
        {"index.html": "<main>Test</main>"},
        review={"checks": ["File paths and size"]},
    )
    expected = store.conversation(rid), store.build_report(rid)
    with (
        closing(sqlite3.connect(original)) as src,
        closing(sqlite3.connect(backup)) as dst,
    ):
        src.backup(dst)
    store.delete(rid)
    assert not store.conversation(rid)
    with (
        closing(sqlite3.connect(backup)) as src,
        closing(sqlite3.connect(restored)) as dst,
    ):
        src.backup(dst)
        assert dst.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not dst.execute("PRAGMA foreign_key_check").fetchall()
        assert dst.execute("SELECT name FROM attempts").fetchall() == [("draft",)]
    recovered = Store(restored)
    assert (recovered.conversation(rid), recovered.build_report(rid)) == expected
