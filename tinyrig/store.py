"""SQLite state for a single running project."""

import json
import sqlite3
from pathlib import Path

LEGACY_HOLD_REASONS = ("Held after a blocked Codex turn", "Held after a blocked Project Manager turn")
BUDGET_BUCKET_SECONDS = 15 * 60
BUDGET_HISTORY_BUCKETS = 24 * 60 * 60 // BUDGET_BUCKET_SECONDS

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
    queue_priority INTEGER NOT NULL DEFAULT 0,
    forced_at REAL,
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
    error TEXT,
    target_model TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budget_activity (
    bucket INTEGER PRIMARY KEY,
    turns INTEGER NOT NULL DEFAULT 0,
    remaining_percent REAL,
    resets_at REAL,
    duration_minutes REAL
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
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(messages)")}
            if "queue_priority" not in columns:
                self.db.execute("ALTER TABLE messages ADD COLUMN queue_priority INTEGER NOT NULL DEFAULT 0")
            if "forced_at" not in columns:
                self.db.execute("ALTER TABLE messages ADD COLUMN forced_at REAL")
            rotation_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(rotations)")}
            if "target_model" not in rotation_columns:
                self.db.execute("ALTER TABLE rotations ADD COLUMN target_model TEXT")
            budget_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(budget_activity)")}
            if "duration_minutes" not in budget_columns:
                self.db.execute("ALTER TABLE budget_activity ADD COLUMN duration_minutes REAL")
            self.db.executemany("INSERT OR IGNORE INTO seats (name) VALUES (?)", [(seat,) for seat in seats])

    def setting(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def save_setting(self, key: str, value):
        self.db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    def record_turn_started(self):
        bucket = int(self.now()) // BUDGET_BUCKET_SECONDS * BUDGET_BUCKET_SECONDS
        self.db.execute("""
            INSERT INTO budget_activity (bucket, turns) VALUES (?, 1)
            ON CONFLICT(bucket) DO UPDATE SET turns=turns+1
        """, (bucket,))

    def record_allowance(self, observation):
        now = observation["observed_at"]
        bucket = int(now) // BUDGET_BUCKET_SECONDS * BUDGET_BUCKET_SECONDS
        window = next((window for window in observation["windows"] if window["resets_at"] > now), None)
        if window:
            self.db.execute("""
                INSERT INTO budget_activity (bucket, remaining_percent, resets_at, duration_minutes) VALUES (?, ?, ?, ?)
                ON CONFLICT(bucket) DO UPDATE SET
                    remaining_percent=CASE WHEN resets_at=excluded.resets_at
                        THEN MIN(remaining_percent, excluded.remaining_percent) ELSE excluded.remaining_percent END,
                    resets_at=excluded.resets_at, duration_minutes=excluded.duration_minutes
            """, (bucket, 100 - window["used_percent"], window["resets_at"], window.get("duration_minutes")))
        self.db.execute("DELETE FROM budget_activity WHERE bucket<?", (bucket - 7 * 86400,))

    def budget_history(self):
        now = self.now()
        current = int(now) // BUDGET_BUCKET_SECONDS * BUDGET_BUCKET_SECONDS
        first = current - (BUDGET_HISTORY_BUCKETS - 1) * BUDGET_BUCKET_SECONDS
        rows = {row["bucket"]: row for row in self.db.execute("""
            SELECT bucket, turns, remaining_percent, resets_at, duration_minutes FROM budget_activity
            WHERE bucket BETWEEN ? AND ? ORDER BY bucket
        """, (first, current))}
        if not rows:
            return []
        durations = {window["resets_at"]: window.get("duration_minutes")
                     for window in self.setting("allowance", {}).get("windows", ())}
        durations.update({row["resets_at"]: row["duration_minutes"] for row in rows.values()
                          if row["duration_minutes"] is not None})
        minimum = {}
        points = []
        for bucket in range(next(iter(rows)), current + 1, BUDGET_BUCKET_SECONDS):
            row = rows.get(bucket)
            remaining = row["remaining_percent"] if row else None
            resets_at = row["resets_at"] if row else None
            if remaining is not None:
                remaining = minimum[resets_at] = min(remaining, minimum.get(resets_at, 100))
            minutes = max(1, min((now - bucket) / 60, BUDGET_BUCKET_SECONDS / 60))
            points.append({"time": bucket, "turns_per_minute": round(row["turns"] / minutes, 3) if row else 0,
                           "remaining_percent": remaining, "resets_at": resets_at,
                           "duration_minutes": durations.get(resets_at)})
        return points

    def enqueue(self, sender, recipient, body, task_id=None, kind="message", *, processed=False):
        result = self.db.execute(
            """INSERT INTO messages (sender, recipient, body, task_id, timestamp, kind, state)
               VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (sender, recipient, body, task_id, self.now(), kind,
             "processed" if processed or recipient == "human" else "queued"),
        )
        return dict(result.fetchone())

    def restore_legacy_deliveries(self):
        with self.db:
            self.db.execute("""
                UPDATE messages AS held SET state='queued', error=NULL
                WHERE held.state='held' AND held.thread IS NULL AND held.turn IS NULL
                  AND held.error IN (?, ?) AND held.kind IN ('message', 'result')
                  AND NOT EXISTS (
                      SELECT 1 FROM messages AS blocked
                      WHERE blocked.task_id=held.task_id AND blocked.state='blocked'
                  )
            """, LEGACY_HOLD_REASONS)
            self.db.execute("""
                UPDATE messages AS held SET state='obsolete', error='Superseded by current factory state'
                WHERE held.state='held' AND held.thread IS NULL AND held.turn IS NULL
                  AND held.error IN (?, ?) AND (
                    held.kind='watchdog' OR (
                      held.kind='task-control' AND EXISTS (
                          SELECT 1 FROM tasks WHERE printf('T%03d', seq)=held.task_id
                          AND owner IS NOT held.recipient
                      )
                    )
                  )
            """, LEGACY_HOLD_REASONS)

    def seat(self, name):
        return self.db.execute("SELECT * FROM seats WHERE name=?", (name,)).fetchone()

    def rotation(self, name):
        return self.db.execute("SELECT * FROM rotations WHERE seat=?", (name,)).fetchone()

    def queued(self, name):
        return self.db.execute(
            "SELECT * FROM messages WHERE recipient=? AND state='queued' ORDER BY id", (name,),
        ).fetchall()

    def queue_order(self, recipient=None):
        # A promoted message lends its priority to earlier messages on the same route.
        return self.db.execute("""
            WITH pending AS (
                SELECT id, sender, recipient, forced_at, MIN(id) OVER (PARTITION BY sender, recipient) AS first_id,
                    MAX(queue_priority) OVER (
                        PARTITION BY sender, recipient ORDER BY id ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING
                    ) AS priority
                FROM messages
                WHERE state='queued' AND (? IS NULL OR recipient=?)
            )
            SELECT *, forced_at IS NOT NULL AND id=first_id AS forced
            FROM pending
        """, (recipient, recipient)).fetchall()

    def turn_messages(self, thread, turn):
        return self.db.execute(
            "SELECT * FROM messages WHERE thread=? AND turn=? ORDER BY id", (thread, turn),
        ).fetchall()

    def reorder_queue(self, ids):
        prior = self.db.execute("""
            SELECT id FROM messages WHERE state='queued' AND queue_priority > 0
            ORDER BY queue_priority DESC, id
        """)
        order = list(dict.fromkeys([*ids, *(row["id"] for row in prior)]))
        with self.db:
            self.db.executemany("UPDATE messages SET queue_priority=? WHERE id=?",
                                enumerate(reversed(order), start=1))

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
