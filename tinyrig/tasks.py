"""Human-approved objectives and advisory project task notes."""

import json
import re
import sqlite3
from contextlib import nullcontext


TASK_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    objective_seq INTEGER REFERENCES objectives(seq),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    criteria TEXT NOT NULL,
    priority INTEGER NOT NULL,
    write_scope TEXT NOT NULL,
    owner TEXT,
    status TEXT NOT NULL DEFAULT 'backlog',
    reason TEXT,
    pause_reason TEXT,
    evidence TEXT,
    result TEXT,
    next_step TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS objectives (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    body TEXT NOT NULL,
    created_at REAL NOT NULL
);
{TASK_SCHEMA}
CREATE TABLE IF NOT EXISTS task_dependencies (
    task_seq INTEGER NOT NULL REFERENCES tasks(seq),
    dependency_seq INTEGER NOT NULL REFERENCES tasks(seq),
    PRIMARY KEY (task_seq, dependency_seq)
);
CREATE TABLE IF NOT EXISTS task_history (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_seq INTEGER NOT NULL REFERENCES tasks(seq),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    timestamp REAL NOT NULL,
    details TEXT NOT NULL
);
"""

ACTIVE = ("assigned", "started", "stalled")
TERMINAL = ("completed", "failed", "obsolete")
STATES = ("backlog", *ACTIVE, "submitted", *TERMINAL)


def identifier(prefix: str, seq: int) -> str:
    return f"{prefix}{seq:03d}"


def objective_id(seq):
    return identifier("O", seq) if seq is not None else None


def sequence(prefix: str, value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(rf"{prefix}[0-9]{{3,19}}", value):
        raise ValueError(f"Invalid {prefix} identifier")
    seq = int(value[1:])
    if seq < 1 or seq > 2**63 - 1 or value != identifier(prefix, seq):
        raise ValueError(f"Invalid {prefix} identifier")
    return seq


def required_text(args: dict, key: str) -> str:
    text = args.get(key)
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{key} must be nonempty text")
    return text.strip()


def priority_value(args: dict, default: int | None = None) -> int:
    value = args.get("priority", default)
    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise ValueError("priority must be an integer")
    return value


class TaskBoard:
    def __init__(self, db, *, seats, manager, now):
        self.db = db
        self.seats = seats
        self.manager = manager
        self.now = now
        self.db.executescript(SCHEMA)
        columns = {row["name"]: row for row in self.db.execute("PRAGMA table_info(tasks)")}
        with self.db:
            if "pause_reason" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN pause_reason TEXT")
            if "next_step" not in columns:
                self.db.execute("ALTER TABLE tasks ADD COLUMN next_step TEXT")
        if columns["objective_seq"]["notnull"]:
            # Replace only the notes table, preserving IDs and all dependent history rows.
            self.db.execute("PRAGMA foreign_keys=OFF")
            try:
                with self.db:
                    self.db.execute("BEGIN")
                    self.db.execute(TASK_SCHEMA.replace("IF NOT EXISTS tasks", "new_tasks"))
                    names = ", ".join(row["name"] for row in self.db.execute("PRAGMA table_info(new_tasks)"))
                    self.db.execute(f"INSERT INTO new_tasks ({names}) SELECT {names} FROM tasks")
                    self.db.execute("DROP TABLE tasks")
                    self.db.execute("ALTER TABLE new_tasks RENAME TO tasks")
                    if self.db.execute("PRAGMA foreign_key_check").fetchone():
                        raise sqlite3.IntegrityError("Task note migration would lose a record reference")
            finally:
                self.db.execute("PRAGMA foreign_keys=ON")

    def handle(self, op: str, args: dict, actor: str):
        if actor != "human" and actor not in self.seats:
            raise ValueError("Unknown task board actor")
        if op == "objective.list":
            return [self.objective(row) for row in self.db.execute("SELECT * FROM objectives ORDER BY seq")]
        if op == "task.list":
            return self.list_tasks(args.get("status"), args.get("seat"))
        if op == "task.log":
            if actor != "human":
                raise ValueError("Only the operator can export the task log")
            return self.log(args.get("id"))
        if op == "task.show":
            task = self.get_task(args.get("id"))
            history = self.db.execute(
                "SELECT actor, action, timestamp, details FROM task_history WHERE task_seq = ? ORDER BY seq",
                (task["seq"],),
            )
            return self.task(task) | {
                "history": [dict(row) | {"details": json.loads(row["details"])} for row in history]
            }

        with nullcontext() if self.db.in_transaction else self.db:
            if op == "objective.create":
                if actor != "human":
                    raise ValueError("Only the human operator can authorize objectives")
                return self.create_objective(args)
            if op == "task.create":
                if actor not in ("human", self.manager):
                    raise ValueError("The Project Manager or human records new task notes")
                return self.create_task(args, actor)
            if op == "task.update":
                return self.update_note(args, actor)
            raise ValueError(f"Unknown task board operation {op}")

    def log(self, task_id: str | None) -> list[dict]:
        task_seq = self.get_task(task_id)["seq"] if task_id is not None else None
        rows = self.db.execute(
            """SELECT h.seq AS event_id, h.task_seq, t.objective_seq, h.timestamp,
                      h.actor, h.action, h.details
               FROM task_history h JOIN tasks t ON t.seq = h.task_seq
               WHERE (? IS NULL OR h.task_seq = ?) ORDER BY h.seq""",
            (task_seq, task_seq),
        )
        events = []
        for row in rows:
            event = dict(row)
            event["task_id"] = identifier("T", event.pop("task_seq"))
            event["objective_id"] = objective_id(event.pop("objective_seq"))
            event["details"] = json.loads(event["details"])
            events.append(event)
        return events

    def outstanding(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM tasks WHERE status NOT IN (?, ?, ?) ORDER BY priority DESC, seq", TERMINAL,
        )
        return [self.task(row) for row in rows]

    def list_tasks(self, status: str | None, seat: str | None) -> list[dict]:
        if status is not None and status not in STATES:
            raise ValueError(f"Unknown task status {status}")
        if seat is not None and (not isinstance(seat, str) or seat not in self.seats):
            raise ValueError(f"Unknown seat {seat}")
        rows = self.db.execute(
            """SELECT * FROM tasks WHERE (? IS NULL OR status = ?) AND (? IS NULL OR owner = ?)
               ORDER BY priority DESC, seq""",
            (status, status, seat, seat),
        )
        return [self.task(row) for row in rows]

    def create_objective(self, args: dict) -> dict:
        body = required_text(args, "body")
        now = self.now()
        seq = self.db.execute("INSERT INTO objectives (body, created_at) VALUES (?, ?)", (body, now)).lastrowid
        return {"id": identifier("O", seq), "body": body, "created_at": now}

    @staticmethod
    def objective(row: sqlite3.Row) -> dict:
        return {"id": identifier("O", row["seq"]), "body": row["body"], "created_at": row["created_at"]}

    def create_task(self, args: dict, actor: str) -> dict:
        title = required_text(args, "title")
        objective = args.get("objective")
        seq = sequence("O", objective) if objective else None
        if seq is not None and not self.db.execute("SELECT 1 FROM objectives WHERE seq=?", (seq,)).fetchone():
            raise ValueError(f"Unknown objective {objective}")
        owner = args.get("owner") or None
        self.check_owner(owner)
        now = self.now()
        row = self.db.execute(
            """INSERT INTO tasks (objective_seq, title, description, criteria, priority, write_scope,
                                  owner, next_step, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (seq, title, args.get("description", ""), args.get("criteria", ""),
             priority_value(args, 0), "[]", owner, args.get("next_step"), now, now),
        ).fetchone()
        self.record(row["seq"], actor, "create", now, {"title": title, "owner": owner})
        return self.task(row)

    def check_owner(self, owner):
        if owner is not None and owner not in self.seats:
            raise ValueError(f"Unknown seat {owner}")
        if owner == self.manager:
            raise ValueError("The Project Manager coordinates work. Choose an execution seat.")

    def update_note(self, args: dict, actor: str) -> dict:
        row = self.get_task(args.get("id"))
        if actor not in ("human", self.manager, row["owner"]):
            raise ValueError("Only the operator, Project Manager or current owner can edit this note")
        changes = {key: args[key] for key in (
            "owner", "status", "reason", "pause_reason", "evidence", "next_step",
            "title", "description", "criteria", "priority",
        ) if key in args}
        if "owner" in changes:
            if actor not in ("human", self.manager):
                raise ValueError("The operator or Project Manager records ownership changes")
            changes["owner"] = changes["owner"] or None
            self.check_owner(changes["owner"])
        if "status" in changes and changes["status"] not in STATES:
            raise ValueError(f"Choose a task status from {', '.join(STATES)}")
        if "priority" in changes:
            changes["priority"] = priority_value(changes)
        if "title" in changes:
            changes["title"] = required_text(changes, "title")
        if "pause_reason" in changes:
            changes["pause_reason"] = changes["pause_reason"] or None
        if "status" in changes and changes["status"] != row["status"]:
            changes["result"] = None
        changes = {key: value for key, value in changes.items() if row[key] != value}
        return self.change(row, actor, "update", **changes) if changes else self.task(row)

    def get_task(self, task_id: str) -> sqlite3.Row:
        seq = sequence("T", task_id)
        row = self.db.execute("SELECT * FROM tasks WHERE seq = ?", (seq,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown task {task_id}")
        return row

    def task(self, row: sqlite3.Row) -> dict:
        task = dict(row)
        seq = task.pop("seq")
        dependencies = list(self.db.execute(
            """SELECT t.seq, t.status FROM task_dependencies d JOIN tasks t ON t.seq = d.dependency_seq
               WHERE d.task_seq = ? ORDER BY t.seq""",
            (seq,),
        ))
        task["id"] = identifier("T", seq)
        task["objective"] = objective_id(task.pop("objective_seq"))
        task["dependencies"] = [identifier("T", dependency["seq"]) for dependency in dependencies]
        task["ready"] = all(dependency["status"] == "completed" for dependency in dependencies)
        task["paused"] = task["pause_reason"] is not None
        task["write_scope"] = json.loads(task["write_scope"])
        return task

    def change(self, row: sqlite3.Row, actor: str, action: str, *, event_details: dict | None = None, **changes) -> dict:
        seq = row["seq"]
        now = self.now()
        fields = ", ".join(f"{field} = ?" for field in changes)
        updated = self.db.execute(
            f"UPDATE tasks SET {fields}, updated_at = ? WHERE seq = ? RETURNING *", (*changes.values(), now, seq)
        ).fetchone()
        self.record(seq, actor, action, now, changes | (event_details or {}))
        return self.task(updated)

    def record(self, seq: int, actor: str, action: str, now: float, details: dict | None = None) -> None:
        self.db.execute(
            "INSERT INTO task_history (task_seq, actor, action, timestamp, details) VALUES (?, ?, ?, ?, ?)",
            (seq, actor, action, now, json.dumps(details or {})),
        )
