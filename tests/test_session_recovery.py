import asyncio
import os
import shutil
from dataclasses import replace

import pytest

from test_engine_resources import Clock, Runtime, project
from tinyrig import sessions
from tinyrig.codex import CodexError, CodexRuntime
from tinyrig.engine import Engine


class ObservableRuntime(Runtime):
    def __init__(self, engine):
        super().__init__(engine)
        self.statuses = {}
        self.receipts = {}
        self.checked = []
        self.alive = True

    async def thread_status(self, thread):
        self.checked.append(thread)
        result = self.statuses.get(thread, "idle")
        if isinstance(result, CodexError):
            raise result
        if isinstance(result, asyncio.Event):
            await result.wait()
            return "idle"
        return result

    async def turn_receipt(self, thread, turn):
        return self.receipts.get((thread, turn))

    async def connection_alive(self):
        return self.alive


async def poll_checks(engine, cycles=2):
    for _ in range(cycles):
        await asyncio.sleep(0)
        await engine.step()


def test_unloaded_session_is_probed_only_on_demand_and_other_seats_can_run(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "seat.db", Clock())
        runtime = ObservableRuntime(engine)
        await engine.open(runtime)
        try:
            strategist = await engine.dispatch("seat.start", {"seat": "strategist"})
            thread = strategist["thread"]
            engine.emit("thread/status/changed", {"threadId": thread, "status": {"type": "notLoaded"}})
            await engine.step()
            assert not runtime.checked
            pending = asyncio.Event()
            runtime.statuses[thread] = pending
            requested = await engine.dispatch("inbox.send", {"body": "Check the plan."})
            await engine.dispatch("message.send", {"recipient": "project_manager", "body": "Check availability."})
            await engine.step()
            assert [entry[0] for entry in runtime.turns] == ["project_manager"]
            await poll_checks(engine)
            assert runtime.checked == [thread]
            assert engine.store.message(requested["id"])["state"] == "queued"
            pending.set()
            await poll_checks(engine)
            assert runtime.resumes == [thread]
            assert runtime.turns[-1][1] == thread
            assert engine.store.message(requested["id"])["state"] == "delivered"
        finally:
            await engine.close()

    asyncio.run(verify())


@pytest.mark.parametrize("recoverable", [True, False])
def test_priority_keeps_the_only_slot_until_initial_session_check_answers(tmp_path, recoverable):
    async def verify():
        factory = project()
        factory = replace(factory, budget=replace(factory.budget, max_concurrent=1))
        engine = Engine(factory, tmp_path / "seat.db", Clock())
        runtime = ObservableRuntime(engine)
        await engine.open(runtime)
        try:
            strategist = await engine.dispatch("seat.start", {"seat": "strategist"})
            thread = strategist["thread"]
            engine.emit("thread/status/changed", {"threadId": thread, "status": {"type": "notLoaded"}})
            await engine.step()
            pending = asyncio.Event()

            async def check_thread(checked_thread):
                assert checked_thread == thread
                await pending.wait()
                return "idle" if recoverable else "active"

            runtime.thread_status = check_thread
            await engine.dispatch("message.send", {"recipient": "builder", "body": "Waiting work"})
            requested = await engine.dispatch("inbox.send", {"body": "Time-sensitive question"})
            await poll_checks(engine)
            assert not runtime.turns
            assert engine.store.message(requested["id"])["state"] == "queued"

            pending.set()
            await poll_checks(engine)
            assert [entry[0] for entry in runtime.turns] == ["strategist" if recoverable else "builder"]
        finally:
            await engine.close()

    asyncio.run(verify())


@pytest.mark.parametrize("reject_start", [False, True])
def test_capacity_failure_cools_only_the_seat_and_keeps_delivery_receipts(tmp_path, reject_start):
    class BusyModel(ObservableRuntime):
        async def turn(self, seat, thread, text, *, writable=True):
            if reject_start and "First build" in text:
                raise CodexError("Selected model is at capacity. Please try a different model.", code=-32603)
            return await super().turn(seat, thread, text, writable=writable)

    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "seat.db", clock)
        runtime = BusyModel(engine)
        await engine.open(runtime)
        try:
            original = await engine.dispatch("message.send", {"recipient": "builder", "body": "First build"})
            await engine.step()
            thread = engine.seat_status("builder")["thread"]
            if not reject_start:
                _, _, turn, _, _ = runtime.turns[-1]
                engine.emit("turn/completed", {"threadId": thread, "turn": {
                    "id": turn, "status": "failed", "error": {"message": "Selected model is at capacity."},
                }})
            following = await engine.dispatch("message.send", {"recipient": "builder", "body": "Next build"})
            peer = await engine.dispatch("inbox.send", {"body": "A separate question."})
            await poll_checks(engine)
            assert engine.seat_status("builder")["state"] == "recovering"
            assert engine.store.message(original["id"])["state"] == "failed"
            assert engine.store.message(peer["id"])["state"] == "delivered"
            clock.now += sessions.CAPACITY_RETRY_SECONDS - 1
            await poll_checks(engine)
            assert engine.store.message(following["id"])["state"] == "queued"
            assert thread not in runtime.checked

            clock.now += 1
            await poll_checks(engine, cycles=4)
            assert engine.store.message(following["id"])["state"] == "delivered"
            assert engine.store.message(original["id"])["state"] == "failed"
            assert runtime.turns[-1][1] == thread and runtime.resumes == [thread]
            assert engine.seat_status("builder")["generation"] == 1
        finally:
            await engine.close()

    asyncio.run(verify())


@pytest.mark.parametrize("receipt", [True, False])
def test_missing_completion_is_reconciled_without_replaying_work(tmp_path, receipt):
    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "seat.db", clock)
        runtime = ObservableRuntime(engine)
        await engine.open(runtime)
        try:
            original = await engine.dispatch("inbox.send", {"body": "Original message."})
            await engine.step()
            _, thread, turn, _, _ = runtime.turns[-1]
            waiting = await engine.dispatch("inbox.send", {"body": "Next independent question."})
            runtime.statuses[thread] = "active"
            clock.now += sessions.ACTIVE_CHECK_SECONDS
            await engine.step()
            await poll_checks(engine)
            assert len(runtime.turns) == 1
            assert engine.store.message(waiting["id"])["state"] == "queued"
            runtime.statuses[thread] = "idle"
            if receipt:
                runtime.receipts[thread, turn] = {"id": turn, "status": "completed", "items": [
                    {"type": "agentMessage", "phase": "final_answer", "text": "Stored reply."},
                ]}
            clock.now += sessions.ACTIVE_CHECK_SECONDS
            await engine.step()
            await poll_checks(engine, cycles=4)
            assert engine.store.message(original["id"])["state"] == ("processed" if receipt else "uncertain")
            assert engine.store.message(waiting["id"])["state"] == "delivered"
            assert len(runtime.turns) == 2 and runtime.turns[-1][1] == thread
            assert "Next independent question." in runtime.turns[-1][3]
            inbox = await engine.dispatch("inbox.history", {})
            assert any(row["body"] == "Stored reply." for row in inbox) == receipt
        finally:
            await engine.close()

    asyncio.run(verify())


def test_confirmed_missing_thread_uses_new_generation_for_queued_work(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "seat.db", Clock())
        runtime = ObservableRuntime(engine)
        await engine.open(runtime)
        try:
            original = await engine.dispatch("seat.start", {"seat": "strategist"})
            thread = original["thread"]
            runtime.statuses[thread] = "missing"
            engine.emit("thread/status/changed", {"threadId": thread, "status": {"type": "notLoaded"}})
            await engine.dispatch("inbox.send", {"body": "Open the project."})
            await engine.step()
            await poll_checks(engine)
            current = await engine.dispatch("seat.status", {"seat": "strategist"})
            assert current["generation"] == 2 and current["thread"] != thread
            assert len(runtime.turns) == 1 and runtime.turns[0][1] == current["thread"]
            assert runtime.resumes == []
        finally:
            await engine.close()

    asyncio.run(verify())


def test_session_error_and_connection_liveness_are_checked_separately(tmp_path):
    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "seat.db", clock)
        runtime = ObservableRuntime(engine)
        await engine.open(runtime)
        try:
            original = await engine.dispatch("seat.start", {"seat": "strategist"})
            thread = original["thread"]
            runtime.statuses[thread] = CodexError("Cannot retrieve thread yet")
            engine.emit("thread/status/changed", {"threadId": thread, "status": {"type": "notLoaded"}})
            waiting = await engine.dispatch("inbox.send", {"body": "Check progress."})
            await engine.step()
            await poll_checks(engine, cycles=4)
            assert engine.connected and runtime.checked == [thread]
            assert engine.store.message(waiting["id"])["state"] == "queued"
            runtime.alive = False
            clock.now += sessions.RECHECK_SECONDS
            await engine.step()
            await poll_checks(engine, cycles=4)
            assert not engine.connected
            assert engine.store.message(waiting["id"])["state"] == "queued"
            runtime.alive = True
            runtime.statuses[thread] = "idle"
            clock.now += 6
            await engine.step()
            await poll_checks(engine, cycles=4)
            assert engine.connected and runtime.turns[-1][1] == thread
            assert engine.store.message(waiting["id"])["state"] == "delivered"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_failed_execution_turn_does_not_disable_seat(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "seat.db", Clock())
        runtime = ObservableRuntime(engine)
        await engine.open(runtime)
        try:
            first = await engine.dispatch("message.send", {"recipient": "formatter", "body": "Check the example."})
            await engine.step()
            _, thread, turn, _, _ = runtime.turns[-1]
            waiting = await engine.dispatch("message.send", {"recipient": "formatter", "body": "Check the docs."})
            engine.emit("turn/completed", {"threadId": thread, "turn": {
                "id": turn, "status": "failed", "error": {"message": "Temporary error"},
            }})
            await engine.step()
            assert engine.store.message(first["id"])["state"] == "failed"
            assert engine.store.message(waiting["id"])["state"] == "delivered"
            assert runtime.turns[-1][1] == thread
        finally:
            await engine.close()

    asyncio.run(verify())


def test_blocked_delivery_preserves_assignment_and_passes_peer_notes(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "seat.db", Clock())
        runtime = ObservableRuntime(engine)
        await engine.open(runtime)
        try:
            scope = await engine.dispatch("objective.create", {"body": "Improve the example."})
            task = await engine.dispatch("task.create", {
                "objective": scope["id"], "title": "Update example", "description": "Check the sample.",
                "criteria": "Show its output.",
            })
            await engine.dispatch("message.send", {"recipient": "project_manager", "body": "Assign the example check."})
            await engine.step()
            _, pm_thread, pm_turn, _, _ = runtime.turns[-1]
            await engine.tool(pm_thread, "tinyrig_task_update",
                              {"id": task["id"], "owner": "formatter", "status": "assigned"}, pm_turn)
            await engine.tool(pm_thread, "tinyrig_message_send", {
                "recipient": "formatter", "body": "Check the sample.", "task_id": task["id"],
            }, pm_turn)
            await runtime.complete(pm_thread, pm_turn)
            await engine.step()
            _, thread, turn, _, _ = runtime.turns[-1]
            engine.emit("turn/completed", {"threadId": thread, "turn": {
                "id": turn, "status": "failed", "error": {"message": "This content was flagged for possible cybersecurity risk."},
            }})
            await engine.step()
            retained = await engine.dispatch("task.show", {"id": task["id"]})
            assert not retained["paused"] and retained["owner"] == "formatter" and retained["status"] == "assigned"
            notice = [item for item in runtime.turns if item[0] == "project_manager"][-1]
            assert "Codex blocked delivery" in notice[3] and "Check the sample." not in notice[3]
            await engine.dispatch("message.send", {"recipient": "normalizer", "body": "Ask about the example."})
            await engine.step()
            _, peer_thread, peer_turn, _, _ = runtime.turns[-1]
            peer_note = await engine.tool(peer_thread, "tinyrig_message_send", {
                "recipient": "formatter", "body": "Is the example available for reference?", "task_id": task["id"],
            }, peer_turn)
            await engine.step()
            assert engine.store.message(peer_note["id"])["state"] == "delivered"
            assert runtime.turns[-1][1] != thread and "Is the example available" in runtime.turns[-1][3]
            issue, = (await engine.dispatch("inbox.task_summary", {}))["issues"]
            assert issue["state"] == "blocked" and issue["generation"] == 1
        finally:
            await engine.close()

    asyncio.run(verify())


@pytest.mark.skipif(
    not os.environ.get("TINYRIG_NATIVE_PROBE") or shutil.which("codex") is None,
    reason="set TINYRIG_NATIVE_PROBE=1 to run the installed Codex against a local test provider",
)
def test_native_engine_recovers_a_lost_completion_then_delivers_next_message(tmp_path, native_provider, monkeypatch):
    native_provider.requires_openai_auth = True
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "seat.db", clock)
        completed = asyncio.Queue()

        def event(method, params):
            if method == "turn/completed":
                completed.put_nowait(params)
            else:
                engine.emit(method, params)

        runtime = CodexRuntime(tmp_path / "codex", tmp_path / "seats", engine.project.seats, event, engine.tool)
        runtime.home.mkdir(mode=0o700)
        (runtime.home / "auth.json").write_text(
            '{"auth_mode":"apikey","OPENAI_API_KEY":"tinyrig-local-test-key"}', encoding="utf-8",
        )
        await engine.open(runtime)
        try:
            original = await engine.dispatch("inbox.send", {"body": "Original message."})
            await engine.step()
            first = await asyncio.wait_for(completed.get(), 8)
            assert first["turn"]["status"] == "completed"
            waiting = await engine.dispatch("inbox.send", {"body": "Next question."})
            assert engine.store.message(original["id"])["state"] == "delivered"
            async with asyncio.timeout(8):
                while engine.store.message(waiting["id"])["state"] == "queued":
                    clock.now += sessions.ACTIVE_CHECK_SECONDS
                    await engine.step()
                    await asyncio.sleep(.02)
            second = await asyncio.wait_for(completed.get(), 8)
            assert second["threadId"] == first["threadId"]
            assert engine.store.message(original["id"])["state"] == "processed"
            assert len(native_provider.captures) == 2
            inputs = [part["text"] for item in native_provider.captures[1]["input"] if item.get("role") == "user"
                      for part in item["content"] if part["type"] == "input_text"]
            assert sum("Original message." in content for content in inputs) == 1
        finally:
            await engine.close()

    asyncio.run(verify())
