from __future__ import annotations

import sqlite3
from pathlib import Path

from resolve import audit
from resolve.db import Database
from resolve.seed import ensure_seeded


def test_startup_preserves_partial_existing_support_data(tmp_path: Path) -> None:
    db = Database(tmp_path / "partial.db")
    db.init_schema()
    audit.record(
        db,
        actor="operator",
        tool="existing_event",
        arguments={"keep": True},
        outcome="ok",
        detail={"preserve": "me"},
    )

    ensure_seeded(db)
    ensure_seeded(db)

    assert audit.recent(db, 1)[0]["tool"] == "existing_event"
    assert audit.recent(db, 1)[0]["detail"] == '{"preserve":"me"}'
    assert db.query_one("SELECT id FROM gtm_clients WHERE id='northstar-revops'")
    # Startup does not invoke the destructive support-fixture reset on a partially populated DB.
    assert db.query("SELECT id FROM customers") == []


def test_additive_migration_preserves_rows_and_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, status TEXT NOT NULL,
                pending_results TEXT, created_at TEXT NOT NULL
            );
            CREATE TABLE approvals (
                id TEXT PRIMARY KEY, conversation_id TEXT, customer_id TEXT NOT NULL,
                tool_name TEXT NOT NULL, arguments TEXT NOT NULL, summary TEXT NOT NULL,
                status TEXT NOT NULL, result TEXT, decided_by TEXT, note TEXT,
                created_at TEXT NOT NULL, decided_at TEXT
            );
            CREATE TABLE audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, actor TEXT NOT NULL,
                customer_id TEXT, conversation_id TEXT, tool TEXT NOT NULL,
                arguments TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL
            );
            INSERT INTO conversations VALUES ('CV-old', 'C-1001', 'active', NULL, 'old-time');
            INSERT INTO approvals VALUES (
                'AP-old', NULL, 'C-1001', 'old_tool', '{}', 'old summary', 'pending',
                NULL, NULL, NULL, 'old-time', NULL
            );
            INSERT INTO audit_log VALUES (
                1, 'old-time', 'agent', 'C-1001', NULL, 'old_tool', '{}', 'ok', '{}'
            );
            """
        )
    db = Database(path)

    db.init_schema()
    db.init_schema()

    conversation = db.query_one("SELECT status FROM conversations WHERE id='CV-old'")
    approval = db.query_one("SELECT summary FROM approvals WHERE id='AP-old'")
    audit_row = db.query_one("SELECT tool FROM audit_log WHERE id=1")
    assert conversation is not None
    assert conversation["status"] == "active"
    assert approval is not None
    assert approval["summary"] == "old summary"
    assert audit_row is not None
    assert audit_row["tool"] == "old_tool"
    assert "gtm_client_id" in {r["name"] for r in db.query("PRAGMA table_info(conversations)")}
    assert "client_workspace_id" in {r["name"] for r in db.query("PRAGMA table_info(approvals)")}
    assert "client_workspace_id" in {r["name"] for r in db.query("PRAGMA table_info(audit_log)")}
