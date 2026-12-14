"""Deterministic seat lifecycle, message delivery and recovery."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

from . import bench, bench_shell, files, gitops, governor, operations, sessions, standing, usb, usb_trace
from .codex import CodexError
from .container_packages import APT_INSTALL, PACKAGE_RECEIPT, package_names
from .config import MAINTENANCE, Project, boolean, integer, number
from .store import Store
from .tasks import ACTIVE, REASSIGNABLE, TaskBoard

LOG = logging.getLogger(__name__)
MAX_MESSAGE = 16 * 1024
POLL_LIMITS_SECONDS = 60
WARM_SEAT_SECONDS = 45 * 60
TURN_PENDING = "starting"
CHECKING_THREAD = "Checking Codex thread before delivery"
ADMIN = "human"

def provider_blocked(error: str | None) -> bool:
    reason = (error or "").casefold()
    return "policy violation" in reason or ("flagged for" in reason and ("risk" in reason or "safety" in reason))


class Engine:
    def __init__(self, project: Project, database: Path, now=time.time):
        self.project = project
        self.now = now
        self.state = database.parent
        self.bench = (
            bench.load(self.state, project.repository)
            if any("bench" in seat.capabilities for seat in project.seats.values()) else bench.Registry({}, {})
        )
        self.bench_running = False
        self.package_drain_until = 0.0
        self.store = Store(database, list(project.seats), now, str(project.repository))
        self.db = self.store.db
        self.tasks = TaskBoard(
            self.db, seats=project.seats, manager=project.manager_seat,
            repository=project.repository, now=now, enqueue=self.store.enqueue,
            max_active=project.max_active_per_seat,
        )
        self.retire_coordination_assignments()
        self.runtime = None
        self.connected = False
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.sessions = sessions.Sessions(self.now, self.wake)
        self.events = asyncio.Queue()
        self.next_limits = 0.0
        self.next_connect = 0.0
        self.answers: dict[tuple[str, str], str] = {}
        self.explicit_replies: set[tuple[str, str]] = set()
        self.standing_seen: dict[str, str] = {}
        self.wdog_due = self.now() + self.watchdog()["interval_minutes"] * 60

    def retire_coordination_assignments(self):
        manager = self.project.manager_seat
        with self.db:
            self.db.execute("""
                UPDATE messages SET state='obsolete', error='Maintenance destination retired'
                WHERE recipient=? AND state='queued'
            """, (MAINTENANCE,))
            rows = self.db.execute(
                "SELECT * FROM tasks WHERE owner=? AND status IN (?, ?, ?, ?)", (manager, *ACTIVE, "submitted"),
            ).fetchall()
            for row in rows:
                task = self.tasks.change(
                    row, "tinyrig", "release-coordination-assignment", owner=None, status="backlog",
                    pause_reason=row["pause_reason"] or "Project Manager assignments have been retired. Choose an execution seat.",
                    event_details={"previous_owner": manager, "previous_status": row["status"]},
                )
                self.db.execute("""
                    UPDATE messages SET state='cancelled', error='Project Manager assignment retired'
                    WHERE task_id=? AND kind='assignment'
                      AND state IN ('queued', 'dispatching', 'delivered', 'uncertain', 'failed')
                """, (task["id"],))
                self.db.execute("DELETE FROM settings WHERE key=?", (f"git_approval:{task['id']}",))

    def isolate_blocked_session(self, row, message):
        name, thread = row["name"], row["thread"]
        with self.db:
            if message:
                self.db.execute("UPDATE messages SET state='blocked' WHERE id=?", (message["id"],))
                if message["sender"] in self.project.seats:
                    self.store.enqueue(
                        "tinyrig", message["sender"],
                        f'Codex blocked delivery #{message["id"]} to {name}. The original delivery is in history.',
                        task_id=message["task_id"], kind="delivery-status",
                    )
            self.db.execute("""
                UPDATE seats SET thread=NULL, state=CASE WHEN stopped THEN 'offline' ELSE 'idle' END,
                    active_turn=NULL, error=NULL,
                    used_tokens=NULL, context_window=NULL WHERE name=?
            """, (name,))
            self.db.execute("UPDATE generations SET archive_error='Archive pending' WHERE thread=?", (thread,))
            self.db.execute("""
                UPDATE rotations SET phase='failed', error=? WHERE seat=?
            """, ("Session replaced after a blocked turn", name))
        self.sessions.forget(thread)
        self.standing_seen.pop(thread, None)

    def isolate_recorded_block(self, row):
        failure = self.db.execute("""
            SELECT * FROM messages WHERE recipient=? AND thread=? AND state='failed' AND error=?
            ORDER BY id DESC LIMIT 1
        """, (row["name"], row["thread"], row["error"])).fetchone()
        self.isolate_blocked_session(row, failure)

    def emit(self, method: str, payload: dict) -> None:
        self.events.put_nowait((method, payload))
        self.wake.set()

    async def open(self, runtime) -> None:
        self.runtime = runtime
        await self.connect()

    async def connect(self) -> None:
        self.next_connect = self.now() + 30
        await self.runtime.open()
        self.connected = True
        with self.db:
            if not self.store.setting("manual_context_rotation", False):
                self.db.execute("""
                    UPDATE rotations SET phase='failed', error='Legacy pending rotation. Request a reset to proceed.'
                    WHERE phase='pending' AND checkpoint=0
                """)
                self.store.save_setting("manual_context_rotation", True)
            self.db.execute("""
                UPDATE messages SET state='uncertain', error='Runtime stopped before reporting completion'
                WHERE state IN ('dispatching', 'delivered')
            """)
            self.db.execute("UPDATE seats SET active_turn=NULL WHERE active_turn=?", (TURN_PENDING,))
            self.db.execute("""
                UPDATE rotations SET phase='failed', error='Runtime stopped during initialization or handover'
                WHERE phase IN ('handover', 'successor')
            """)
        for name in self.project.seats:
            row = self.store.seat(name)
            if provider_blocked(row["error"]) and row["thread"] and not row["active_turn"]:
                self.isolate_recorded_block(row)
            elif row["thread"] and not row["stopped"] and not row["active_turn"]:
                self.set_state(name, "idle")
        self.store.restore_legacy_deliveries()
        for row in self.db.execute(
            "SELECT seat, thread FROM generations WHERE archived_at IS NULL AND archive_error IS NOT NULL"
        ).fetchall():
            if row["seat"] in self.project.seats and self.store.seat(row["seat"])["thread"] != row["thread"]:
                await self.archive(row["thread"])
        await self.refresh_limits()
        if self.store.seat(self.project.manager_seat)["state"] == "error":
            self.wdog_due = self.now()
        self.wake.set()

    async def close(self) -> None:
        try:
            await self.sessions.reset()
            if self.runtime is not None:
                await self.runtime.close()
        finally:
            self.db.close()

    async def run(self) -> None:
        while True:
            self.wake.clear()
            await self.step()
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=1)
            except TimeoutError:
                pass

    async def step(self) -> None:
        async with self.lock:
            while not self.events.empty():
                method, payload = self.events.get_nowait()
                await self.handle_event(method, payload)
            if not self.connected:
                if self.now() >= self.next_connect:
                    try:
                        await self.runtime.close()
                        await self.connect()
                    except (CodexError, OSError) as exc:
                        self.connected = False
                        LOG.warning("Codex connection could not be restored: %s", exc)
                return
            if self.sessions.connection_failed():
                await self.disconnected()
                return
            for result in self.sessions.completed():
                if result.transport_error:
                    self.sessions.check_connection(self.runtime)
                await self.apply_session_check(result)
            self.check_active_threads()
            if self.now() >= self.next_limits:
                await self.refresh_limits()
            self.check_watchdog()
            await self.deliver()

    async def refresh_limits(self) -> None:
        self.next_limits = self.now() + POLL_LIMITS_SECONDS
        try:
            async with asyncio.timeout(sessions.CHECK_TIMEOUT_SECONDS):
                limits = await self.runtime.limits()
        except (CodexError, OSError, TimeoutError) as exc:
            with self.db:
                self.store.save_setting("allowance", {})
                self.store.save_setting("allowance_error", str(exc) or "Codex did not answer the allowance check")
            if not isinstance(exc, CodexError) or exc.code is None:
                self.sessions.check_connection(self.runtime)
        else:
            with self.db:
                self.save_allowance(governor.snapshot(limits, self.now()))
                self.store.save_setting("allowance_error", None)

    def save_allowance(self, observation):
        self.store.save_setting("allowance", observation)
        self.store.record_allowance(observation)

    def budget(self):
        policy = self.project.budget
        if getattr(self.runtime, "auth_mode", None) == "apiKey":
            policy = replace(policy, enabled=False)
        status = governor.budget_status(
            policy, self.store.setting("allowance", {}), self.now(),
            paused=self.store.setting("budget_paused", False),
            target=self.store.setting("budget_target", policy.remaining_at_reset),
            override=self.store.setting("budget_override", False),
            speed=self.store.setting("budget_speed"),
        )
        error = self.store.setting("allowance_error")
        if error:
            status["telemetry_error"] = error
        return status

    def watchdog(self):
        return {
            "enabled": self.store.setting("watchdog_enabled", self.project.watchdog.enabled),
            "interval_minutes": self.store.setting("watchdog_interval", self.project.watchdog.interval_minutes),
            "last_checked": self.store.setting("watchdog_checked"),
            "last_reminder": self.store.setting("watchdog_reminded"),
        }

    def check_watchdog(self) -> None:
        settings = self.watchdog()
        now = self.now()
        if not settings["enabled"] or now < self.wdog_due:
            return
        self.wdog_due = now + settings["interval_minutes"] * 60
        seats = {name: self.seat_status(name) for name in self.project.seats}
        tasks = self.tasks.outstanding()
        assignments, attention = [], []
        for task in tasks:
            owner = seats.get(task["owner"], {})
            waiting = self.watchdog_wait(task, owner)
            brief = {key: task[key] for key in (
                "id", "title", "status", "owner", "reason", "paused", "pause_reason", "dependencies",
            )}
            brief.update(waiting_for=waiting, seat_state=owner.get("state"),
                         seconds_since_update=max(0, int(now - task["updated_at"])))
            assignments.append(brief)
            if waiting not in {"paused", "working"}:
                attention.append(task["id"])
        manager = self.project.manager_seat
        unavailable = seats[manager]["stopped"] or seats[manager]["state"] in {"error", "offline", "recovering"}
        recipient = self.project.inbox_seat if unavailable else manager
        if unavailable:
            assignments = [
                {key: task[key] for key in ("id", "status", "owner", "paused", "waiting_for")}
                for task in assignments
            ]
            prompt = ("Watchdog. The Project Manager is unavailable. Use this task metadata to tell the operator "
                      "what is waiting and which independent work can continue. Respect task holds.")
        else:
            prompt = ("Watchdog. Check the current standing authorizations before surfacing a decision. "
                      "Use the waiting reasons to advance independent work or identify the next decision. Respect task holds.")
        with self.db:
            self.store.save_setting("watchdog_checked", now)
            pending = self.db.execute(
                """SELECT 1 FROM messages WHERE recipient=? AND kind='watchdog'
                   AND state IN ('queued', 'dispatching', 'delivered') LIMIT 1""", (recipient,),
            ).fetchone()
            if attention and not pending:
                self.store.enqueue("tinyrig", recipient, prompt + "\n"
                    + json.dumps({
                        "needs_attention": attention[:40], "assignments": assignments[:40],
                        "working": [name for name, seat in seats.items() if seat["state"] == "working"],
                        "assignment_limit": self.project.max_active_per_seat,
                        "assignments_by_seat": {
                            name: [task["id"] for task in tasks if task["owner"] == name and task["status"] in ACTIVE]
                            for name, seat in self.project.seats.items() if "task_report" in seat.capabilities
                        },
                        "seat_errors": [
                            {"seat": seat["name"], "state": seat["state"]}
                            for seat in seats.values() if seat["state"] in {"error", "offline", "recovering"}
                        ],
                        "budget": self.budget()["reason"],
                    }), kind="watchdog")
                self.store.save_setting("watchdog_reminded", now)

    @staticmethod
    def watchdog_wait(task, owner):
        if task["paused"]:
            return "paused"
        if not task["ready"]:
            return "dependencies"
        if task["status"] == "submitted":
            return "review"
        if task["status"] == "stalled":
            return "reported blocker"
        if not task["owner"]:
            return "assignment"
        if owner.get("state") in {"budget-paused", "error", "offline"}:
            return owner["state"]
        if owner.get("active_task") == task["id"]:
            return "working"
        return "owner turn"

    def capacity_wait(self, thread, error):
        if "model is at capacity" in error.casefold():
            self.sessions.defer_capacity(thread)
            return f"Codex model at capacity. Rechecking in {sessions.CAPACITY_RETRY_SECONDS} seconds."
        return None

    def seat_status(self, name):
        row = dict(self.seat(name))
        row["stopped"] = bool(row["stopped"])
        rotation = self.store.rotation(name)
        row["rotation"] = rotation["phase"] if rotation else None
        if rotation and rotation["error"]:
            row["rotation_error"] = rotation["error"]
        row["thread_binding"] = ("bound" if self.sessions.ready(row["thread"]) else
                                 "checking" if self.sessions.checking(row["thread"]) else "unbound")
        row["context_occupancy"] = None
        if row["context_window"] and row["used_tokens"] is not None:
            usage = row["used_tokens"] / row["context_window"]
            row["context_occupancy"] = round(usage, 4)
        row["queued"] = len(self.store.queued(name))
        if row["active_turn"]:
            active = self.db.execute(
                "SELECT task_id FROM messages WHERE thread=? AND turn=?", (row["thread"], row["active_turn"])
            ).fetchone()
            if active and active["task_id"]:
                row["active_task"] = active["task_id"]
        return row

    def seat(self, name):
        if not isinstance(name, str) or name not in self.project.seats:
            raise ValueError(f"Unknown declared seat: {name}")
        return self.store.seat(name)

    def check_active_threads(self):
        for row in self.db.execute("""
            SELECT name, thread, active_turn FROM seats WHERE thread IS NOT NULL
              AND active_turn IS NOT NULL AND active_turn<>?
            UNION ALL
            SELECT seat, successor, turn FROM rotations WHERE phase='successor' AND turn IS NOT NULL
        """, (TURN_PENDING,)):
            if row["name"] in self.project.seats:
                self.sessions.schedule(self.runtime, self.project.seats[row["name"]], row["thread"], row["active_turn"])

    async def apply_session_check(self, result):
        row = self.db.execute("SELECT * FROM seats WHERE thread=?", (result.thread,)).fetchone()
        if result.turn:
            if result.status not in {"idle", "notLoaded", "missing", "systemError"}:
                return
            if row and row["active_turn"] == result.turn:
                if result.receipt:
                    await self.finish_turn(row, result.receipt)
                else:
                    with self.db:
                        self.db.execute("""
                            UPDATE messages SET state='uncertain', error=?
                            WHERE thread=? AND turn=? AND state IN ('delivered', 'uncertain')
                        """, (result.detail or "Codex has no terminal receipt for this turn", result.thread, result.turn))
                        self.db.execute("UPDATE seats SET active_turn=NULL,state=? WHERE name=?",
                                        ("offline" if row["stopped"] else "idle", row["name"]))
                    self.sessions.turn_finished(result.thread, result.turn)
                    self.sessions.forget(result.thread)
                    self.answers.pop((result.thread, result.turn), None)
                    self.explicit_replies.discard((result.thread, result.turn))
            elif not row:
                rotation = self.db.execute("""
                    SELECT seat FROM rotations WHERE successor=? AND turn=? AND phase='successor'
                """, (result.thread, result.turn)).fetchone()
                if rotation:
                    if result.receipt:
                        await self.finish_rotation(rotation["seat"], self.store.rotation(rotation["seat"]), result.receipt)
                    else:
                        await self.fail_rotation(rotation["seat"], "Codex has no terminal receipt for the successor")
            return
        if not row or row["stopped"] or row["active_turn"]:
            return
        if result.status == "ready":
            self.sessions.bind(result.thread)
            self.set_state(row["name"], "idle")
        elif result.status == "missing":
            self.sessions.forget(result.thread)
            self.standing_seen.pop(result.thread, None)
            with self.db:
                self.db.execute("""
                    UPDATE seats SET thread=NULL,state='idle',error=NULL,used_tokens=NULL,context_window=NULL
                    WHERE name=?
                """, (row["name"],))
                self.db.execute("UPDATE generations SET archived_at=?, archive_error=? WHERE thread=?",
                                (self.now(), "Codex reports this thread missing", result.thread))
                self.db.execute("""
                    UPDATE rotations SET phase='failed', error=? WHERE seat=? AND phase='pending'
                """, ("Codex reports the outgoing thread missing", row["name"]))
        else:
            detail = result.detail or ("Codex still reports an active turn" if result.status == "active"
                                       else f"Codex thread status is {result.status}")
            self.set_state(row["name"], "recovering", detail)

    async def resume(self, name: str) -> bool:
        row = self.seat(name)
        if not self.connected or not row["thread"] or provider_blocked(row["error"]):
            return False
        if row["active_turn"] or self.sessions.ready(row["thread"]):
            return True
        result = await self.sessions.check(self.runtime, self.project.seats[name], row["thread"])
        await self.apply_session_check(result)
        return result.status == "ready"

    def set_state(self, name, state, error=None):
        with self.db:
            self.db.execute("UPDATE seats SET state=?, error=? WHERE name=?", (state, error, name))

    async def start(self, name: str) -> bool:
        row = self.seat(name)
        if row["thread"] and provider_blocked(row["error"]):
            self.isolate_recorded_block(row)
            await self.archive(row["thread"])
            row = self.seat(name)
        if row["thread"]:
            return await self.resume(name)
        if not self.connected:
            self.set_state(name, "offline", "Codex App Server is disconnected")
            return False
        seat = self.project.seats[name]
        generation = row["generation"] + 1
        if not self.sessions.may_start(name):
            return False
        try:
            async with asyncio.timeout(sessions.CHECK_TIMEOUT_SECONDS):
                thread = await sessions.start(self.runtime, seat, generation)
        except (CodexError, TimeoutError) as exc:
            self.set_state(name, "recovering", str(exc) or "Codex did not answer the session start")
            if not isinstance(exc, CodexError) or exc.code is None:
                self.sessions.check_connection(self.runtime)
            return False
        with self.db:
            self.db.execute(
                "UPDATE seats SET thread=?, generation=?, state='idle', error=NULL WHERE name=?",
                (thread, generation, name),
            )
            self.db.execute(
                "INSERT INTO generations (seat,generation,thread,started_at) VALUES (?,?,?,?)",
                (name, generation, thread, self.now()),
            )
        self.sessions.started(name, thread)
        return True

    async def prepare_seat(self, row) -> bool:
        if row["thread"] and provider_blocked(row["error"]):
            self.isolate_recorded_block(row)
            await self.archive(row["thread"])
            return False
        if not row["thread"]:
            return await self.start(row["name"])
        if self.sessions.ready(row["thread"]):
            return True
        if self.sessions.schedule(self.runtime, self.project.seats[row["name"]], row["thread"]):
            if row["state"] != "recovering":
                self.set_state(row["name"], "recovering", CHECKING_THREAD)
        return False

    async def activate(self, name: str):
        self.seat(name)
        with self.db:
            self.db.execute("UPDATE seats SET stopped=0 WHERE name=?", (name,))
        await self.start(name)
        return self.seat_status(name)

    async def stop(self, name: str):
        row = self.seat(name)
        rotation = self.store.rotation(name)
        if rotation and rotation["phase"] == "successor":
            raise ValueError("Successor initialization is in progress. Stop the seat after that turn.")
        if row["active_turn"] and self.connected:
            await self.runtime.interrupt(row["thread"], row["active_turn"])
        with self.db:
            self.db.execute("UPDATE seats SET stopped=1, state='offline' WHERE name=?", (name,))
        return self.seat_status(name)

    def allowed_delivery(self, message, name, budget):
        if budget["admission_stopped"]:
            return False
        if message["kind"] == "assignment":
            return budget["discretionary"]
        if message["sender"] in {ADMIN, MAINTENANCE} or message["kind"] in {
            "authorization", "result", "watchdog", "task-control",
        }:
            return True
        if any(
            task["status"] in {"started", "stalled"} for task in self.tasks.active(name)
        ):
            return True
        if name == self.project.manager_seat and message["sender"] == self.project.inbox_seat:
            return True
        return budget["discretionary"]

    def occupied_turn_slots(self) -> int:
        return self.db.execute("""
            SELECT (SELECT COUNT(*) FROM seats WHERE active_turn IS NOT NULL)
                 + (SELECT COUNT(*) FROM rotations WHERE phase='successor')
        """).fetchone()[0]

    def delivery_wait(self, message, seat, budget, busy, *, forced=False):
        if message["state"] == "held":
            return message["error"] or "Delivery held"
        if self.held_assignment(message):
            return "Task is paused"
        if seat["stopped"]:
            return "Seat stopped by operator"
        if seat["state"] == "error":
            return "Seat in error"
        if seat["state"] == "recovering":
            return seat["error"] or "Checking Codex session"
        if self.sessions.checking(seat["thread"]):
            return "Checking Codex session"
        if not self.connected:
            return "Codex disconnected"
        if self.now() < self.package_drain_until:
            return "Waiting for factory restart"
        phase = seat["rotation"]
        if phase in {"handover", "starting-successor", "successor"} or (
            phase == "pending" and not forced and self.safe_to_rotate(seat["name"], self.store.rotation(seat["name"]))
        ):
            return "Seat handover in progress"
        if seat["active_turn"]:
            return "Seat is handling another turn"
        if not forced and not self.allowed_delivery(message, seat["name"], budget):
            return "Budget · " + budget["reason"]
        if busy >= self.turn_slot_limit(budget, forced):
            return "All turn slots are in use"
        return "Ready for delivery"

    @staticmethod
    def turn_slot_limit(budget, forced):
        return budget["configured_max_concurrent" if forced else "max_concurrent"]

    def warm_seats(self):
        if not self.project.budget.prefer_warm_seats:
            return set()
        now = self.now()
        warm = set()
        for row in self.db.execute("""
            SELECT seats.name, seats.thread, settings.value FROM seats
            JOIN settings ON settings.key = 'seat.warm:' || seats.name
        """):
            record = json.loads(row["value"])
            if record and record["thread"] == row["thread"] and record["finished"] is not None:
                if 0 <= now - record["finished"] < WARM_SEAT_SECONDS:
                    warm.add(row["name"])
        return warm

    def delivery_order(self, name, entry, discretionary, warm):
        forced = bool(entry and entry["forced"])
        route_priority = 0
        if entry and (discretionary or forced):
            if entry["sender"] == ADMIN and name == self.project.inbox_seat:
                route_priority = 2
            elif entry["sender"] == self.project.inbox_seat and name == self.project.manager_seat:
                route_priority = 1
        seat = self.project.seats.get(name)
        return (-route_priority, not forced, entry["forced_at"] if forced else 0,
                -entry["priority"] if entry else 0, name not in warm, -seat.priority if seat else 0,
                entry["id"] if entry else float("inf"))

    def ordered_queue(self, seat=None, *, budget=None, warm=None):
        budget = self.budget() if budget is None else budget
        warm = self.warm_seats() if warm is None else warm
        return sorted(self.store.queue_order(seat),
                      key=lambda row: self.delivery_order(row["recipient"], row, not budget["admission_stopped"], warm))

    def preparing_delivery(self, row):
        # Give the first session check one slot until it answers or times out. Recovery retries can wait.
        return (self.sessions.checking(row["thread"])
                and (row["state"] not in {"error", "recovering"} or row["error"] == CHECKING_THREAD))

    async def deliver(self) -> None:
        if self.now() < self.package_drain_until:
            return
        budget = self.budget()
        busy = self.occupied_turn_slots()
        reserved = 0
        warm = self.warm_seats()
        pending = set()
        heads = {}
        routes = set()
        for entry in self.ordered_queue(budget=budget, warm=warm):
            message = self.store.message(entry["id"])
            name, route = message["recipient"], (message["sender"], message["recipient"])
            if route in routes:
                continue
            routes.add(route)
            if self.held_assignment(message):
                continue
            pending.add(name)
            if entry["forced"] or self.allowed_delivery(message, name, budget):
                heads.setdefault(name, entry)
        for name in sorted(self.project.seats,
                           key=lambda seat: self.delivery_order(seat, heads.get(seat), not budget["admission_stopped"], warm)):
            force = bool(name in heads and heads[name]["forced"])
            if busy + reserved >= self.turn_slot_limit(budget, force):
                continue
            row = self.store.seat(name)
            if row["stopped"] or row["active_turn"]:
                continue
            rotation = self.store.rotation(name)
            if rotation and rotation["phase"] in {"handover", "starting-successor", "successor"}:
                if rotation["phase"] == "starting-successor" and not budget["admission_stopped"]:
                    busy += await self.start_successor(name, rotation)
                continue
            if rotation and rotation["phase"] == "pending" and not force and self.safe_to_rotate(name, rotation):
                if not budget["admission_stopped"] and await self.prepare_seat(row):
                    busy += await self.request_handover(name)
                continue
            message = self.store.message(heads[name]["id"]) if name in heads else None
            if message is None:
                if name in pending:
                    self.set_state(name, "budget-paused", budget["reason"])
                elif row["state"] == "budget-paused":
                    self.set_state(name, "idle" if row["thread"] else "not-started")
                continue
            if await self.prepare_seat(row):
                busy += await self.delivery_turn(name, message)
            elif self.preparing_delivery(row):
                reserved += 1

    def held_assignment(self, message):
        return (message["kind"] == "assignment" and message["task_id"] is not None
                and self.tasks.get_task(message["task_id"])["pause_reason"] is not None)

    def standing_context(self) -> str:
        try:
            body = standing.read(self.state) or "(none recorded)"
        except (OSError, ValueError):
            body = "(file unavailable; use existing verified decisions or ask the operator if needed)"
        return "Current standing authorizations within approved objectives (read-only copy):\n" + body

    async def delivery_turn(self, name, message) -> bool:
        row = self.seat(name)
        thread = row["thread"]
        message_id = message["id"]
        with self.db:
            self.db.execute("UPDATE seats SET state='working', active_turn=?, error=NULL WHERE name=?",
                            (TURN_PENDING, name))
            self.db.execute("UPDATE messages SET state='dispatching', thread=? WHERE id=?", (thread, message_id))
        seat = self.effective_seat(name)
        header = f"TinyRig message {message_id} from {message['sender']} ({message['kind']})."
        if message["sender"] == MAINTENANCE:
            header += "\nHarness maintenance update. Only the controlling human can approve project scope."
        authorizations = self.standing_context()
        if self.standing_seen.get(thread) != authorizations or message["kind"] in {"watchdog", "handover"}:
            header += "\n\n" + authorizations
        task_paused = False
        if message["task_id"]:
            task = self.tasks.get_task(message["task_id"])
            task_paused = task["pause_reason"] is not None
            header += f"\nRelated task: {message['task_id']}. Current task status: {task['status']}."
            if task_paused:
                header += f" Paused: {task['pause_reason']}"
            else:
                header += " Task hold: clear."
        if name == self.project.inbox_seat and message["sender"] == ADMIN:
            budget = self.budget()
            snapshot = {key: budget[key] for key in (
                "telemetry", "windows", "remaining_percent", "ideal_used_percent",
                "target_remaining_percent", "max_concurrent",
                "discretionary", "admission_stopped", "reason",
            ) if key in budget}
            header += f"\nCurrent TinyRig budget (read-only): {json.dumps(snapshot)}"
        text = f"{header}\n\n{message['body']}"
        can_write = (bool(seat.write) or "environment_setup" in seat.capabilities) and not task_paused and message["kind"] != "handover" and any(
            not item["paused"] and item["status"] in {"assigned", "started"} and (
                not item["write_scope"] or all(
                    any(root.is_relative_to(self.project.repository / scope) for scope in item["write_scope"])
                    for root in seat.write
                )
            ) for item in self.tasks.active(name)
        )
        try:
            turn = await self.runtime.turn(seat, thread, text, writable=can_write)
        except CodexError as exc:
            with self.db:
                self.db.execute("UPDATE seats SET active_turn=NULL WHERE name=?", (name,))
                self.db.execute("UPDATE messages SET state=?, error=? WHERE id=?",
                                ("failed" if exc.code is not None else "uncertain", str(exc), message_id))
            self.sessions.forget(thread)
            if exc.code is None:
                self.sessions.check_connection(self.runtime)
            cooldown = self.capacity_wait(thread, str(exc))
            self.set_state(name, "recovering" if cooldown else "error", cooldown or str(exc))
            if provider_blocked(str(exc)):
                self.isolate_blocked_session(row, message)
                await self.archive(thread)
                return False
            if name == self.project.manager_seat:
                self.wdog_due = self.now()
            if message["kind"] == "handover":
                await self.fail_rotation(name, str(exc))
            return False
        with self.db:
            self.db.execute("UPDATE seats SET active_turn=? WHERE name=?", (turn, name))
            self.db.execute("UPDATE messages SET state='delivered', turn=? WHERE id=?", (turn, message_id))
            self.store.record_turn_started()
            if self.project.budget.prefer_warm_seats:
                self.store.save_setting(f"seat.warm:{name}", {"thread": thread, "turn": turn, "finished": None})
        self.sessions.watch(thread, turn)
        self.standing_seen[thread] = authorizations
        return True

    def safe_to_rotate(self, name, rotation) -> bool:
        active = self.tasks.active(name)
        return not active or (bool(rotation["checkpoint"]) and all(task["status"] == "stalled" for task in active))

    def request_rotation(self, name, checkpoint=False):
        seat = self.seat(name)
        if not seat["thread"]:
            raise ValueError("Seat has no native thread to rotate")
        current = self.store.rotation(name)
        if current and current["phase"] not in {"pending", "failed"}:
            raise ValueError("Rotation is already in progress")
        if checkpoint and any(task["status"] != "stalled" for task in self.tasks.active(name)):
            raise ValueError("A checkpoint requires all current assignments to be stalled")
        with self.db:
            self.db.execute("""
                INSERT INTO rotations (seat,phase,checkpoint) VALUES (?,'pending',?)
                ON CONFLICT(seat) DO UPDATE SET phase='pending', checkpoint=excluded.checkpoint,
                    turn=NULL, handover=NULL, error=NULL
            """, (name, checkpoint))
        return self.seat_status(name)

    async def request_handover(self, name):
        rotation = self.store.rotation(name)
        if rotation["successor"]:
            await self.archive(rotation["successor"])
        prompt = (
            "TinyRig is rotating this seat. Submit a concise structured handover via "
            "tinyrig_context_handover during this turn. Include relevant decisions, references, "
            "open questions and the next authorized action. Use empty strings where appropriate. "
            "Keep credentials and transcripts out of the handover. Finish after submitting it."
        )
        with self.db:
            self.db.execute("UPDATE rotations SET phase='handover', successor=NULL WHERE seat=?", (name,))
            message = self.store.enqueue("tinyrig", name, prompt, kind="handover")
        return await self.delivery_turn(name, message)

    def save_handover(self, name, args):
        rotation = self.store.rotation(name)
        if not rotation or rotation["phase"] != "handover":
            raise ValueError("TinyRig has not requested a handover in this turn")
        data = {"seat": name, "generation": self.seat(name)["generation"], **args}
        encoded = json.dumps(data, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > 8192:
            raise ValueError("The handover must be at most 8 KiB. Prefer references to files and tasks.")
        with self.db:
            self.db.execute("UPDATE rotations SET handover=? WHERE seat=?", (encoded, name))
            self.db.execute(
                "UPDATE generations SET handover=? WHERE seat=? AND generation=?",
                (encoded, name, data["generation"]),
            )
        return {"stored": True, "generation": data["generation"]}

    async def start_successor(self, name, rotation) -> bool:
        seat = self.effective_seat(name)
        generation = self.seat(name)["generation"] + 1
        try:
            candidate = await sessions.start(self.runtime, seat, generation)
            with self.db:
                self.db.execute("UPDATE rotations SET phase='successor', successor=? WHERE seat=?",
                                (candidate, name))
            text = (
                "Continue this existing logical seat with the attached handover. "
                "Acknowledge this initialization briefly. Wait for TinyRig to deliver pending messages "
                "or an assigned task before taking further action.\n\n"
                + rotation["handover"] + "\n\nActive work:\n"
                + json.dumps(self.tasks.active(name), ensure_ascii=False)
                + "\n\n" + self.standing_context()
            )
            turn = await self.runtime.turn(seat, candidate, text, writable=False)
        except CodexError as exc:
            await self.fail_rotation(name, str(exc))
            return False
        with self.db:
            self.db.execute("UPDATE rotations SET turn=? WHERE seat=?", (turn, name))
            self.store.record_turn_started()
        self.sessions.watch(candidate, turn)
        return True

    async def fail_rotation(self, name, reason):
        rotation = self.store.rotation(name)
        with self.db:
            self.db.execute("UPDATE rotations SET phase='failed', error=? WHERE seat=?", (reason, name))
        if rotation and rotation["successor"] and await self.archive(rotation["successor"]):
            with self.db:
                self.db.execute("UPDATE rotations SET successor=NULL, turn=NULL WHERE seat=?", (name,))

    async def finish_rotation(self, name, rotation, turn):
        self.sessions.turn_finished(rotation["successor"], rotation["turn"])
        if turn.get("status") != "completed":
            await self.fail_rotation(name, "Successor initialization did not complete")
            return
        seat = self.seat(name)
        generation = seat["generation"] + 1
        with self.db:
            self.db.execute("""
                UPDATE seats SET thread=?, generation=?, used_tokens=NULL, context_window=NULL,
                    state='idle', error=NULL WHERE name=?
            """, (rotation["successor"], generation, name))
            self.db.execute("INSERT INTO generations (seat,generation,thread,started_at) VALUES (?,?,?,?)",
                            (name, generation, rotation["successor"], self.now()))
            self.db.execute("UPDATE generations SET archive_error='Archive pending' WHERE thread=?",
                            (seat["thread"],))
            self.db.execute("DELETE FROM rotations WHERE seat=?", (name,))
        self.sessions.bind(rotation["successor"])
        self.standing_seen.pop(seat["thread"], None)
        await self.archive(seat["thread"])

    async def archive(self, thread):
        self.sessions.forget(thread)
        try:
            await self.runtime.archive(thread)
        except CodexError as exc:
            with self.db:
                self.db.execute("UPDATE generations SET archive_error=? WHERE thread=?", (str(exc), thread))
            return False
        with self.db:
            self.db.execute("UPDATE generations SET archived_at=?, archive_error=NULL WHERE thread=?",
                            (self.now(), thread))
        return True

    async def handle_event(self, method, event):
        if method == "runtime/disconnected":
            await self.disconnected()
            return
        if method == "account/rateLimits/updated":
            limit = event.get("rateLimits") or {}
            if limit.get("limitId") in (None, "codex") and limit:
                previous = self.store.setting("allowance", {})
                with self.db:
                    updated = governor.snapshot({"rateLimits": limit}, self.now())
                    # The notification omits these account-level facts from the polled response.
                    updated.update({key: previous.get(key) for key in ("ordinary_usage_allowed", "reset_credits")})
                    self.save_allowance(updated)
            return
        thread = event.get("threadId")
        if not thread:
            return
        if method == "turn/completed":
            rotation = self.db.execute(
                "SELECT * FROM rotations WHERE successor=? AND phase='successor'", (thread,),
            ).fetchone()
            if rotation and rotation["turn"] == event["turn"].get("id"):
                await self.finish_rotation(rotation["seat"], rotation, event["turn"])
                return
        row = self.db.execute("SELECT * FROM seats WHERE thread=?", (thread,)).fetchone()
        if row is None or row["name"] not in self.project.seats:
            return
        name = row["name"]
        if method == "thread/tokenUsage/updated":
            self.update_context(row, event.get("tokenUsage") or {})
        elif method == "item/completed":
            item = event.get("item") or {}
            turn_id = event.get("turnId")
            if (
                turn_id and turn_id == row["active_turn"] and not row["stopped"]
                and item.get("type") == "agentMessage" and item.get("phase") != "commentary"
                and isinstance(item.get("text"), str)
            ):
                self.answers[thread, turn_id] = item["text"]
        elif method == "turn/completed" and row["active_turn"] == event["turn"].get("id"):
            await self.finish_turn(row, event["turn"])
        elif method == "thread/status/changed":
            state = (event.get("status") or {}).get("type")
            if state in {"notLoaded", "systemError"}:
                self.sessions.forget(thread)

    def update_context(self, row, usage) -> None:
        reading = governor.occupancy(usage)
        if reading is None:
            return
        used, window = reading
        name = row["name"]
        with self.db:
            self.db.execute("UPDATE seats SET used_tokens=?, context_window=? WHERE name=?", (used, window, name))

    async def finish_turn(self, row, turn):
        thread, turn_id, name = row["thread"], turn["id"], row["name"]
        self.sessions.turn_finished(thread, turn_id)
        key = (thread, turn_id)
        answer = self.answers.pop(key, "")
        explicit = key in self.explicit_replies
        self.explicit_replies.discard(key)
        message = self.db.execute("SELECT * FROM messages WHERE thread=? AND turn=?", key).fetchone()
        completed = turn.get("status") == "completed"
        error = (turn.get("error") or {}).get("message") or turn.get("status", "unknown")
        if message and turn.get("status") == "interrupted" and message["error"]:
            error = message["error"]
        if completed and not answer:
            for item in reversed(turn.get("items") or []):
                if item.get("type") == "agentMessage" and item.get("phase") != "commentary":
                    answer = item.get("text", "")
                    break
        cooldown = self.capacity_wait(thread, error) if not completed and not row["stopped"] else None
        with self.db:
            if self.project.budget.prefer_warm_seats:
                recent = self.store.setting(f"seat.warm:{name}")
                if recent and recent["thread"] == thread and recent["turn"] == turn_id:
                    self.store.save_setting(f"seat.warm:{name}", recent | {"finished": self.now()} if completed else None)
            available = completed or not provider_blocked(error)
            state = "recovering" if cooldown else "idle" if available else "error"
            if row["stopped"]:
                state = "offline"
            detail = cooldown or (None if available else error)
            self.db.execute("UPDATE seats SET active_turn=NULL,state=?,error=? WHERE name=?",
                            (state, detail, name))
            if message:
                self.db.execute("UPDATE messages SET state=?,error=? WHERE id=?",
                                ("processed" if completed else "failed", None if completed else error, message["id"]))
                if completed and name == self.project.inbox_seat and message["sender"] == ADMIN and not explicit and answer.strip():
                    self.store.enqueue(name, ADMIN, answer)
        if not completed and provider_blocked(error):
            self.isolate_blocked_session(row, message)
            await self.archive(thread)
            return
        if not completed and name == self.project.manager_seat:
            self.wdog_due = self.now()
        if message and message["kind"] == "handover":
            rotation = self.store.rotation(name)
            if completed and rotation and rotation["handover"]:
                with self.db:
                    self.db.execute("UPDATE rotations SET phase='starting-successor',turn=NULL WHERE seat=?", (name,))
            else:
                await self.fail_rotation(name, "The outgoing turn did not complete a structured handover")

    async def disconnected(self):
        self.connected = False
        await self.sessions.reset()
        self.next_connect = self.now() + 5
        self.answers.clear()
        self.explicit_replies.clear()
        with self.db:
            self.store.save_setting("allowance", {})
            self.db.execute("""
                UPDATE seats SET state='offline', error='Codex App Server disconnected',
                    active_turn=CASE WHEN active_turn='starting' THEN NULL ELSE active_turn END
                WHERE thread IS NOT NULL AND stopped=0 AND state<>'error'
            """)
            self.db.execute("""
                UPDATE messages SET state='uncertain', error='Codex disconnected during delivery'
                WHERE state IN ('dispatching', 'delivered')
            """)
            self.db.execute("""
                UPDATE rotations SET phase='failed', error='Codex disconnected during rotation'
                WHERE phase IN ('handover', 'successor')
            """)

    async def tool(self, thread: str, tool: str, args: dict, turn: str):
        async with self.lock:
            row = self.db.execute("SELECT * FROM seats WHERE thread=?", (thread,)).fetchone()
            op = operations.NATIVE_OPERATIONS.get(tool)
            if (
                row is None or row["name"] not in self.project.seats or row["stopped"]
                or turn is None or row["active_turn"] != turn
                or not operations.can_call(self.project.seats[row["name"]], op)
            ):
                raise ValueError("This operation is unavailable to the calling seat and turn")
            operations.arguments(op, args)
            actor = row["name"]
            rotation = self.store.rotation(actor)
            if rotation and rotation["phase"] == "handover" and op not in {
                "context.handover", "skill.read", "file.read", "file.list", "task.show", "task.list", "objective.list",
                "shared.read", "shared.list", "standing.show", "queue.list",
            }:
                raise ValueError("Only continuity and read operations are available during handover")
            if op not in {"bench.run", "bench.capture", "bench.shell"}:
                result = await self.handle(op, args, actor)
                if op == "message.send" and args["recipient"] == ADMIN:
                    self.explicit_replies.add((thread, turn))
                self.wake.set()
                return result
            task = self.tasks.get_task(args["id"])
            if task["owner"] != actor or task["status"] != "started":
                raise ValueError("A started task assigned to this seat is required")
            if task["pause_reason"] is not None:
                raise ValueError("This task is paused")
            if self.bench_running:
                raise ValueError("Another host bench command is running")
            port_name = args.get("port")
            port = self.bench.ports.get(port_name)
            if port_name is not None and (port is None or port.baud is None):
                raise ValueError("Choose a USB port configured for serial capture")
            details = {"port": port_name} if port else {}
            if op == "bench.capture":
                seconds = integer(args["seconds"], "capture seconds", 1, 60)
                work = usb.capture(port, seconds)
            elif op == "bench.shell":
                details["argv"] = args["argv"]
                trace_port = args.get("trace_port")
                if trace_port is not None:
                    details["trace_port"] = trace_port
                work = bench_shell.run(self.state, actor, args["argv"], args.get("timeout", 30), trace_port)
            else:
                command = self.bench_command(args["name"])
                if command.task is not None and command.task != args["id"]:
                    raise ValueError(f"This host bench command is registered for {command.task}")
                details["name"] = args["name"]
                shared_file = args.get("shared_file")
                if shared_file is not None:
                    details["shared_file"] = shared_file
                work = bench.run(command, self.state, shared_file, port)
            with self.db:
                self.tasks.record(task["seq"], actor, op, self.now(), details)
            self.bench_running = True
        receipt = {"error": "Interrupted"}
        try:
            result = await work
            receipt = {key: value for key, value in result.items()
                       if key in {"exit_code", "timed_out", "truncated"}}
            if port:
                receipt["serial_events"] = len(result.get("serial", result)["events"])
        except (OSError, ValueError, asyncio.CancelledError) as error:
            receipt = {"error": str(error) or "Cancelled"}
            raise
        finally:
            async with self.lock:
                self.bench_running = False
                with self.db:
                    self.tasks.record(task["seq"], actor, "bench.result", self.now(),
                                      details | receipt)
                self.wake.set()
        return result

    def bench_command(self, name):
        command = self.bench.commands.get(name)
        if command is None:
            raise ValueError("Unknown host bench command. Use the bench list tool.")
        return command

    async def dispatch(self, op: str, args: dict, actor: str = ADMIN):
        if actor != ADMIN:
            raise ValueError("Operator channels require an authenticated human")
        if not isinstance(op, str) or not isinstance(args, dict):
            raise ValueError("An operation name and arguments are required")
        async with self.lock:
            if op in operations.OPERATIONS:
                operations.arguments(op, args)
            result = await self.handle(op, args, actor)
            self.wake.set()
            return result

    def send(self, actor, args, *, kind="message"):
        recipient = args.get("recipient")
        if recipient == ADMIN:
            if actor != self.project.inbox_seat:
                raise ValueError("The Strategist is the human's messaging endpoint")
        elif recipient == MAINTENANCE:
            raise ValueError("Maintenance is a sender label. Address a project seat or the human through the Strategist.")
        else:
            self.seat(recipient)
        if recipient == actor:
            raise ValueError("Choose a different seat as recipient")
        body = self.message_body(args.get("body"))
        task_id = args.get("task_id")
        if task_id is not None:
            self.tasks.get_task(task_id)
        with self.db:
            return self.store.enqueue(actor, recipient, body, task_id, kind=kind)

    def queue_page(self, args, seat=None):
        limit = integer(args.get("limit", 20), "queue page size", 1, 50)
        offset = integer(args.get("offset", 0), "queue offset", 0, (1 << 63) - 1)
        budget, busy = self.budget(), self.occupied_turn_slots()
        order = self.ordered_queue(seat, budget=budget)
        states, queued = {}, []
        for entry in order[offset:offset + limit]:
            name = entry["recipient"]
            message = self.store.message(entry["id"])
            declared = name in self.project.seats
            wait = "Recipient is no longer declared"
            if declared:
                if name not in states:
                    states[name] = self.seat_status(name)
                wait = self.delivery_wait(message, states[name], budget, busy, forced=entry["forced"])
            queued.append(message | {"effective_priority": entry["priority"], "delivery_wait": wait,
                                     "force_available": declared,
                                     "earlier_id": entry["first_id"] if entry["first_id"] != entry["id"] else None})
        return {"queued": queued, "previous_offset": max(0, offset - limit) if offset else None,
                "next_offset": offset + limit if offset + limit < len(order) else None}

    def inbox_queue(self, args):
        page = self.queue_page(args)
        if "receipt" in args:
            message = self.store.message(integer(args["receipt"], "message ID", 1, (1 << 63) - 1))
            if message["forced_at"] is not None:
                page["receipt"] = {key: message[key] for key in ("id", "state", "error")}
        return page

    def queue_list(self, args):
        name = args["seat"]
        seat = self.seat_status(name)
        page = self.queue_page(args, name)
        active = self.db.execute(
            "SELECT * FROM messages WHERE thread=? AND turn=?", (seat["thread"], seat["active_turn"]),
        ).fetchone()
        held = [dict(row) for row in self.db.execute("""
            SELECT id,sender,error FROM messages WHERE recipient=? AND state='held' ORDER BY id LIMIT 20
        """, (name,))]
        return {"seat": name, "priority": self.project.seats[name].priority, "state": seat["state"],
                "active": dict(active) if active else None, "held": held, **page}

    def queue_message(self, message_id, *, states=("queued",)):
        message = self.store.message(integer(message_id, "message ID", 1, (1 << 63) - 1))
        if message["state"] not in states:
            raise ValueError(f"Message {message_id} is {message['state']}. Choose a waiting delivery.")
        return message

    def force_message(self, message_id):
        message = self.queue_message(message_id)
        self.seat(message["recipient"])
        earlier = self.db.execute("""
            SELECT MIN(id) FROM messages WHERE sender=? AND recipient=? AND state='queued' AND id<?
        """, (message["sender"], message["recipient"], message["id"])).fetchone()[0]
        if earlier is not None:
            raise ValueError(f"Message #{earlier} goes first on this sender-to-recipient route.")
        with self.db:
            self.db.execute("UPDATE messages SET forced_at=COALESCE(forced_at, ?) WHERE id=?",
                            (self.now(), message["id"]))
        return {"id": message["id"], "state": "queued"}

    def change_queue(self, op, args, actor):
        if op == "queue.cancel":
            message = self.queue_message(args["id"], states=("queued", "held"))
            reason = self.message_body(args["reason"])
            with self.db:
                self.db.execute("UPDATE messages SET state='cancelled', error=? WHERE id=?",
                                (f"Cancelled by {actor}: {reason}", message["id"]))
            return {"id": message["id"], "state": "cancelled", "reason": reason}
        ids = args["ids"]
        if not 1 <= len(ids) <= 100 or len(ids) != len(set(ids)):
            raise ValueError("Provide 1 to 100 distinct queued message IDs")
        for message_id in ids:
            self.queue_message(message_id)
        self.store.reorder_queue(ids)
        return {"order": [row["id"] for row in self.ordered_queue() if row["priority"] > 0][:100]}

    async def interrupt_for_message(self, args, actor):
        message = self.queue_message(args["id"])
        recipient = self.seat(message["recipient"])
        victim = self.seat(args.get("seat", recipient["name"]))
        if actor == victim["name"]:
            raise ValueError("Finish your current turn to free its slot")
        if not self.connected:
            raise ValueError("Codex is disconnected")
        budget = self.budget()
        if not budget["discretionary"]:
            raise ValueError(f"New turns are waiting on budget: {budget['reason']}")
        if recipient["stopped"] or recipient["state"] in {"error", "recovering"}:
            raise ValueError("The recipient is unavailable")
        if not victim["thread"] or victim["active_turn"] in {None, TURN_PENDING} or victim["stopped"]:
            raise ValueError("Choose a seat with an active turn")
        for name in {recipient["name"], victim["name"]}:
            rotation = self.store.rotation(name)
            if rotation and rotation["phase"] != "failed":
                raise ValueError("Wait for the seat handover to finish")
        if (recipient["name"] != victim["name"]
                and (recipient["active_turn"] or self.occupied_turn_slots() != budget["max_concurrent"])):
            raise ValueError("Interrupt the recipient itself, or choose one active seat when all turn slots are in use")
        self.store.reorder_queue([message["id"]])
        try:
            await self.runtime.interrupt(victim["thread"], victim["active_turn"])
        except CodexError as exc:
            self.wake.set()
            return {"interrupt_requested": False, "promoted": message["id"], "error": str(exc)}
        with self.db:
            self.db.execute("UPDATE messages SET error=? WHERE thread=? AND turn=? AND state='delivered'",
                            (f"Interrupted by {actor} to prioritize message {message['id']}",
                             victim["thread"], victim["active_turn"]))
        return {"interrupt_requested": True, "seat": victim["name"], "promoted": message["id"],
                "next_for_recipient": self.ordered_queue(recipient["name"])[0]["id"]}

    def standing_authorizations(self, op, args, actor):
        if op == "standing.set":
            if actor not in {ADMIN, self.project.inbox_seat}:
                raise ValueError("Only the operator and the Strategist can update standing authorizations")
            return {"body": standing.write(self.state, args.get("body"))}
        if actor != self.project.inbox_seat:
            raise ValueError("Only the Strategist can look up operator Inbox decisions")
        message_id = integer(args.get("id"), "Inbox message ID", 1, (1 << 63) - 1)
        message = self.store.message(message_id)
        if message["sender"] != ADMIN or message["recipient"] != self.project.inbox_seat:
            raise ValueError("Choose an actual decision from a human Inbox message")
        return {"id": message_id, "body": message["body"]}

    @staticmethod
    def message_body(body):
        if not isinstance(body, str) or not body.strip() or len(body.encode("utf-8")) > MAX_MESSAGE:
            raise ValueError("Message body must be nonempty and at most 16 KiB")
        return body.strip()

    def inbox(self, op, args):
        strategist = self.project.inbox_seat
        if op == "inbox.history":
            after = integer(args.get("after", 0), "message cursor", 0, (1 << 63) - 1)
            return [dict(row) for row in self.db.execute("""
                SELECT id,sender,recipient,body,timestamp,state FROM messages
                WHERE id>? AND (
                    (recipient=? AND (sender=? OR (sender=? AND kind='maintenance-update')))
                    OR (sender=? AND recipient=?)
                )
                ORDER BY id
            """, (after, strategist, ADMIN, MAINTENANCE, strategist, ADMIN))]
        body = self.message_body(args.get("body"))
        authorize = boolean(args.get("authorize", False), "authorize")
        with self.db:
            objective = None
            if authorize:
                # The objective INSERT and the routing record share the transaction.
                self.db.execute("BEGIN")
                objective = self.tasks.handle("objective.create", {"body": body}, ADMIN)
                body = f"Approved work {objective['id']}\n\n{body}"
            message = self.store.enqueue(
                ADMIN, strategist, body, kind="authorization" if authorize else "message",
            )
        result = {key: message[key] for key in ("id", "state")}
        if objective:
            result["objective"] = objective["id"]
        return result

    def inbox_activity(self):
        seats = [
            row for row in self.db.execute("""
                SELECT name, state, rotations.phase,
                    EXISTS(SELECT 1 FROM messages WHERE recipient=seats.name AND state='queued') AS queued
                FROM seats LEFT JOIN rotations ON rotations.seat=seats.name ORDER BY name
            """) if row["name"] in self.project.seats
        ]
        open_tasks, stalled_tasks = self.db.execute("""
            SELECT COUNT(*), COUNT(CASE WHEN status='stalled' THEN 1 END)
            FROM tasks WHERE status NOT IN ('completed', 'failed', 'obsolete')
        """).fetchone()
        working = [seat["name"] for seat in seats
                   if seat["state"] == "working" or seat["phase"] == "successor"]
        details = []
        for name in working:
            task_id = self.seat_status(name).get("active_task")
            details.append({
                "name": name, "template": self.project.seats[name].template, "task_id": task_id,
                "title": self.tasks.get_task(task_id)["title"] if task_id else None,
            })
        return {
            "connected": self.connected,
            "working": working,
            "working_details": details,
            "queued": sum(seat["queued"] and seat["state"] != "budget-paused" for seat in seats),
            "budget_waiting": sum(seat["queued"] and seat["state"] == "budget-paused" for seat in seats),
            "unavailable": sum(seat["state"] == "error" or seat["state"] == "offline" and seat["queued"]
                               for seat in seats),
            "open_tasks": open_tasks,
            "stalled_tasks": stalled_tasks,
            "held_messages": self.db.execute("SELECT COUNT(*) FROM messages WHERE state='held'").fetchone()[0],
            "uncertain_messages": self.db.execute("SELECT COUNT(*) FROM messages WHERE state='uncertain'").fetchone()[0],
            "recovering": sum(seat["state"] == "recovering" for seat in seats),
        }

    def inbox_task_summary(self):
        seats = {name: self.seat_status(name) for name in self.project.seats}
        tasks = self.tasks.outstanding()
        for task in tasks:
            owner = seats.get(task["owner"], {})
            task["owner_state"] = owner.get("state")
            activity = task["status"]
            if task["paused"]:
                activity = "paused"
            elif task["status"] == "started":
                if owner.get("active_task") == task["id"]:
                    activity = "running"
                elif owner.get("state") in {"error", "offline", "recovering"}:
                    activity = "blocked"
                else:
                    activity = "waiting"
            task["activity"] = activity

        budget = self.budget()
        busy = self.occupied_turn_slots()
        groups = {}
        for name, seat in sorted(seats.items()):
            messages = self.db.execute("""
                SELECT * FROM messages WHERE recipient=? AND state IN ('queued','held') ORDER BY id
            """, (name,))
            for message in messages:
                reason = self.delivery_wait(message, seat, budget, busy)
                entry = groups.setdefault((name, reason), {
                    "seat": name, "count": 0, "reason": reason, "task_ids": set(),
                })
                entry["count"] += 1
                if message["task_id"]:
                    entry["task_ids"].add(message["task_id"])
        queues = [entry | {"task_ids": sorted(entry["task_ids"])} for entry in groups.values()]
        issues = [dict(row) for row in self.db.execute("""
            SELECT messages.id, messages.recipient AS seat, messages.task_id,
                   messages.state, generations.generation
            FROM messages LEFT JOIN generations ON generations.thread=messages.thread
            WHERE messages.state IN ('uncertain', 'blocked') ORDER BY messages.id DESC LIMIT 20
        """) if row["seat"] in seats]
        return {"tasks": tasks, "queues": queues} | ({"issues": issues} if issues else {})

    async def session_view(self, name, args):
        seat = self.seat_status(name)
        generations = [row["generation"] for row in self.store.history(name)]
        generation = args.get("generation", seat["generation"])
        if not generations:
            raise ValueError(f"{name} has no Codex session yet")
        generation = integer(generation, "Session generation", 1, (1 << 31) - 1)
        if generation not in generations:
            raise ValueError(f"No session generation {generation} for {name}")
        thread = self.db.execute(
            "SELECT thread FROM generations WHERE seat=? AND generation=?", (name, generation),
        ).fetchone()["thread"]
        cursor = args.get("cursor")
        if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 1024):
            raise ValueError("Invalid session cursor")
        view = {"seat": name, "thread": thread, "generation": generation, "generations": generations,
                "state": seat["state"] if thread == seat["thread"] else "archived",
                "turns": [], "next_cursor": None}
        try:
            if not self.connected:
                raise CodexError("Codex is disconnected")
            view.update(await self.runtime.read_turns(thread, cursor))
        except CodexError as exc:
            view["unavailable"] = str(exc)
        return view

    def inbox_objectives(self):
        rows = self.db.execute("""
            SELECT o.*,
                COUNT(CASE WHEN t.status IN ('backlog', 'assigned') THEN 1 END) AS queued,
                COUNT(CASE WHEN t.status='started' THEN 1 END) AS started,
                COUNT(CASE WHEN t.status='stalled' THEN 1 END) AS stalled,
                COUNT(CASE WHEN t.status='submitted' THEN 1 END) AS submitted,
                COUNT(CASE WHEN t.status='completed' THEN 1 END) AS completed,
                COUNT(CASE WHEN t.status='obsolete' THEN 1 END) AS obsolete
            FROM objectives o LEFT JOIN tasks t ON t.objective_seq=o.seq
            GROUP BY o.seq ORDER BY o.seq DESC
        """)
        stages = ("queued", "started", "stalled", "submitted", "completed", "obsolete")
        return [
            self.tasks.objective(row) | {"counts": {stage: row[stage] for stage in stages
                                                   if stage != "obsolete" or row[stage]}}
            for row in rows
        ]

    def scoped_write(self, seat, args):
        path = files.file_path(self.project, seat, args["path"], write=True)
        for task in self.tasks.active(seat.name):
            if task["status"] != "started" or task["paused"]:
                continue
            if not task["write_scope"] or any(path.is_relative_to(Path(scope)) for scope in task["write_scope"]):
                return files.write_file(self.project, seat, args["path"], args["content"])
        raise ValueError("A started task covering this file is required")

    def assign_gate(self, name):
        self.seat(name)
        rotation = self.store.rotation(name)
        if rotation and rotation["phase"] != "failed":
            raise ValueError(f"{name} is waiting for a context rotation")

    def assign_task(self, args, actor):
        name = args["seat"]
        self.assign_gate(name)
        if "task_report" not in self.project.seats[name].capabilities:
            raise ValueError("Assigned seats must be able to report progress")
        previous = self.tasks.get_task(args["id"])
        owner = previous["owner"]
        if previous["status"] not in REASSIGNABLE or owner == name:
            return self.tasks.handle("task.assign", args, actor)

        old_seat = self.store.seat(owner)
        rotation = self.store.rotation(owner)
        if (old_seat and old_seat["active_turn"]) or (rotation and rotation["phase"] == "successor"):
            raise ValueError(f"Wait for {owner}'s current turn to finish before reassigning {args['id']}")

        with self.db:
            self.db.execute("BEGIN")
            task = self.tasks.handle("task.assign", args, actor)
            self.store.supersede_assignment(task["id"], owner)
            self.db.execute("DELETE FROM settings WHERE key=?", (f"git_approval:{task['id']}",))
            return task

    def close_task(self, op, args, actor):
        task = self.tasks.get_task(args["id"])
        if op == "task.obe" and task["status"] == "obsolete":
            return self.tasks.handle(op, args, actor)
        owner = self.store.seat(task["owner"])
        if owner and owner["active_turn"]:
            raise ValueError(f"Wait for {task['owner']}'s current turn to finish before closing {args['id']}")
        with self.db:
            self.db.execute("BEGIN")
            closed = self.tasks.handle(op, args, actor)
            reason = "Task marked OBE" if op == "task.obe" else "Task closed as failed"
            self.db.execute("""
                UPDATE messages SET state='cancelled', error=?
                WHERE task_id=? AND kind='assignment' AND state IN ('queued', 'failed', 'uncertain')
            """, (reason, args["id"]))
            self.db.execute("DELETE FROM settings WHERE key=?", (f"git_approval:{args['id']}",))
            return closed

    async def git_status(self, actor):
        seat = self.project.seats.get(actor)
        if seat is None:
            raise ValueError("Git status is scoped to a seat. Operators can use Git from the project folder.")
        repo = self.project.repository
        scope = list(dict.fromkeys(root.relative_to(repo).as_posix() for root in seat.read + seat.write))
        if not scope:
            raise ValueError("Git status requires a readable repository directory")
        result = await asyncio.to_thread(gitops.status, repo, scope)
        visible = []
        for change in result["changes"]:
            try:
                path = files.file_path(self.project, seat, change["path"], write=False)
                if (repo / path).resolve() == repo / path:
                    visible.append(change)
            except (OSError, RuntimeError, ValueError):
                continue
        return result | {"changes": visible[:500], "truncated": len(visible) > 500}

    def commit_task(self, task_id):
        task = self.tasks.task(self.tasks.get_task(task_id))
        if task["paused"]:
            raise ValueError("This task is paused")
        name = task["owner"]
        if name not in self.project.seats or "git_commit" not in self.project.seats[name].capabilities:
            raise ValueError("This task has no assignee with Git commit authority")
        roots = self.project.seats[name].write
        scope = self.tasks.scope_paths(task["write_scope"])
        if not scope or not all(any(path.is_relative_to(root) for root in roots) for path in scope):
            raise ValueError("A task approved for Git requires an explicit write scope within the assignee's directories")
        return task

    async def authorize_commit(self, task_id):
        task = self.commit_task(task_id)
        if task["status"] not in {"assigned", "started"}:
            raise ValueError("Authorize a local commit while the task is assigned or started")
        target = await asyncio.to_thread(gitops.current, self.project.repository)
        grant = {
            "id": task["id"], "seat": task["owner"], "scope": task["write_scope"],
            "target": target, "authorized_at": self.now(),
        }
        with self.db:
            self.store.save_setting(f"git_approval:{task['id']}", grant)
            self.tasks.record(self.tasks.get_task(task["id"])["seq"], ADMIN, "authorize-commit", self.now(), grant)
        return grant

    async def commit_scoped(self, actor, args):
        task = self.commit_task(args["id"])
        grant_key = f"git_approval:{task['id']}"
        grant = self.store.setting(grant_key)
        if actor != task["owner"] or task["status"] != "started":
            raise ValueError("Only the seat performing this started task can make its scoped commit")
        if not grant or grant.get("used_commit") or grant["seat"] != actor or grant["scope"] != task["write_scope"]:
            raise ValueError("One-time operator authorization is required for this local commit")
        message = args["message"].strip()
        if not message or len(message.encode("utf-8")) > 1024:
            raise ValueError("Commit message must be nonempty and at most 1 KiB")
        result = await asyncio.to_thread(
            gitops.commit, self.project.repository, grant["scope"], grant["target"],
            f"{message}\n\nTinyRig-Task: {task['id']}\nTinyRig-Seat: {actor}",
        )
        with self.db:
            self.store.save_setting(grant_key, grant | {"used_commit": result["head"]})
            self.tasks.record(self.tasks.get_task(task["id"])["seq"], actor, "commit", self.now(), result)
        return result

    def effective_seat(self, name):
        seat = self.project.seats[name]
        settings = self.store.setting(f"seat.model:{name}")
        return replace(seat, **settings) if settings else seat

    async def seat_models(self, op, args):
        name = args.get("seat", self.project.inbox_seat)
        self.seat(name)
        catalogue = {}
        if self.connected:
            try:
                async with asyncio.timeout(sessions.CHECK_TIMEOUT_SECONDS):
                    catalogue = await self.runtime.models()
            except (CodexError, TimeoutError) as exc:
                if op == "seat.models.set":
                    raise ValueError("Could not load the Codex model list. Try again shortly.") from exc

        if op == "seat.models.set":
            model, effort = args.get("model"), args.get("effort")
            configured = self.project.seats[name]
            if model == "" and effort == "":
                # Explicitly restore the provider default after a turn-level override.
                default = next((key for key, entry in catalogue.items() if entry["default"]), None)
                if configured.model is None and default is None:
                    raise ValueError("Codex did not report a default model")
                settings = None if configured.model else {"model": default, "effort": configured.effort}
            elif isinstance(model, str) and model in catalogue and effort in catalogue[model]["efforts"]:
                settings = {"model": model, "effort": effort}
            else:
                raise ValueError("Choose a model and reasoning level that Codex currently offers")
            with self.db:
                self.store.save_setting(f"seat.model:{name}", settings)
                self.store.save_setting(f"seat.warm:{name}", None)

        seats = [self.effective_seat(seat) for seat in self.project.seats]
        return {"seat": name, "catalogue": catalogue, "seats": [
            {"name": seat.name, "model": seat.model, "effort": seat.effort} for seat in seats
        ]}

    async def handle(self, op, args, actor):
        name = args.get("seat")
        if op == "environment.packages.status":
            return {
                "enabled": os.environ.get("TINYRIG_MANAGE_PACKAGES") == "1",
                "installed": self.store.setting("managed_packages", []),
                "request": self.store.setting("package_request"),
            }
        if op == "environment.packages.set":
            if os.environ.get("TINYRIG_MANAGE_PACKAGES") != "1":
                raise ValueError("Start this container with managed packages enabled")
            task = self.tasks.get_task(args["id"])
            if actor == ADMIN or task["owner"] != actor or task["status"] != "started" or task["pause_reason"]:
                raise ValueError("A started, unpaused Environment assignment is required")
            packages = package_names(args["packages"])
            existing = self.store.setting("package_request")
            if existing and existing["state"] == "queued":
                raise ValueError("A package rebuild is already queued")
            if packages == self.store.setting("managed_packages", []):
                return {"state": "applied", "packages": packages}
            with self.db:
                record = {"packages": packages, "seat": actor, "task": args["id"], "state": "queued"}
                self.store.save_setting("package_request", record)
            return record
        if op in {"container.packages.drain", "container.packages.finish"}:
            if actor != ADMIN:
                raise ValueError("The host launcher owns package rebuilds")
            if op.endswith(".drain"):
                self.package_drain_until = self.now() + 15
                busy = self.db.execute("SELECT 1 FROM seats WHERE active_turn IS NOT NULL").fetchone()
                rotating = self.db.execute("SELECT 1 FROM rotations WHERE phase IN ('handover','successor')").fetchone()
                return {"ready": not (busy or rotating or self.bench_running)}
            record = self.store.setting("package_request")
            if record and record["state"] == "queued":
                error = args.get("error")
                receipt = None
                if not error and record["packages"] and PACKAGE_RECEIPT.is_file():
                    rows = PACKAGE_RECEIPT.read_text().splitlines()
                    receipt = {
                        "command": f"{APT_INSTALL} {' '.join(record['packages'])}",
                        "exit_code": 0,
                        "packages": [
                            dict(zip(("name", "version", "status"), row.split("\t"), strict=True))
                            for row in rows
                        ],
                    }
                with self.db:
                    self.store.save_setting("package_request", record | {
                        "state": "failed" if error else "applied", "error": error, "receipt": receipt,
                    })
                    if not error:
                        self.store.save_setting("managed_packages", record["packages"])
                    body = f"Factory package rebuild failed: {error}" if error else (
                        f"The factory restarted with the managed packages: {', '.join(record['packages']) or '(empty list)'}. "
                        "Use environment.packages.status for the Debian package receipt, then verify the tools in your current container."
                    )
                    self.store.enqueue("tinyrig", record["seat"], body, task_id=record["task"], kind="task-control")
            self.package_drain_until = 0
            return {"finished": True}
        if op in {"task.close-failed", "task.obe"}:
            return self.close_task(op, args, actor)
        if op == "task.assign":
            if name == self.project.manager_seat:
                raise ValueError("The Project Manager coordinates work. Assign this task to an execution seat.")
            return self.assign_task(args, actor)
        if op == "task.reject":
            self.assign_gate(self.tasks.get_task(args.get("id"))["owner"])
        if op == "task.authorize-commit":
            return await self.authorize_commit(args.get("id"))
        if op.startswith(("task.", "objective.")):
            if op == "objective.create":
                args = {"body": self.message_body(args.get("body"))}
            return self.tasks.handle(op, args, actor)
        match op:
            case "seat.models" | "seat.models.set":
                if actor != ADMIN:
                    raise ValueError("Only the operator can configure seat models")
                return await self.seat_models(op, args)
            case "status":
                return {"project": self.project.name, "connected": self.connected,
                        "seats": [self.seat_status(seat) for seat in self.project.seats],
                        "budget": self.budget(), "watchdog": self.watchdog()}
            case "inspect":
                self.seat(name)
                seat = self.project.seats[name]
                result = self.project.inspect(name) | {"tools": operations.native_tools(seat)}
                if "bench" in seat.capabilities:
                    result["bench_commands"] = {key: value.description for key, value in self.bench.commands.items()}
                    result["bench_usb_ports"] = list(self.bench.ports)
                if "bench_shell" in seat.capabilities:
                    result["bench_shell_devices"] = [str(path) for path in bench_shell.devices()]
                    result["usb_trace_ports"] = usb_trace.ports()
                return result
            case "prompt.inspect":
                return self.project.inspect_prompts(name)
            case "seat.list":
                return [self.seat_status(seat.name) | {"template": seat.template, "priority": seat.priority,
                                                     "capabilities": sorted(seat.capabilities)}
                        for seat in self.project.seats.values()]
            case "context.status":
                return [self.seat_status(seat) for seat in self.project.seats]
            case "seat.status":
                return self.seat_status(name)
            case "seat.start" | "seat.resume":
                return await self.activate(name)
            case "seat.stop":
                return await self.stop(name)
            case "message.send":
                return self.send(actor, args)
            case "maintenance.send":
                if actor != ADMIN:
                    raise ValueError("Only the operator control channel can send harness updates")
                if args.keys() - {"body", "task_id"}:
                    raise ValueError("A maintenance update accepts only a body and an optional task ID")
                return self.send(MAINTENANCE, args | {"recipient": self.project.inbox_seat}, kind="maintenance-update")
            case "maintenance.list":
                if actor != ADMIN:
                    raise ValueError("Only the operator can read archived maintenance reports")
                return [dict(row) for row in self.db.execute(
                    "SELECT * FROM messages WHERE recipient=? OR sender=? ORDER BY id DESC LIMIT 100",
                    (MAINTENANCE, MAINTENANCE),
                )]
            case "standing.show":
                return {"body": standing.read(self.state), "max_bytes": standing.MAX_BYTES}
            case "standing.set" | "standing.source":
                return self.standing_authorizations(op, args, actor)
            case "inbox.queue" | "queue.force":
                if actor != ADMIN:
                    raise ValueError("Only the operator can force a delivery or inspect the Inbox queue")
                return self.force_message(args.get("id")) if op == "queue.force" else self.inbox_queue(args)
            case "queue.list":
                if actor not in {ADMIN, self.project.inbox_seat, self.project.manager_seat}:
                    raise ValueError("Only the operator, Strategist or Project Manager can inspect any seat’s queue")
                return self.queue_list(args)
            case "queue.cancel" | "queue.reorder" | "queue.interrupt":
                if actor not in {ADMIN, self.project.manager_seat}:
                    raise ValueError("Only the Project Manager or operator can change the queue")
                if op == "queue.interrupt":
                    return await self.interrupt_for_message(args, actor)
                return self.change_queue(op, args, actor)
            case "message.list":
                seat = self.seat_status(name)
                budget = self.budget()
                busy = self.occupied_turn_slots()
                rows = self.db.execute(
                    "SELECT * FROM messages WHERE sender=? OR recipient=? ORDER BY id DESC LIMIT 100",
                    (name, name),
                )
                return [dict(row) | {"delivery_wait": self.delivery_wait(row, seat, budget, busy)}
                        if row["state"] in {"queued", "held"} and row["recipient"] == name else dict(row) for row in rows]
            case "message.retry":
                message = self.store.message(args.get("id"))
                if provider_blocked(message["error"]) or message["state"] == "blocked":
                    raise ValueError("Codex blocked this delivery. The original delivery is preserved.")
                if message["state"] not in {"failed", "uncertain"} or message["kind"] == "handover":
                    raise ValueError("Only failed or uncertain regular messages can be retried")
                recipient = self.seat(message["recipient"])
                if recipient["active_turn"] and message["turn"] == recipient["active_turn"]:
                    raise ValueError("Wait for the current turn to finish before retrying this delivery")
                if (not recipient["stopped"] and not recipient["active_turn"] and recipient["thread"]
                        and not await self.resume(recipient["name"])):
                    raise ValueError("Resume the recipient's native thread before retrying this delivery")
                with self.db:
                    self.db.execute("UPDATE messages SET state='queued',thread=NULL,turn=NULL,error=NULL,forced_at=NULL WHERE id=?",
                                    (message["id"],))
                return self.store.message(message["id"])
            case "inbox.history" | "inbox.send":
                return self.inbox(op, args)
            case "inbox.activity":
                return self.inbox_activity()
            case "inbox.task_summary":
                return self.inbox_task_summary()
            case "inbox.objectives":
                return self.inbox_objectives()
            case "context.history":
                self.seat(name)
                return self.store.history(name)
            case "context.session":
                if actor != ADMIN:
                    raise ValueError("Only the operator can view Codex sessions")
                return await self.session_view(name, args)
            case "context.rotate":
                return self.request_rotation(name, boolean(args.get("checkpoint", False), "checkpoint"))
            case "context.handover":
                return self.save_handover(actor, args)
            case "budget.status":
                return self.budget()
            case "budget.history":
                return self.store.budget_history()
            case "budget.dial":
                if actor != ADMIN:
                    raise ValueError("Only the operator can adjust the budget dials")
                if not args or args.keys() - {"speed", "target"}:
                    raise ValueError("Provide a speed or reset target adjustment")
                with self.db:
                    if "speed" in args:
                        self.store.save_setting("budget_speed", integer(args["speed"], "burn rate", 0, 100))
                        self.store.save_setting("budget_paused", False)
                        self.store.save_setting("budget_override", False)
                    if "target" in args:
                        self.store.save_setting("budget_target", number(args["target"], "reset target", 0, 100))
                        if self.store.setting("budget_speed") is None:
                            self.store.save_setting("budget_speed", 50)
                return self.budget()
            case "budget.pause" | "budget.resume" | "budget.target":
                with self.db:
                    if op == "budget.target":
                        self.store.save_setting("budget_target", number(args.get("percent"), "budget target", 0, 100))
                    else:
                        self.store.save_setting("budget_paused", op == "budget.pause")
                        self.store.save_setting("budget_override", boolean(args.get("override", False), "override"))
                        self.store.save_setting("budget_speed", None)
                return self.budget()
            case "watchdog.status":
                return self.watchdog()
            case "watchdog.enable" | "watchdog.disable" | "watchdog.interval":
                with self.db:
                    if op == "watchdog.interval":
                        self.store.save_setting("watchdog_interval",
                                                number(args.get("minutes"), "watchdog interval", 0.01, 1440))
                    else:
                        self.store.save_setting("watchdog_enabled", op == "watchdog.enable")
                self.wdog_due = self.now() + self.watchdog()["interval_minutes"] * 60
                return self.watchdog()
            case "skill.read":
                for skill in self.project.seats[actor].skills:
                    if skill.name == args["name"]:
                        return {"name": skill.name, "instructions": skill.instructions}
                raise ValueError("Skill is not selected for this seat")
            case "file.list":
                return files.list_directory(self.project, self.project.seats[actor], args["path"])
            case "file.read":
                return files.read_file(self.project, self.project.seats[actor], args["path"])
            case "file.write":
                return self.scoped_write(self.project.seats[actor], args)
            case "shared.list":
                return files.list_entries(self.state / "shared", files.shared_path(args["path"], directory=True))
            case "shared.read":
                return files.read_text(self.state / "shared", files.shared_path(args["path"]))
            case "shared.write":
                relative = files.shared_path(args["path"], owner=actor)
                return files.write_text(self.state / "shared", relative, args["content"])
            case "shared.remove":
                relative = files.shared_path(args["path"], owner=actor)
                return files.remove_shared_file(self.state / "shared", relative)
            case "bench.list":
                return [{"name": name, "description": command.description, "timeout": command.timeout,
                         "task": command.task, "accepts_shared_file": command.accepts_shared_file}
                        for name, command in self.bench.commands.items()]
            case "bench.inspect":
                return bench.inspect(self.bench_command(args["name"]))
            case "bench.devices":
                return {name: usb.inventory(port) | {"baud": port.baud, "assert_dtr": port.assert_dtr}
                        for name, port in self.bench.ports.items()}
            case "git.status":
                return await self.git_status(actor)
            case "git.commit":
                return await self.commit_scoped(actor, args)
            case _:
                raise ValueError(f"Unknown operation: {op}")
