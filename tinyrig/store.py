"""SQLite state for a single running project."""

import json
import sqlite3
from pathlib import Path

DELIVERY_HOLD = "Held after a blocked Codex turn"

SCHEMA = """
CREATE TABLE IF NOT EXISTS seats (
    name TEXT PRIMARY KEY,
    thread TEXT UNIQUE,
    generation INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'not-started',
    stopped INTEGER NOT NULL DEFAULT 0,
    active_turn TEXT,
    used_tokens INTEGER,
    context_window INTEGER,
    error TEXT
);
CREATE TABLE IF NOT EXISTS generations (
    seat TEXT NOT NULL REFERENCES seats(name),
    generation INTEGER NOT NULL,
    thread TEXT NOT NULL UNIQUE,
    started_at REAL NOT NULL,
    archived_at REAL,
    handover TEXT,
    archive_error TEXT,
    PRIMARY KEY (seat, generation)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    body TEXT NOT NULL,
    task_id TEXT,
    timestamp REAL NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued',
    thread TEXT,
    turn TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS pending_messages ON messages (recipient, state, id);
CREATE TABLE IF NOT EXISTS rotations (
    seat TEXT PRIMARY KEY REFERENCES seats(name),
    phase TEXT NOT NULL,
    checkpoint INTEGER NOT NULL DEFAULT 0,
    handover TEXT,
    successor TEXT UNIQUE,
    turn TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: Path, seats: list[str], now, identity: str):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.now = now
        with self.db:
            if self.setting("project", identity) != identity:
                raise ValueError("This state directory belongs to another project repository")
            self.save_setting("project", identity)
            self.db.executemany("INSERT OR IGNORE INTO seats (name) VALUES (?)", [(seat,) for seat in seats])

    def setting(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def save_setting(self, key: str, value):
        self.db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    def enqueue(self, sender, recipient, body, task_id=None, kind="message", *, processed=False):
        state = "processed" if processed or recipient == "human" else "queued"
        error = None
        if state == "queued" and task_id and kind != "task-control":
            blocked = self.db.execute("""
                SELECT 1 FROM messages WHERE task_id=? AND state='blocked' LIMIT 1
            """, (task_id,)).fetchone()
            if blocked:
                state, error = "held", DELIVERY_HOLD
        result = self.db.execute(
            """INSERT INTO messages (sender, recipient, body, task_id, timestamp, kind, state, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (sender, recipient, body, task_id, self.now(), kind, state, error),
        )
        return dict(result.fetchone())

    def blocked_tasks(self):
        return {row["task_id"] for row in self.db.execute("""
            SELECT DISTINCT task_id FROM messages WHERE state='blocked' AND task_id IS NOT NULL
        """)}

    def restore_held_submissions(self, manager):
        with self.db:
            self.db.execute("""
                UPDATE messages AS held SET state='queued', error=NULL
                WHERE held.state='held' AND held.kind='result' AND held.recipient=?
                  AND held.thread IS NULL AND held.turn IS NULL AND held.error IN (?, ?)
                  AND EXISTS (
                      SELECT 1 FROM tasks WHERE printf('T%03d', seq)=held.task_id
                      AND status='submitted' AND pause_reason IS NULL
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM messages AS blocked WHERE blocked.task_id=held.task_id AND blocked.state='blocked'
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM messages AS newer WHERE newer.task_id=held.task_id
                      AND newer.recipient=held.recipient AND newer.kind='result' AND newer.id>held.id
                  )
            """, (manager, DELIVERY_HOLD, "Held after a blocked Project Manager turn"))

    def seat(self, name):
        return self.db.execute("SELECT * FROM seats WHERE name=?", (name,)).fetchone()

    def rotation(self, name):
        return self.db.execute("SELECT * FROM rotations WHERE seat=?", (name,)).fetchone()

    def queued(self, name):
        return self.db.execute(
            "SELECT * FROM messages WHERE recipient=? AND state='queued' ORDER BY id", (name,),
        ).fetchall()

    def message(self, message_id):
        row = self.db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        if row is None:
            raise ValueError(f"No message {message_id}")
        return dict(row)

    def history(self, name):
        rows = self.db.execute(
            """SELECT * FROM generations WHERE seat=? ORDER BY generation""", (name,),
        )
        return [dict(row) | {"handover": json.loads(row["handover"]) if row["handover"] else None} for row in rows]
