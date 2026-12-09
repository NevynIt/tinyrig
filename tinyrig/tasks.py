"""Authorized objectives and the persistent project backlog."""

import json
import re
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Protocol


class Seat(Protocol):
    write: tuple[Path, ...]


SCHEMA = """
CREATE TABLE IF NOT EXISTS objectives (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    body TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    objective_seq INTEGER NOT NULL REFERENCES objectives(seq),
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
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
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
REASSIGNABLE = ("assigned", "stalled")
TERMINAL = ("completed", "failed", "obsolete")
STATES = ("backlog", *ACTIVE, "submitted", *TERMINAL)
REPORTS = {
    "task.start": ("assigned", "started"),
    "task.stall": ("started", "stalled"),
    "task.resume": ("stalled", "started"),
    "task.submit": ("started", "submitted"),
}


def identifier(prefix: str, seq: int) -> str:
    return f"{prefix}{seq:03d}"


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


def string_list(args: dict, key: str) -> list[str]:
    items = args.get(key, [])
    if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
        raise ValueError(f"{key} must be a list of strings")
    return list(dict.fromkeys(items))


def priority_value(args: dict, default: int | None = None) -> int:
    value = args.get("priority", default)
    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise ValueError("priority must be an integer")
    return value


class TaskBoard:
    def __init__(
        self,
        db: sqlite3.Connection,
        *,
        seats: Mapping[str, Seat],
        manager: str,
        repository: Path,
        now: Callable[[], float],
        enqueue: Callable,
        max_active: int = 1,
    ):
        self.db = db
        self.seats = seats
        self.manager = manager
        self.repository = repository.resolve()
        self.now = now
        self.enqueue = enqueue
        self.max_active = max_active
        self.db.executescript(SCHEMA)
        if not any(column["name"] == "pause_reason" for column in self.db.execute("PRAGMA table_info(tasks)")):
            with self.db:
                self.db.execute("ALTER TABLE tasks ADD COLUMN pause_reason TEXT")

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
            if op in REPORTS:
                return self.report(op, args, actor)
            if actor not in ("human", self.manager):
                raise ValueError("Only the Project Manager or human operator can manage tasks")
            match op:
                case "task.create":
                    return self.create_task(args, actor)
                case "task.assign":
                    return self.assign(args, actor)
                case "task.prioritize":
                    return self.change_priority(args, actor)
                case "task.accept" | "task.reject":
                    return self.review(op, args, actor)
                case "task.close-failed":
                    return self.close_failed(args, actor)
                case "task.obe":
                    return self.mark_obsolete(args, actor)
                case "task.pause" | "task.unpause":
                    return self.set_pause(op, args, actor)
                case _:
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
            event["objective_id"] = identifier("O", event.pop("objective_seq"))
            event["details"] = json.loads(event["details"])
            events.append(event)
        return events

    def active(self, seat: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM tasks WHERE owner = ? AND status IN (?, ?, ?) ORDER BY priority DESC, seq",
            (seat, *ACTIVE),
        )
        return [self.task(row) for row in rows]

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
        objective = sequence("O", args.get("objective"))
        if self.db.execute("SELECT 1 FROM objectives WHERE seq = ?", (objective,)).fetchone() is None:
            raise ValueError("An approved human objective is required to create a task")
        dependencies = [self.get_task(item)["seq"] for item in string_list(args, "dependencies")]
        scope = [path.relative_to(self.repository).as_posix() for path in self.scope_paths(string_list(args, "write_scope"))]
        now = self.now()
        task = self.db.execute(
            """INSERT INTO tasks (objective_seq, title, description, criteria, priority, write_scope, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (objective, required_text(args, "title"), required_text(args, "description"),
             required_text(args, "criteria"), priority_value(args, 0), json.dumps(scope), now, now),
        ).fetchone()
        self.db.executemany(
            "INSERT INTO task_dependencies (task_seq, dependency_seq) VALUES (?, ?)",
            [(task["seq"], dependency) for dependency in dependencies],
        )
        self.record(task["seq"], actor, "create", now)
        return self.task(task)

    def scope_paths(self, scope: list[str]) -> list[Path]:
        paths = []
        for item in scope:
            relative = Path(item)
            if relative.is_absolute() or not relative.parts or ".." in relative.parts or "\0" in item:
                raise ValueError(f"Task write scope must be a repository-relative path: {item}")
            path = self.repository / relative
            while path != self.repository:
                if path.is_symlink():
                    raise ValueError(f"Task write scope cannot include a symlink: {item}")
                path = path.parent
            paths.append(self.repository / relative)
        return paths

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
        task["objective"] = identifier("O", task.pop("objective_seq"))
        task["dependencies"] = [identifier("T", dependency["seq"]) for dependency in dependencies]
        task["ready"] = all(dependency["status"] == "completed" for dependency in dependencies)
        task["paused"] = task["pause_reason"] is not None
        task["write_scope"] = json.loads(task["write_scope"])
        return task

    def assert_assignable(self, task: dict, seat: str, actor: str) -> None:
        if seat not in self.seats:
            raise ValueError(f"Unknown seat {seat}")
        if seat == actor:
            raise ValueError("A seat cannot assign work to itself")
        if seat == self.manager:
            raise ValueError("The Project Manager coordinates work. Assign this task to an execution seat.")
        if not task["ready"]:
            raise ValueError("All task dependencies must be completed before assignment")
        if len(self.active(seat)) >= self.max_active:
            raise ValueError(f"Seat {seat} has reached its active assignment limit")
        roots = self.seats[seat].write
        for scope in self.scope_paths(task["write_scope"]):
            if not any(scope.is_relative_to(root) for root in roots):
                raise ValueError(f"Task write scope is outside {seat}'s writable ownership: {scope}")

    def assign(self, args: dict, actor: str) -> dict:
        row = self.get_task(args.get("id"))
        if row["pause_reason"] is not None:
            raise ValueError(f"Unpause {args['id']} before assigning it")
        seat = required_text(args, "seat")
        task = self.task(row)
        if row["status"] not in REASSIGNABLE and row["status"] != "backlog":
            raise ValueError(f"Task {task['id']} is {row['status']}; assign a backlog, assigned, or stalled task")
        previous = {}
        if row["owner"] == seat:
            if row["status"] == "stalled":
                raise ValueError(f"Task {task['id']} is already assigned to {seat}; resume it after resolving the blocker")
            return task
        self.assert_assignable(task, seat, actor)
        if row["status"] == "backlog":
            task = self.change(row, actor, "assign", owner=seat, status="assigned")
        else:
            previous = {
                "previous_owner": row["owner"], "previous_status": row["status"], "previous_reason": row["reason"],
            }
            task = self.change(
                row, actor, "reassign", event_details=previous,
                owner=seat, status="assigned", reason=None if row["status"] == "stalled" else row["reason"],
            )
        self.send_assignment(task, actor, previous)
        return task

    def change_priority(self, args: dict, actor: str) -> dict:
        row = self.get_task(args.get("id"))
        if row["status"] in TERMINAL:
            raise ValueError("Closed tasks cannot be reprioritized")
        return self.change(row, actor, "prioritize", priority=priority_value(args))

    def report(self, op: str, args: dict, actor: str) -> dict:
        row = self.get_task(args.get("id"))
        if actor not in (row["owner"], "human"):
            raise ValueError("Only the assigned seat or human operator can report task progress")
        if row["pause_reason"] is not None and op in {"task.start", "task.resume"}:
            raise ValueError("The Project Manager or operator must unpause this task first")
        expected, status = REPORTS[op]
        self.assert_status(row, expected)
        changes = {"status": status}
        if status == "stalled":
            changes["reason"] = required_text(args, "reason")
        elif op == "task.resume":
            changes["reason"] = None
        elif status == "submitted":
            changes.update(evidence=required_text(args, "evidence"), reason=None, result=None)
        task = self.change(row, actor, op.removeprefix("task."), **changes)
        if status in ("stalled", "submitted"):
            detail = task["reason"] if status == "stalled" else task["evidence"]
            self.enqueue(actor, self.manager, f"{task['id']} {status} — {task['title']}\n\n{detail}",
                         task_id=task["id"], kind="result")
        return task

    def review(self, op: str, args: dict, actor: str) -> dict:
        row = self.get_task(args.get("id"))
        self.assert_status(row, "submitted")
        if op == "task.accept":
            return self.change(row, actor, "accept", status="completed", result="accepted", pause_reason=None)
        self.assert_assignable(self.task(row), row["owner"], actor)
        task = self.change(row, actor, "reject", status="assigned", result="rejected",
                           evidence=None, reason=required_text(args, "reason"))
        self.send_assignment(task, actor)
        return task

    def close_failed(self, args: dict, actor: str) -> dict:
        row = self.get_task(args.get("id"))
        if row["status"] not in {"stalled", "submitted"} and not (
            row["status"] == "assigned" and row["result"] == "rejected"
        ):
            raise ValueError("Only stalled, submitted, or rejected work can be closed as failed")
        reason = required_text(args, "reason")
        evidence = row["evidence"]
        if evidence is None:
            last = self.db.execute("""
                SELECT details FROM task_history WHERE task_seq=? AND action='submit' ORDER BY seq DESC LIMIT 1
            """, (row["seq"],)).fetchone()
            if last:
                evidence = json.loads(last["details"]).get("evidence")
        task = self.change(
            row, actor, "close-failed", status="failed", result="failed", reason=reason, evidence=evidence,
            pause_reason=None,
            event_details={"previous_status": row["status"], "previous_result": row["result"],
                           "previous_reason": row["reason"]},
        )
        self.enqueue(actor, row["owner"], f"{task['id']} was closed as failed.\n\n{reason}",
                     task_id=task["id"], kind="result")
        return task

    def mark_obsolete(self, args: dict, actor: str) -> dict:
        row = self.get_task(args.get("id"))
        if row["status"] == "obsolete":
            return self.task(row)
        if row["status"] in TERMINAL:
            raise ValueError("This task already has a recorded outcome")
        reason = required_text(args, "reason")
        task = self.change(
            row, actor, "obe", status="obsolete", reason=reason, pause_reason=None,
            event_details={"previous_status": row["status"], "previous_reason": row["reason"],
                           "previous_pause_reason": row["pause_reason"]},
        )
        if row["owner"] is not None:
            self.enqueue(actor, row["owner"], f"{task['id']} was marked OBE.\n\n{reason}",
                         task_id=task["id"], kind="task-control")
        return task

    def set_pause(self, op: str, args: dict, actor: str) -> dict:
        row = self.get_task(args.get("id"))
        if row["status"] in TERMINAL:
            raise ValueError("This task is closed")
        reason = required_text(args, "reason") if op == "task.pause" else None
        if row["pause_reason"] == reason:
            return self.task(row)
        task = self.change(row, actor, op.removeprefix("task."), pause_reason=reason)
        owner = row["owner"]
        if owner is not None:
            note = f"{task['id']} is paused. Stop at a safe checkpoint and preserve evidence.\n\n{reason}" if reason else (
                f"The pause on {task['id']} was lifted. Check the current task and any remaining blockers."
            )
            self.enqueue(actor, owner, note, task_id=task["id"], kind="task-control")
        return task

    @staticmethod
    def assert_status(row: sqlite3.Row, expected: str) -> None:
        if row["status"] != expected:
            raise ValueError(f"Task {identifier('T', row['seq'])} is {row['status']}; expected {expected}")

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

    def send_assignment(self, task: dict, actor: str, previous: dict | None = None) -> None:
        fields = ("id", "title", "description", "criteria", "objective", "write_scope", "reason")
        body = json.dumps({field: task[field] for field in fields} | (previous or {}), ensure_ascii=False)
        self.enqueue(actor, task["owner"], f"Task assignment\n\n{body}", task_id=task["id"], kind="assignment")
