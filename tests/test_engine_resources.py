import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from tinyrig import governor
from tinyrig.config import BudgetPolicy, LocalInference, load
from tinyrig.engine import Engine
from tinyrig.store import BUDGET_BUCKET_SECONDS, Store
from tinyrig.deployment import Deployment
from tinyrig.operations import HANDOVER_FIELDS

ROOT = Path(__file__).resolve().parents[1]
WEEK = 7 * 86400


class Clock:
    def __init__(self):
        self.now = 2_000_000

    def __call__(self):
        return self.now


class Runtime:
    def __init__(self, engine):
        self.engine = engine
        self.turns = []
        self.archives = []
        self.resumes = []
        self.failure = None

    async def open(self):
        pass

    async def close(self):
        pass

    async def limits(self):
        return {"rateLimits": {"primary": {
            "usedPercent": 1, "windowDurationMins": 10080, "resetsAt": self.engine.now() + WEEK / 2,
        }}}

    async def start(self, seat, tools, generation):
        if self.failure:
            raise self.failure
        return f"{seat.name}-{generation}"

    async def connection_alive(self):
        return True

    async def thread_status(self, thread):
        return "notLoaded"

    async def turn_receipt(self, thread, turn):
        return None

    async def resume(self, seat, thread):
        self.resumes.append(thread)
        return "idle"

    async def turn(self, seat, thread, text, *, writable=True):
        turn = f"turn-{len(self.turns) + 1}"
        self.turns.append((seat.name, thread, turn, text, writable))
        return turn

    async def interrupt(self, thread, turn):
        await self.complete(thread, turn, status="interrupted")

    async def archive(self, thread):
        self.archives.append(thread)

    async def complete(self, thread, turn, status="completed"):
        self.engine.emit("turn/completed", {"threadId": thread, "turn": {"id": turn, "status": status}})


def project():
    return load(ROOT / "factory.toml", ROOT / "examples/two-modules/project.toml")


async def created_task(engine, seat="formatter"):
    objective = await engine.dispatch("objective.create", {"body": "Demonstrate an approved, scoped formatter change."})
    task = await engine.dispatch("task.create", {
        "title": "Format names", "description": "Update formatter", "criteria": "Produce examples",
        "objective": objective["id"], "owner": seat,
    })
    await engine.dispatch("message.send", {"recipient": seat, "body": "Coordinate the change.", "task_id": task["id"]})
    return task["id"]


def test_linear_governor_handles_catch_up_short_windows_reset_and_unknown():
    start = 2 * WEEK
    now = start + WEEK * 0.6
    policy = BudgetPolicy()
    raw = {"rateLimits": {"primary": {
        "usedPercent": 30, "resetsAt": start + WEEK, "windowDurationMins": 10080,
    }}}
    allowance = governor.snapshot(raw, now)

    def status(allowance, clock=now, override=False, paused=False):
        return governor.budget_status(policy, allowance, clock, paused=paused, target=10, override=override)

    paced = status(allowance)
    assert paced["resets_at"] == start + WEEK
    assert paced["discretionary"] and paced["ideal_used_percent"] == 54
    assert paced["catch_up_percent"] == 24 and paced["available_percent_per_hour"] > 0
    assert not status(allowance, paused=True)["discretionary"]
    raw["rateLimits"]["secondary"] = {
        "usedPercent": 99, "resetsAt": now + 40, "windowDurationMins": 300,
    }
    assert not status(governor.snapshot(raw, now))["discretionary"]
    raw["ordinaryUsageAllowed"] = False
    assert status(governor.snapshot(raw, now), override=True)["hard_limit"]
    assert status(allowance, clock=start + WEEK)["telemetry"] == "unknown"
    assert not status({})["discretionary"]
    assert status({}, override=True)["reason"] == "reset target requires fresh telemetry"


def test_empty_rate_limit_notification_preserves_cloud_headroom(tmp_path):
    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "project.db", clock)
        await engine.open(Runtime(engine))
        try:
            observation = engine.store.setting("allowance")
            clock.now += 1
            engine.emit("account/rateLimits/updated", {"rateLimits": {
                "limitId": "codex", "primary": None, "secondary": None,
            }})
            await engine.step()
            assert engine.store.setting("allowance") == observation
            assert engine.budget()["discretionary"]
        finally:
            await engine.close()

    asyncio.run(verify())


def test_pacing_keeps_turns_queued_until_the_visible_plan_exceeds_usage(tmp_path):
    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "visible-plan.db", clock)
        runtime = Runtime(engine)
        await engine.open(runtime)

        async def set_plan(percent):
            engine.emit("account/rateLimits/updated", {"rateLimits": {"primary": {
                "usedPercent": 6, "windowDurationMins": 10080, "resetsAt": clock.now + WEEK * (1 - percent / 100),
            }}})
            await engine.step()
            return engine.budget()

        try:
            message = await engine.dispatch("inbox.send", {"body": "Check the example."})
            for raw_plan, visible_plan in ((5.2, 5.2), (6.01, 6)):
                status = await set_plan(raw_plan)
                assert status["used_percent"] == 6 and status["ideal_used_percent"] == visible_plan
                assert status["available_now_percent"] == 0 and not status["discretionary"]
                assert engine.store.message(message["id"])["state"] == "queued"
                assert not runtime.turns

            status = await set_plan(6.4)
            assert status["ideal_used_percent"] == 6.4
            assert status["available_now_percent"] == 0.4 and status["discretionary"]
            assert engine.store.message(message["id"])["state"] == "delivered"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_concurrency_respects_the_reset_reserve_and_shorter_window():
    clock = Clock()
    policy = BudgetPolicy(max_concurrent=5)

    def slots(used, short_used):
        allowance = governor.snapshot({"rateLimits": {
            "primary": {"usedPercent": used, "windowDurationMins": 10080, "resetsAt": clock.now + WEEK / 2},
            "secondary": {"usedPercent": short_used, "windowDurationMins": 300, "resetsAt": clock.now + 1800},
        }}, clock.now)
        return governor.budget_status(policy, allowance, clock.now, paused=False, target=10, override=False, speed=100)

    assert slots(89, 10)["max_concurrent"] == 1
    assert slots(10, 96)["max_concurrent"] == 3
    ample = slots(10, 10)
    assert ample["max_concurrent"] == ample["configured_max_concurrent"] == 5

    settings = {"paused": False, "target": 0, "override": True}
    assert governor.budget_status(policy, {}, clock.now, **settings)["max_concurrent"] == 1
    assert governor.budget_status(replace(policy, enabled=False), {}, clock.now, **settings)["max_concurrent"] == 5


def test_turns_scale_with_allowance_without_interrupting_work(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "concurrency.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)

        async def observe(used):
            reading = await runtime.limits()
            reading["rateLimits"]["primary"]["usedPercent"] = used
            engine.emit("account/rateLimits/updated", reading)
            await engine.step()

        try:
            for seat in ("strategist", "project_manager", "formatter", "normalizer", "builder"):
                await engine.dispatch("message.send", {"recipient": seat, "body": "Check the example."})
            await observe(49)
            assert len(runtime.turns) == engine.budget()["max_concurrent"] == 1

            await observe(30)
            assert len(runtime.turns) == engine.budget()["max_concurrent"] == 3
            running = list(runtime.turns)
            await observe(49)
            assert engine.budget()["max_concurrent"] == 1
            assert engine.occupied_turn_slots() == len(runtime.turns) == 3

            for remaining, (_, thread, turn, _, _) in zip((2, 1, 0), running):
                await runtime.complete(thread, turn)
                await engine.step()
                if remaining:
                    assert len(runtime.turns) == 3 and engine.occupied_turn_slots() == remaining
            assert len(runtime.turns) == 4 and engine.occupied_turn_slots() == 1

            await observe(30)
            assert len(runtime.turns) == 5 and engine.occupied_turn_slots() == 2
        finally:
            await engine.close()

    asyncio.run(verify())


def test_dynamic_target_controls_turns_even_with_override_or_unknown_telemetry(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "target.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await engine.dispatch("budget.target", {"percent": 52})
            await engine.dispatch("budget.resume", {"override": True})
            engine.next_limits = engine.now() + 60
            with engine.db:
                engine.store.save_setting("allowance", {})
            message = await engine.dispatch("inbox.send", {"body": "A human question"})
            await engine.step()
            assert engine.budget()["admission_stopped"]
            assert not runtime.turns and engine.store.message(message["id"])["state"] == "queued"

            reading = await runtime.limits()
            reading["rateLimits"]["primary"]["usedPercent"] = 48
            engine.emit("account/rateLimits/updated", reading)
            await engine.step()
            assert engine.budget()["reason"] == "reset target reached"
            assert not runtime.turns

            reading["rateLimits"]["primary"]["usedPercent"] = 90
            reading["rateLimits"]["secondary"] = {
                "usedPercent": 95, "windowDurationMins": 300, "resetsAt": engine.now() + 50,
            }
            await engine.dispatch("budget.target", {"percent": 6})
            engine.emit("account/rateLimits/updated", reading)
            await engine.step()
            assert runtime.turns[-1][0] == "strategist"
            assert engine.budget()["available_now_percent"] == 4
            assert "minimum_remaining_percent" not in engine.budget()
        finally:
            await engine.close()

    asyncio.run(verify())


def test_api_key_admits_assignments_without_chatgpt_allowance(tmp_path):
    class ApiRuntime(Runtime):
        auth_mode = "apiKey"

        async def limits(self):
            return {}

    async def verify():
        engine = Engine(project(), tmp_path / "api.db", Clock())
        runtime = ApiRuntime(engine)
        await engine.open(runtime)
        try:
            await created_task(engine)
            await engine.dispatch("budget.pause", {})
            await engine.step()
            assert not runtime.turns
            await engine.dispatch("budget.resume", {})
            await engine.step()
            assert runtime.turns[-1][0] == "formatter"
            assert engine.budget()["reason"] == "pacing disabled"
            await engine.dispatch("budget.dial", {"target": 52})
            assert not engine.budget()["admission_stopped"]
        finally:
            await engine.close()

    asyncio.run(verify())


def test_inbox_budget_dials_stop_new_turns_and_preserve_reset_target(tmp_path):
    async def verify():
        pilot = replace(project(), budget=BudgetPolicy(remaining_at_reset=30))
        engine = Engine(pilot, tmp_path / "dial.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            reading = await runtime.limits()
            window = reading["rateLimits"]["primary"]
            window["usedPercent"] = 60
            engine.emit("account/rateLimits/updated", reading)
            await created_task(engine)
            question = await engine.dispatch("inbox.send", {"body": "Are you running?"})
            stopped = await engine.dispatch("budget.dial", {"speed": 0})
            assert stopped["admission_stopped"] and stopped["reason"] == "stopped by operator"
            await engine.step()
            assert not runtime.turns and engine.store.message(question["id"])["state"] == "queued"

            with pytest.raises(ValueError, match="reset target"):
                await engine.dispatch("budget.dial", {"speed": 100, "target": -1})
            assert engine.budget()["speed_position"] == 0
            full = await engine.dispatch("budget.dial", {"speed": 100, "target": 30})
            assert full["discretionary"] and full["available_now_percent"] == 10
            await engine.step()
            assert {turn[0] for turn in runtime.turns} == {"strategist", "formatter"}

            window["usedPercent"] = 70
            engine.emit("account/rateLimits/updated", reading)
            for _, thread, turn, *_ in runtime.turns:
                await runtime.complete(thread, turn)
            second = await engine.dispatch("inbox.send", {"body": "Another question"})
            await engine.step()
            assert engine.budget()["reason"] == "reset target reached"
            assert engine.store.message(second["id"])["state"] == "queued"
            assert len(runtime.turns) == 2

            window["usedPercent"] = 80
            engine.emit("account/rateLimits/updated", reading)
            await engine.dispatch("budget.dial", {"target": 6})
            await engine.step()
            assert engine.budget()["reason"] == "full speed"
            assert engine.budget()["available_now_percent"] == 14
            assert engine.store.message(second["id"])["state"] == "delivered"
        finally:
            await engine.close()

    asyncio.run(verify())

def test_package_restart_waits_for_active_work_and_holds_queued_turns(tmp_path):
    async def verify():
        clock = Clock()
        factory = project()
        engine = Engine(factory, tmp_path / "workspace.db", clock, extensions=Deployment(factory, tmp_path))
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await created_task(engine)
            await engine.step()
            _, formatter, turn, _, _ = runtime.turns[-1]
            assert await engine.dispatch("container.packages.drain", {}) == {"ready": False}
            await engine.dispatch("message.send", {"recipient": "project_manager", "body": "Queued work"})
            await runtime.complete(formatter, turn)
            await engine.step()
            assert len(runtime.turns) == 1
            assert await engine.dispatch("container.packages.drain", {}) == {"ready": True}
            await engine.dispatch("container.packages.finish", {})
            await engine.step()
            assert runtime.turns[-1][0] == "project_manager"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_ordinary_pm_turn_failure_leaves_other_work_eligible(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "pm.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        manager = project().manager_seat
        try:
            first = await engine.dispatch("message.send", {"recipient": manager, "body": "Review changes."})
            await engine.step()
            _, thread, turn, _, _ = runtime.turns[-1]
            next_message = await engine.dispatch("message.send", {"recipient": manager, "body": "Check the roadmap."})
            engine.emit("turn/completed", {"threadId": thread, "turn": {
                "id": turn, "status": "failed", "error": {"message": "A temporary provider error"},
            }})
            await engine.step()
            assert engine.store.message(first["id"])["state"] == "failed"
            assert engine.store.message(next_message["id"])["state"] == "delivered"
            assert runtime.turns[-1][1] == thread
        finally:
            await engine.close()

    asyncio.run(verify())


@pytest.mark.parametrize("restart", [False, True])
def test_pm_delivers_notes_and_independent_results_after_block_without_watchdog(tmp_path, restart):
    async def verify():
        clock = Clock()
        database = tmp_path / "pm.db"
        engine = Engine(project(), database, clock)
        runtime = Runtime(engine)
        await engine.open(runtime)
        manager = engine.project.manager_seat
        try:
            task = await created_task(engine)
            await engine.dispatch("task.update", {"id": task, "status": "submitted", "evidence": "Review evidence."})
            await engine.dispatch("message.send", {"recipient": manager, "task_id": task, "body": "Review evidence."})
            await engine.step()
            _, thread, turn, _, _ = next(entry for entry in runtime.turns if entry[0] == manager)
            failed = engine.db.execute("SELECT id FROM messages WHERE thread=? AND turn=?", (thread, turn)).fetchone()["id"]
            await engine.dispatch("task.update", {"id": task, "pause_reason": "Wait for a decision."})
            related = await engine.dispatch("message.send", {
                "recipient": manager, "body": "Who should I tell about the pause?", "task_id": task,
            })
            scope = (await engine.dispatch("task.show", {"id": task}))["objective"]
            notes = await engine.dispatch("task.create", {
                "objective": scope, "title": "Explain the example", "description": "Review the quick start.",
                "criteria": "List the missing steps.",
            })
            await engine.dispatch("task.update", {
                "id": notes["id"], "owner": "normalizer", "status": "submitted", "evidence": "Checked offline.",
            })
            with engine.db:
                independent = engine.store.enqueue(
                    "normalizer", manager, "Checked the quick start offline.", task_id=notes["id"], kind="result",
                )["id"]
            flag = "This content was flagged for possible cybersecurity risk."
            if restart:
                with engine.db:
                    engine.db.execute("UPDATE messages SET state='failed', error=? WHERE id=?", (flag, failed))
                    engine.db.execute("UPDATE seats SET state='error', active_turn=NULL, error=? WHERE name=?", (flag, manager))
                    engine.db.execute("UPDATE messages SET state='held', error=? WHERE id=?",
                                      ("Held after a blocked Project Manager turn", independent))
                await engine.close()
                engine = Engine(project(), database, clock)
                runtime = Runtime(engine)
                await engine.open(runtime)
            else:
                engine.emit("turn/completed", {"threadId": thread, "turn": {
                    "id": turn, "status": "failed", "error": {"message": flag},
                }})
            await engine.step()
            assert engine.store.message(failed)["state"] == "blocked"
            assert engine.store.message(related["id"])["state"] == "delivered"
            assert thread not in runtime.resumes and thread in runtime.archives
            fresh = engine.seat_status(manager)
            assert fresh["thread"] != thread and fresh["generation"] == 2
            [question] = [entry for entry in runtime.turns if entry[1] == fresh["thread"]]
            assert "Who should I tell about the pause?" in question[3] and "Review evidence." not in question[3]
            assert "Checked the quick start offline." in question[3]
            assert engine.store.message(independent)["turn"] == fresh["active_turn"]
            await runtime.complete(fresh["thread"], fresh["active_turn"])
            await engine.step()
            assert engine.store.message(independent)["state"] == "processed"
            assert (await engine.dispatch("task.show", {"id": task}))["pause_reason"] == "Wait for a decision."
            assert engine.db.execute("SELECT COUNT(*) FROM messages WHERE kind='watchdog'").fetchone()[0] == 0
            with pytest.raises(ValueError, match="blocked"):
                await engine.dispatch("message.retry", {"id": failed})
        finally:
            await engine.close()

    asyncio.run(verify())


def test_legacy_peer_delivery_restores_original_ids_and_leaves_stale_snapshots_in_history(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "legacy.db", Clock())
        manager = engine.project.manager_seat
        task = await created_task(engine)
        with engine.db:
            row = engine.tasks.get_task(task)
            engine.tasks.change(row, "human", "complete", status="completed")
            note = engine.store.enqueue("formatter", manager, "A reference for future work.", task_id=task)
            snapshot = engine.store.enqueue("tinyrig", manager, "An old snapshot.", kind="watchdog")
            engine.db.execute(
                "UPDATE messages SET state='held', error=? WHERE id IN (?, ?)",
                ("Held after a blocked Codex turn", note["id"], snapshot["id"]),
            )
        await engine.open(Runtime(engine))
        try:
            restored = engine.store.message(note["id"])
            assert restored["state"] == "queued" and restored["timestamp"] == note["timestamp"]
            assert restored["body"] == note["body"]
            assert engine.store.message(snapshot["id"])["state"] == "obsolete"
            await engine.step()
            assert engine.store.message(note["id"])["state"] == "delivered"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_inbox_distinguishes_paused_work_from_active_turns_and_seat_errors(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "visibility.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            task = await created_task(engine)
            await engine.step()
            _, formatter, turn, _, _ = runtime.turns[-1]
            await engine.tool(formatter, "tinyrig_task_update", {"id": task, "status": "started"}, turn)
            running, = (await engine.dispatch("inbox.task_summary", {}))["tasks"]
            assert running["activity"] == "running"
            await runtime.complete(formatter, turn)
            await engine.step()
            waiting, = (await engine.dispatch("inbox.task_summary", {}))["tasks"]
            assert waiting["activity"] == "waiting"
            engine.set_state("formatter", "error", "Codex turn failed")
            blocked, = (await engine.dispatch("inbox.task_summary", {}))["tasks"]
            assert blocked["activity"] == "blocked"
            await engine.dispatch("task.update", {"id": task, "pause_reason": "Wait for a checkpoint."})
            queued = await engine.dispatch("message.send", {
                "recipient": "formatter", "body": "Evidence is on the share.", "task_id": task,
            })
            engine.sessions.forget(formatter)
            summary = await engine.dispatch("inbox.task_summary", {})
            paused, = summary["tasks"]
            assert paused["activity"] == "paused" and paused["owner_state"] == "error"
            assert summary["queues"] == [
                {"seat": "formatter", "reason": "Codex turn failed", "count": 1, "task_ids": [task]},
            ]
            messages = await engine.dispatch("message.list", {"seat": "formatter"})
            assert next(row for row in messages if row["id"] == queued["id"])["delivery_wait"] == "Codex turn failed"
        finally:
            await engine.close()

    asyncio.run(verify())


@pytest.mark.parametrize("combined", [False, True])
def test_mandatory_watchdog_queues_one_plain_coordinator_reminder_even_when_paused(tmp_path, combined):
    async def verify():
        clock = Clock()
        example = ROOT / "examples/architecture-planning"
        factory = load(example / "factory.toml", example / "project.toml") if combined else project()
        coordinator = factory.manager_seat
        engine = Engine(factory, tmp_path / "watchdog.db", clock)
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            with engine.db:
                engine.store.save_setting("watchdog_enabled", False)
            assert engine.watchdog()["enabled"]
            await engine.dispatch("budget.pause", {})
            clock.now += engine.watchdog()["interval_minutes"] * 60
            await engine.step()
            reminder, = engine.store.queued(coordinator)
            assert reminder["kind"] == "watchdog" and "standing authorizations" in reminder["body"]
            assert not runtime.turns
            assert engine.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
            clock.now += engine.watchdog()["interval_minutes"] * 60
            await engine.step()
            assert [row["id"] for row in engine.store.queued(coordinator)] == [reminder["id"]]
            await engine.dispatch("budget.resume", {})
            await engine.step()
            assert runtime.turns[-1][0] == coordinator
            assert "Current standing authorizations" in runtime.turns[-1][3]
            clock.now += engine.watchdog()["interval_minutes"] * 60
            await engine.step()
            assert len(runtime.turns) == 1
            assert engine.store.message(reminder["id"])["state"] == "delivered"
            assert engine.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
        finally:
            await engine.close()

    asyncio.run(verify())


def test_watchdog_keeps_one_reminder_for_stopped_manager(tmp_path):
    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "watchdog-stopped.db", clock)
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await engine.dispatch("seat.stop", {"seat": "project_manager"})
            await engine.dispatch("watchdog.interval", {"minutes": 1})
            clock.now += 60
            await engine.step()
            assert not runtime.turns
            assert len(engine.store.queued("project_manager")) == 1
            await engine.dispatch("seat.start", {"seat": "project_manager"})
            await engine.step()
            assert runtime.turns[-1][0] == "project_manager"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_rotation_preserves_queued_messages_and_switches_only_on_success(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "rotation.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            task = await created_task(engine)
            await engine.step()
            _, thread, turn, _, _ = runtime.turns[-1]
            await engine.tool(thread, "tinyrig_task_update", {"id": task, "status": "started"}, turn)
            engine.emit("thread/tokenUsage/updated", {
                "threadId": thread,
                "tokenUsage": {"last": {"totalTokens": 95}, "total": {"totalTokens": 5000}, "modelContextWindow": 100},
            })
            await engine.step()
            status = await engine.dispatch("seat.status", {"seat": "formatter"})
            assert status["context_occupancy"] == 0.95 and status["rotation"] is None
            reset = await engine.dispatch("context.rotate", {"seat": "formatter"})
            assert reset["rotation"] == "pending"
            await engine.step()
            assert len(runtime.turns) == 1
            await runtime.complete(thread, turn)
            await engine.step()
            handover = next(entry for entry in reversed(runtime.turns) if entry[0] == "formatter")
            assert handover[1] == thread and handover[4] is False and "structured handover" in handover[3]

            message = await engine.dispatch("message.send", {"recipient": "formatter", "body": "Keep this queued"})
            assert message["state"] == "queued"
            data = dict.fromkeys(HANDOVER_FIELDS, "")
            data["knowledge"] = "Formatter owns display wrappers."
            data["references"] = task
            await engine.tool(thread, "tinyrig_context_handover", data, handover[2])
            await runtime.complete(thread, handover[2])
            await engine.step()
            successor = next(entry for entry in reversed(runtime.turns) if entry[0] == "formatter")
            assert successor[1] != thread and data["knowledge"] in successor[3]
            assert (await engine.dispatch("seat.status", {"seat": "formatter"}))["thread"] == thread
            await runtime.complete(successor[1], successor[2])
            await engine.step()
            message_turn = next(entry for entry in reversed(runtime.turns) if entry[0] == "formatter")
            assert message_turn[1] == successor[1] and "Keep this queued" in message_turn[3]
            history = await engine.dispatch("context.history", {"seat": "formatter"})
            assert history[0]["handover"]["references"] == task and history[0]["archived_at"]
            assert runtime.archives == [thread]
            assert (await engine.dispatch("task.show", {"id": task}))["status"] == "started"
            with pytest.raises(ValueError, match="unavailable"):
                await engine.tool(thread, "tinyrig_message_send", {"recipient": "strategist", "body": "old"}, handover[2])
        finally:
            await engine.close()

    asyncio.run(verify())


def test_model_provider_changes_use_a_handoff_and_the_correct_slots(tmp_path):
    class MixedRuntime(Runtime):
        async def models(self):
            return {"cloud-model": {"label": "Cloud model", "efforts": ["low"], "default": True}}

        async def turn(self, seat, thread, text, *, writable=True):
            self.selection = (seat.local, seat.model, seat.effort)
            return await super().turn(seat, thread, text, writable=writable)

    async def verify():
        base = project()
        local_seat = replace(base.seats["integrator"], local=True, model="qwen4-local", effort="low")
        spec = replace(base, seats=base.seats | {"integrator": local_seat}, local_inference=LocalInference(
            "http://127.0.0.1:39188/v1", 4, 131072, models=(("qwen4-local", ("low", "high")),),
        ))
        engine = Engine(spec, tmp_path / "providers.db", Clock())
        with engine.db:
            engine.store.save_setting("seat.model:integrator", {"model": "old-cloud-model", "effort": "high"})
        assert engine.effective_seat("integrator").model == "qwen4-local"
        runtime = MixedRuntime(engine)
        await engine.open(runtime)
        name = {"seat": "formatter"}
        local = name | {"provider": "local", "model": "qwen4-local", "effort": "high"}
        cloud = name | {"provider": "cloud", "model": "cloud-model", "effort": "low"}
        try:
            _, old, active, *_ = await wake(engine, runtime, "formatter")
            await engine.dispatch("seat.models.set", local)
            status = await engine.dispatch("seat.status", name)
            assert status["provider"] == "cloud" and status["pending_model"]["model"] == "qwen4-local"
            await engine.step()
            assert len(runtime.turns) == 1
            await runtime.complete(old, active)
            await engine.step()
            handover = runtime.turns[-1]
            assert handover[1] == old and runtime.selection[0] is False
            await engine.tool(old, "tinyrig_context_handover", dict.fromkeys(HANDOVER_FIELDS, "Saved"), handover[2])
            await engine.dispatch("budget.pause", {})
            await runtime.complete(old, handover[2])
            await engine.step()
            new = runtime.turns[-1]
            assert new[1] != old and runtime.selection == (True, "qwen4-local", "high")
            assert engine.occupied_turn_slots(True) == 1 and engine.occupied_turn_slots(False) == 0
            await runtime.complete(new[1], new[2])
            await engine.step()
            _, thread, turn, *_ = await wake(engine, runtime, "formatter")
            listing = await engine.tool(thread, "tinyrig_seat_list", {}, turn)
            seat = next(row for row in listing if row["name"] == "formatter")
            assert (seat["provider"], seat["model"], seat["effort"]) == ("local", "qwen4-local", "high")
            assert old in runtime.archives
            await engine.dispatch("seat.models.set", cloud)
            queued = await engine.dispatch("message.send", {"recipient": "formatter", "body": "After handoff."})
            await runtime.complete(thread, turn)
            await engine.step()
            handover = runtime.turns[-1]
            assert runtime.selection[0] is True and handover[1] == thread
            await engine.tool(thread, "tinyrig_context_handover", dict.fromkeys(HANDOVER_FIELDS, "Saved"), handover[2])
            await runtime.complete(thread, handover[2])
            await engine.step()
            assert (await engine.dispatch("seat.status", name))["rotation"] == "starting-successor"
            assert engine.store.message(queued["id"])["state"] == "queued"
            await engine.dispatch("budget.resume", {})
            await engine.step()
            successor = runtime.turns[-1]
            assert runtime.selection == (False, "cloud-model", "low")
            assert engine.occupied_turn_slots(False) == 1 and engine.occupied_turn_slots(True) == 0
            await runtime.complete(successor[1], successor[2])
            await engine.step()
            assert engine.store.message(queued["id"])["thread"] == successor[1]
            status = await engine.dispatch("seat.status", name)
            assert status["provider"] == "cloud" and status["rotation"] is None
        finally:
            await engine.close()

    asyncio.run(verify())


def test_upgrade_requires_confirmation_for_legacy_pending_rotation(tmp_path):
    async def verify():
        database = tmp_path / "upgrade.db"
        engine = Engine(project(), database, Clock())
        with engine.db:
            engine.db.execute("UPDATE seats SET thread='old-thread', generation=1 WHERE name='formatter'")
            engine.db.execute("INSERT INTO rotations (seat,phase) VALUES ('formatter','pending')")
        await engine.close()

        upgraded = Engine(project(), database, Clock())
        runtime = Runtime(upgraded)
        await upgraded.open(runtime)
        try:
            await upgraded.step()
            assert not runtime.turns
            status = await upgraded.dispatch("seat.status", {"seat": "formatter"})
            assert status["thread"] == "old-thread" and status["rotation"] == "failed"
            await upgraded.dispatch("context.rotate", {"seat": "formatter"})
        finally:
            await upgraded.close()

        restarted = Engine(project(), database, Clock())
        try:
            await restarted.open(Runtime(restarted))
            status = await restarted.dispatch("seat.status", {"seat": "formatter"})
            assert status["rotation"] == "pending"
        finally:
            await restarted.close()

    asyncio.run(verify())


async def wake(engine, runtime, seat):
    await engine.dispatch("message.send", {"recipient": seat, "body": "Finish the approved assignment."})
    await engine.step()
    return runtime.turns[-1]


def test_successor_failure_keeps_old_thread_handover_and_messages(tmp_path):
    from tinyrig.codex import CodexError

    async def verify():
        engine = Engine(project(), tmp_path / "failure.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await engine.dispatch("seat.start", {"seat": "formatter"})
            await engine.dispatch("context.rotate", {"seat": "formatter"})
            await engine.step()
            _, old, turn, _, _ = runtime.turns[-1]
            await engine.tool(old, "tinyrig_context_handover", dict.fromkeys(HANDOVER_FIELDS, "Saved"), turn)
            message = await engine.dispatch("message.send", {"recipient": "formatter", "body": "For the logical seat."})
            await runtime.complete(old, turn)
            runtime.failure = CodexError("Start was rejected", -32600)
            await engine.step()
            seat = await engine.dispatch("seat.status", {"seat": "formatter"})
            assert seat["thread"] == old and seat["rotation"] == "failed"
            assert (await engine.dispatch("context.history", {"seat": "formatter"}))[0]["handover"]["knowledge"] == "Saved"
            assert not runtime.archives
            assert engine.store.message(message["id"])["state"] == "queued"
            await engine.step()
            assert runtime.turns[-1][1] == old
        finally:
            await engine.close()

    asyncio.run(verify())


def test_curve_resumes_all_queued_turns_without_watchdog_tick(tmp_path):
    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "paced.db", clock)
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await engine.dispatch("budget.dial", {"speed": 50})
            start = clock.now - WEEK / 4
            allowance = {
                "observed_at": clock.now,
                "windows": [{"duration_minutes": 10080, "used_percent": 32, "resets_at": start + WEEK}],
            }
            with engine.db:
                engine.store.save_setting("allowance", allowance)
            engine.next_limits = clock.now + WEEK
            engine.wdog_due = clock.now + WEEK
            await created_task(engine)
            await engine.dispatch("inbox.send", {"body": "Human note"})
            with engine.db:
                peer = engine.store.enqueue("formatter", "project_manager", "Peer note")
            await engine.step()
            summary = await engine.dispatch("inbox.task_summary", {})
            assert len(summary["queues"]) == 3 and not runtime.turns
            assert {item["reason"] for item in summary["queues"]} == {"Budget · ahead of pacing or at reserve"}
            clock.now = engine.budget()["ready_at"] + 1
            with engine.db:
                engine.store.save_setting("allowance", allowance | {"observed_at": clock.now})
            await engine.step()
            assert [entry[0] for entry in runtime.turns] == ["strategist"]

            clock.now += WEEK * .05
            with engine.db:
                engine.store.save_setting("allowance", allowance | {"observed_at": clock.now})
            await engine.step()
            assert [entry[0] for entry in runtime.turns] == ["strategist", "project_manager", "formatter"]
            assert engine.store.message(peer["id"])["state"] == "delivered"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_note_status_and_ownership_do_not_gate_native_editing(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "note.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            task = await created_task(engine)
            await engine.dispatch("task.update", {"id": task, "status": "obsolete", "pause_reason": "Old note."})
            await engine.step()
            seat, _, _, prompt, writable = runtime.turns[-1]
            assert seat == "formatter" and writable and "Recorded pause: Old note." in prompt
        finally:
            await engine.close()

    asyncio.run(verify())


def test_restart_continues_rotation_when_handover_is_already_saved(tmp_path):
    async def verify():
        database = tmp_path / "handover.db"
        engine = Engine(project(), database, Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await engine.dispatch("seat.start", {"seat": "formatter"})
            await engine.dispatch("context.rotate", {"seat": "formatter"})
            await engine.step()
            _, old, turn, _, _ = runtime.turns[-1]
            await engine.tool(old, "tinyrig_context_handover", dict.fromkeys(HANDOVER_FIELDS, "Saved"), turn)
            # Pause delivery at a hard limit so the outgoing turn can finalize without starting a successor.
            with engine.db:
                engine.store.save_setting("allowance", {
                    "observed_at": engine.now(), "ordinary_usage_allowed": False,
                })
            await runtime.complete(old, turn)
            await engine.step()
            assert (await engine.dispatch("seat.status", {"seat": "formatter"}))["rotation"] == "starting-successor"
        finally:
            await engine.close()
        resumed = Engine(project(), database, Clock())
        new_runtime = Runtime(resumed)
        await resumed.open(new_runtime)
        try:
            await resumed.step()
            _, new, turn, text, _ = new_runtime.turns[-1]
            assert new != old and "Saved" in text
            await new_runtime.complete(new, turn)
            await resumed.step()
            assert (await resumed.dispatch("seat.status", {"seat": "formatter"}))["thread"] == new
        finally:
            await resumed.close()

    asyncio.run(verify())


def test_allowance_history_records_turn_rates_and_breaks_at_reset(tmp_path):
    clock = Clock()
    interval = BUDGET_BUCKET_SECONDS
    start = int(clock.now) // interval * interval
    reset = start + 3 * interval
    clock.now = start + 60
    database = tmp_path / "budget.db"
    store = Store(database, [], clock, "demo")

    def observe(used, next_reset):
        store.record_allowance({"observed_at": clock.now, "windows": [
            {"resets_at": next_reset, "used_percent": used, "duration_minutes": 10080},
        ]})

    with store.db:
        store.record_turn_started()
        store.record_turn_started()
        observe(20, reset)
        observe(15, reset)
        clock.now = start + interval + 10
        observe(10, reset)
        clock.now = reset + 120
        observe(1, reset + WEEK)
        store.record_turn_started()
    store.db.close()

    store = Store(database, [], clock, "demo")
    try:
        points = store.budget_history()
        assert [point["time"] for point in points] == [start + n * interval for n in range(4)]
        assert [point["turns_per_minute"] for point in points] == [.133, 0, 0, .5]
        assert [point["remaining_percent"] for point in points] == [80, 80, None, 99]
        assert [point["resets_at"] for point in points] == [reset, reset, None, reset + WEEK]
        assert [point["duration_minutes"] for point in points] == [10080, 10080, None, 10080]
    finally:
        store.db.close()
