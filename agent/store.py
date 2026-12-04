"""Agent-owned state: incidents, notifications, audit log and the knowledge base.

This database belongs to the agent service. It never writes to the factory's own database.
LangGraph checkpoints live in a separate SQLite file (see agent/runtime.py).
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS watermarks (key TEXT PRIMARY KEY, seq INTEGER);
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY, key TEXT, plant TEXT, machine TEXT, item TEXT,
  rules TEXT, lots TEXT, severity TEXT, status TEXT, summary TEXT,
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, recipient TEXT, level INTEGER,
  kind TEXT, text TEXT, created_at TEXT, acked_at TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, trace_id TEXT, actor TEXT, thread TEXT,
  tool TEXT, args TEXT, status INTEGER, ms INTEGER
);
CREATE TABLE IF NOT EXISTS docs (
  id TEXT PRIMARY KEY, kind TEXT, plant TEXT, title TEXT, body TEXT, status TEXT,
  author TEXT, approver TEXT, approved_at TEXT, incident_id TEXT, draft_body TEXT
);
"""

OPEN_STATUSES = ("triaging", "notified", "acknowledged")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Store:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # watermarks ---------------------------------------------------------
    def watermark(self, key: str) -> int | None:
        row = self.conn.execute("SELECT seq FROM watermarks WHERE key = ?", (key,)).fetchone()
        return None if row is None else row[0]

    def set_watermark(self, key: str, seq: int) -> None:
        self.conn.execute("INSERT OR REPLACE INTO watermarks VALUES (?, ?)", (key, seq))
        self.conn.commit()

    # incidents ----------------------------------------------------------
    def open_incident_for(self, key: str) -> sqlite3.Row | None:
        q = f"SELECT * FROM incidents WHERE key = ? AND status IN ({','.join('?' * len(OPEN_STATUSES))})"
        return self.conn.execute(q, (key, *OPEN_STATUSES)).fetchone()

    def create_incident(self, event: dict) -> str:
        iid = "INC-" + uuid.uuid4().hex[:8].upper()
        ts = now()
        self.conn.execute(
            "INSERT INTO incidents VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (iid, event["key"], event["plant"], event["machine"], event["item"], json.dumps(event["rules"]),
             json.dumps(event["lots"]), None, "triaging", None, ts, ts),
        )
        self.conn.commit()
        return iid

    def merge_into(self, iid: str, event: dict) -> None:
        row = self.incident(iid)
        rules = sorted(set(json.loads(row["rules"])) | set(event["rules"]))
        lots = sorted(set(json.loads(row["lots"])) | set(event["lots"]))
        self.conn.execute("UPDATE incidents SET rules = ?, lots = ?, updated_at = ? WHERE id = ?",
                          (json.dumps(rules), json.dumps(lots), now(), iid))
        self.conn.commit()

    def update_incident(self, iid: str, **fields) -> None:
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE incidents SET {sets}, updated_at = ? WHERE id = ?", (*fields.values(), now(), iid))
        self.conn.commit()

    def incident(self, iid: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM incidents WHERE id = ?", (iid,)).fetchone()

    def incidents(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM incidents ORDER BY created_at").fetchall()

    # notifications ------------------------------------------------------
    def notify(self, iid: str, recipient: str, level: int, kind: str, text: str) -> None:
        self.conn.execute(
            "INSERT INTO notifications (incident_id, recipient, level, kind, text, created_at) VALUES (?,?,?,?,?,?)",
            (iid, recipient, level, kind, text, now()),
        )
        self.conn.commit()

    def ack_notifications(self, iid: str) -> None:
        self.conn.execute("UPDATE notifications SET acked_at = ? WHERE incident_id = ? AND acked_at IS NULL", (now(), iid))
        self.conn.commit()

    def notifications(self, iid: str | None = None) -> list[sqlite3.Row]:
        if iid:
            return self.conn.execute("SELECT * FROM notifications WHERE incident_id = ? ORDER BY id", (iid,)).fetchall()
        return self.conn.execute("SELECT * FROM notifications ORDER BY id").fetchall()

    # audit --------------------------------------------------------------
    def audit(self, trace_id: str, actor: str, thread: str, tool: str, args: dict, status: int, started: float) -> None:
        self.conn.execute(
            "INSERT INTO audit (at, trace_id, actor, thread, tool, args, status, ms) VALUES (?,?,?,?,?,?,?,?)",
            (now(), trace_id, actor, thread, tool, json.dumps(args, ensure_ascii=False), status,
             int((time.monotonic() - started) * 1000)),
        )
        self.conn.commit()

    def audit_rows(self, thread: str | None = None) -> list[sqlite3.Row]:
        if thread:
            return self.conn.execute("SELECT * FROM audit WHERE thread = ? ORDER BY id", (thread,)).fetchall()
        return self.conn.execute("SELECT * FROM audit ORDER BY id").fetchall()
