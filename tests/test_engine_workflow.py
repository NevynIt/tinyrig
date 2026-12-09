import asyncio
import shutil
import subprocess
import sys
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest

from tinyrig.config import load
from tinyrig.engine import Engine


ROOT = Path(__file__).resolve().parents[1]
NORMALIZER = "modules/normalizer/normalizer.py"
FORMATTER = "modules/formatter/formatter.py"


class FakeCodex:
    def __init__(self, engine, persisted=None):
        self.engine = engine
        self.persisted = persisted or SimpleNamespace(threads={}, turn_ids=count(1))
        self.active = {}
        self.started = {}
        self.resumed = {}

    async def open(self):
        pass

    async def close(self):
        self.active.clear()

    async def limits(self):
        return {"ordinaryUsageAllowed": True, "rateLimits": {"primary": {
            "windowDurationMins": 100, "resetsAt": 4000, "usedPercent": 1,
        }}}

    async def start(self, seat, tools, generation):
        thread = f"{seat.name}-{generation}"
        assert thread not in self.persisted.threads
        self.started[seat.name] = {tool["name"] for tool in tools}
        self.persisted.threads[thread] = seat.name
        return thread

    async def connection_alive(self):
        return True

    async def thread_status(self, thread):
        return "active" if any(item.thread == thread for item in self.active.values()) else "notLoaded"

    async def turn_receipt(self, thread, turn):
        return None

    async def resume(self, seat, thread):
        assert self.persisted.threads[thread] == seat.name
        self.resumed[seat.name] = thread
        return "idle"

    async def turn(self, seat, thread, text, *, writable):
        assert self.persisted.threads[thread] == seat.name
        assert seat.name not in self.active
        turn = f"turn-{next(self.persisted.turn_ids)}"
        self.active[seat.name] = SimpleNamespace(thread=thread, turn=turn, text=text, writable=writable)
        return turn

    async def call(self, seat, op, /, **args):
        active = self.active[seat]
        return await self.engine.tool(active.thread, "tinyrig_" + op.replace(".", "_"), args, active.turn)

    async def complete(self, seat, answer=None):
        active = self.active.pop(seat)
        if answer:
            self.engine.emit("item/completed", {
                "threadId": active.thread, "turnId": active.turn,
                "item": {"type": "agentMessage", "phase": "final_answer", "text": answer},
            })
        self.engine.emit("turn/completed", {
            "threadId": active.thread, "turn": {"id": active.turn, "status": "completed"},
        })
        await self.engine.step()


@pytest.fixture
def demo(tmp_path):
    repository = tmp_path / "demo"
    shutil.copytree(ROOT / "examples" / "two-modules", repository)
    return load(ROOT / "factory.toml", repository / "project.toml"), tmp_path / "project.db"


def label(project, text):
    return subprocess.check_output(
        [sys.executable, "-B", "-m", "integration.label", text], cwd=project.repository, text=True,
    ).strip()


def test_inbox_objective_to_verified_results(demo):
    project, database = demo

    async def run():
        engine = Engine(project, database, now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            assert not native.started
            conversation = await engine.dispatch("inbox.send", {"body": "Can we change the label style?"})
            assert conversation["state"] == "queued"
            assert (await engine.dispatch("inbox.activity", {}))["queued"] == 1
            assert await engine.dispatch("inbox.task_summary", {}) == {
                "tasks": [],
                "queues": [{"seat": "strategist", "count": 1, "reason": "Ready for delivery", "task_ids": []}],
            }
            await engine.step()
            assert list(native.active) == ["strategist"]
            snapshot = native.active["strategist"].text.split("Current TinyRig budget (read-only): ")[1].splitlines()[0]
            assert '"remaining_percent": 99' in snapshot and "reset_credits" not in snapshot
            assert "Inbox creates the objective ID." in project.seats["strategist"].prompt
            assert "Inbox creates the objective ID." not in project.seats["normalizer"].prompt
            guide = await native.call("strategist", "skill.read", name="tinyrig_operator_guide")
            assert "tinyrig budget status" in guide["instructions"] and "approval checkbox" in guide["instructions"]
            assert (await engine.dispatch("inbox.activity", {}))["working"] == ["strategist"]
            assert await native.call("strategist", "objective.list") == []
            roster = {seat["name"]: seat for seat in await native.call("strategist", "seat.list")}
            assert roster["integrator"]["template"] == "integrator"
            assert "git_commit" in roster["integrator"]["capabilities"]
            assert "tinyrig_file_write" not in native.started["strategist"]
            await native.complete("strategist", "Please explicitly approve the desired output.")
            assert not native.active

            approval = await engine.dispatch("inbox.send", {
                "body": "Casefold the label text and render it in parentheses.", "authorize": True,
            })
            objective = approval["objective"]
            progress, = await engine.dispatch("inbox.objectives", {})
            assert progress["id"] == objective and progress["created_at"] == 1000
            assert not any(progress["counts"].values())
            await engine.step()
            assert f"Approved work {objective}" in native.active["strategist"].text
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("strategist", "task.create", objective=objective)
            with pytest.raises(ValueError, match="unexpected or missing arguments"):
                await native.call("strategist", "message.send", recipient="project_manager", body="Scope",
                                  sender="human")
            await native.call("strategist", "message.send", recipient="project_manager",
                              body=f"Approved objective {objective}. Coordinate both modules.")
            await native.complete("strategist", "Work is approved and has been relayed.")

            normalizing = await native.call("project_manager", "task.create", objective=objective,
                                           title="Casefold label text", description="Casefold normalized text",
                                           criteria="Mixed case becomes lowercase", write_scope=[NORMALIZER])
            normalizer_id = normalizing["id"]
            formatting = await native.call("project_manager", "task.create", objective=objective,
                                           title="Change label delimiters", description="Use parentheses",
                                           criteria="Output is wrapped in parentheses", dependencies=[normalizer_id],
                                           write_scope=[FORMATTER])
            formatter_id = formatting["id"]
            with pytest.raises(ValueError, match="dependencies"):
                await native.call("project_manager", "task.assign", id=formatter_id, seat="formatter")
            await native.call("project_manager", "task.assign", id=normalizer_id, seat="normalizer")
            summary = await engine.dispatch("inbox.task_summary", {})
            assert {task["id"] for task in summary["tasks"]} == {normalizer_id, formatter_id}
            assert summary["queues"] == [
                {"seat": "normalizer", "count": 1, "reason": "Ready for delivery", "task_ids": [normalizer_id]}
            ]
            progress, = await engine.dispatch("inbox.objectives", {})
            assert progress["counts"]["queued"] == 2
            await native.complete("project_manager")
            assert f"Related task: {normalizer_id}" in native.active["normalizer"].text
            assert "Current TinyRig budget" not in native.active["normalizer"].text
            assert (await engine.dispatch("seat.status", {"seat": "normalizer"}))["active_task"] == normalizer_id
            with pytest.raises(ValueError, match="Skill is not selected"):
                await native.call("normalizer", "skill.read", name="tinyrig_operator_guide")

            normalized = "def normalize(text: str) -> str:\n    return text.strip().casefold()\n"
            with pytest.raises(ValueError, match="started task"):
                await native.call("normalizer", "file.write", path=NORMALIZER, content=normalized)
            with pytest.raises(ValueError, match="outside this seat"):
                await native.call("normalizer", "file.read", path=FORMATTER)
            turn = native.active["normalizer"]
            with pytest.raises(ValueError, match="calling seat and turn"):
                await engine.tool(turn.thread, "tinyrig_task_start", {"id": normalizer_id}, "other-turn")
            await native.call("normalizer", "task.start", id=normalizer_id)
            with pytest.raises(ValueError, match="outside this seat"):
                await native.call("normalizer", "file.write", path=FORMATTER, content=normalized)
            await native.call("normalizer", "task.stall", id=normalizer_id, reason="Need blank-input decision")
            activity = await engine.dispatch("inbox.activity", {})
            assert activity["open_tasks"] == 2 and activity["stalled_tasks"] == 1
            with pytest.raises(ValueError, match="started task"):
                await native.call("normalizer", "file.write", path=NORMALIZER, content=normalized)
            await native.complete("normalizer")

            stalled = await native.call("project_manager", "task.show", id=normalizer_id)
            assert stalled["status"] == "stalled"
            await native.call("project_manager", "message.send", recipient="normalizer",
                              task_id=normalizer_id, body="Keep empty normalized text empty.")
            await native.complete("project_manager")
            assert not native.active["normalizer"].writable
            await native.call("normalizer", "task.resume", id=normalizer_id)
            await native.call("normalizer", "file.write", path=NORMALIZER, content=normalized)
            assert label(project, "  MiXeD  ") == "[mixed]"
            await native.call("normalizer", "task.submit", id=normalizer_id,
                              evidence="The label command returned [mixed] for mixed case input.")
            await native.complete("normalizer")

            submission = await native.call("project_manager", "task.show", id=normalizer_id)
            assert submission["status"] == "submitted"
            assert "[mixed]" in submission["evidence"]
            await native.call("project_manager", "task.accept", id=normalizer_id)
            await native.call("project_manager", "task.assign", id=formatter_id, seat="formatter")
            await native.complete("project_manager")

            await native.call("formatter", "task.start", id=formatter_id)
            await native.call("formatter", "file.write", path=FORMATTER,
                              content='def format_label(text: str) -> str:\n    return f"({text})"\n')
            assert label(project, "  MiXeD  ") == "(mixed)"
            assert label(project, "  ") == "()"
            await native.call("formatter", "task.submit", id=formatter_id,
                              evidence="The command produced (mixed) and () for mixed case and blank input.")
            await native.complete("formatter")
            accepted = await native.call("project_manager", "task.accept", id=formatter_id)
            assert accepted["status"] == "completed"
            progress, = await engine.dispatch("inbox.objectives", {})
            assert progress["counts"] == {"queued": 0, "started": 0, "stalled": 0, "submitted": 0, "completed": 2}
            await native.call("project_manager", "message.send", recipient="strategist",
                              body="Both tasks accepted. Outputs (mixed) and () were verified.")
            await native.complete("project_manager")

            report = "Both label changes passed verification. The command renders `(mixed)` for mixed case input."
            await native.call("strategist", "message.send", recipient="human", body=report)
            await native.complete("strategist")
            history = await engine.dispatch("inbox.history", {})
            assert [(msg["sender"], msg["state"]) for msg in history] == [
                ("human", "processed"), ("strategist", "processed"),
                ("human", "processed"), ("strategist", "processed"), ("strategist", "processed"),
            ]
            assert history[-1]["body"] == report
            assert await engine.dispatch("inbox.history", {"after": history[-3]["id"]}) == history[-2:]
            activity = await engine.dispatch("inbox.activity", {})
            assert not activity["working"] and not activity["open_tasks"]
            assert not native.active
            assert set(native.started) == {"strategist", "project_manager", "normalizer", "formatter"}
        finally:
            await engine.close()

    asyncio.run(run())


def test_restart_resumes_exact_thread_and_delivers_waiting_message(demo):
    project, database = demo

    async def run():
        engine = Engine(project, database, now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            prior = await engine.dispatch("inbox.send", {"body": "An in-flight question", "authorize": True})
            await engine.step()
            thread = native.active["strategist"].thread
            waiting = await engine.dispatch("inbox.send", {"body": "A waiting question"})
            await engine.step()
            assert engine.store.message(prior["id"])["state"] == "delivered"
            assert engine.store.message(waiting["id"])["state"] == "queued"
        finally:
            await engine.close()

        restarted = Engine(project, database, now=lambda: 1001)
        resumed = FakeCodex(restarted, native.persisted)
        await restarted.open(resumed)
        try:
            assert not resumed.resumed and not resumed.started
            assert (await restarted.dispatch("objective.list", {}))[0]["id"] == prior["objective"]
            assert restarted.store.message(prior["id"])["state"] == "uncertain"
            await restarted.step()
            await asyncio.sleep(0)
            await restarted.step()
            await asyncio.sleep(0)
            await restarted.step()
            assert resumed.resumed == {"strategist": thread}
            assert resumed.active["strategist"].thread == thread
            assert "A waiting question" in resumed.active["strategist"].text
            await resumed.complete("strategist", "A saved answer")
            history = await restarted.dispatch("inbox.history", {})
            assert [message["state"] for message in history] == ["uncertain", "processed", "processed"]
            assert history[-1]["body"] == "A saved answer"
        finally:
            await restarted.close()

    asyncio.run(run())


def test_reassign_preserves_task_and_replaces_outstanding_delivery(demo, monkeypatch):
    project, database = demo

    async def verify():
        engine = Engine(project, database, now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            objective = await engine.dispatch("objective.create", {"body": "Check the output."})
            task = await engine.dispatch("task.create", {
                "objective": objective["id"], "title": "Check formatting",
                "description": "Check the display", "criteria": "Output matches the contract",
            })
            task_id = task["id"]
            original = {"id": task_id, "seat": "formatter"}
            moved = {"id": task_id, "seat": "normalizer"}
            await engine.dispatch("task.assign", original)
            first = engine.store.queued("formatter")[0]["id"]

            withdraw = engine.store.supersede_assignment

            def fail_after_withdrawal(*args):
                withdraw(*args)
                raise RuntimeError("interrupted transfer")

            with monkeypatch.context() as patch:
                patch.setattr(engine.store, "supersede_assignment", fail_after_withdrawal)
                with pytest.raises(RuntimeError, match="interrupted transfer"):
                    await engine.dispatch("task.assign", moved)
            assert (await engine.dispatch("task.show", {"id": task_id}))["owner"] == "formatter"
            assert engine.store.message(first)["state"] == "queued"
            assert not engine.store.queued("normalizer")

            await engine.dispatch("task.assign", moved)
            await engine.dispatch("task.assign", moved)
            assert engine.store.message(first)["state"] == "cancelled"
            assert len(engine.store.queued("normalizer")) == 1
            with pytest.raises(ValueError, match="failed or uncertain"):
                await engine.dispatch("message.retry", {"id": first})
            await engine.step()
            assert set(native.active) == {"normalizer"}
            await native.call("normalizer", "task.start", id=task_id)
            with pytest.raises(ValueError, match="is started"):
                await engine.dispatch("task.assign", original)
            await native.call("normalizer", "task.stall", id=task_id, reason="Bench unavailable")
            with pytest.raises(ValueError, match="current turn"):
                await engine.dispatch("task.assign", original)
            await native.complete("normalizer")

            reassigned = await native.call("project_manager", "task.assign", **original)
            assert reassigned["id"] == task_id and reassigned["objective"] == objective["id"]
            assert reassigned["owner"] == "formatter" and reassigned["status"] == "assigned"
            assert reassigned["reason"] is None
            await native.complete("project_manager")
            assert "Bench unavailable" in native.active["formatter"].text
            saved = await engine.dispatch("task.show", {"id": task_id})
            assert [event["action"] for event in saved["history"]] == [
                "create", "assign", "reassign", "start", "stall", "reassign",
            ]
            assert saved["history"][-1]["details"]["previous_owner"] == "normalizer"
            assert saved["history"][-1]["details"]["previous_reason"] == "Bench unavailable"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_retry_resumes_an_errored_seats_exact_native_thread(demo):
    from tinyrig.codex import CodexError

    class TimeoutOnce(FakeCodex):
        failed = False

        async def turn(self, seat, thread, text, *, writable):
            if not self.failed:
                self.failed = True
                raise CodexError("Timed out before the runtime acknowledged the turn")
            return await super().turn(seat, thread, text, writable=writable)

    project, database = demo

    async def verify():
        engine = Engine(project, database, now=lambda: 1000)
        native = TimeoutOnce(engine)
        await engine.open(native)
        try:
            message = await engine.dispatch("inbox.send", {"body": "Hello."})
            await engine.step()
            before = await engine.dispatch("seat.status", {"seat": "strategist"})
            assert before["state"] == "error"
            assert engine.store.message(message["id"])["state"] == "uncertain"
            await engine.step()
            assert not native.active
            await engine.dispatch("message.retry", {"id": message["id"]})
            await engine.step()
            assert native.resumed["strategist"] == before["thread"] == native.active["strategist"].thread
            await native.complete("strategist", "Received.")
            assert engine.store.message(message["id"])["state"] == "processed"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_scoped_local_commit_requires_operator_grant_and_started_assignment(demo):
    project, database = demo
    repository = project.repository
    tracked = "integration/label.py"

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", "-C", repository, *args],
            text=True,
        ).strip()

    git("init", "--quiet", "-b", "main")
    git("add", ".")
    git("commit", "--quiet", "-m", "Baseline")
    (repository / "private change.txt").write_text("Outside the integrator's scope")
    (repository / "integration/.codex").mkdir()
    (repository / "integration/.codex/config.toml").write_text("Protected metadata")

    async def verify():
        engine = Engine(project, database, now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            objective = await engine.dispatch("objective.create", {"body": "Update and verify the CLI wiring."})
            task = await engine.dispatch("task.create", {
                "objective": objective["id"], "title": "Assemble the CLI", "description": "Update label wiring",
                "criteria": "Existing integration checks pass", "write_scope": [tracked],
            })
            task_id = task["id"]
            await engine.dispatch("task.assign", {"id": task_id, "seat": "integrator"})
            await engine.step()
            assert "tinyrig_git_commit" in native.started["integrator"]
            assert "tinyrig_git_status" in native.started["integrator"]
            with pytest.raises(ValueError, match="started task"):
                await native.call("integrator", "git.commit", id=task_id, message="Record wiring")
            await native.call("integrator", "task.start", id=task_id)
            source = (repository / tracked).read_text()
            await native.call("integrator", "file.write", path=tracked, content=source + "\n# Scoped assembly change.\n")
            status = await native.call("integrator", "git.status")
            assert status == {"branch": "main", "head": git("rev-parse", "HEAD"),
                              "changes": [{"path": tracked, "status": ".M"}], "truncated": False}
            with pytest.raises(ValueError, match="operator authorization"):
                await native.call("integrator", "git.commit", id=task_id, message="Record wiring")
            grant = await engine.dispatch("task.authorize-commit", {"id": task_id})
            assert grant["scope"] == [tracked] and grant["target"]["head"] == git("rev-parse", "HEAD")
            result = await native.call("integrator", "git.commit", id=task_id, message="Record verified wiring")
            assert result["paths"] == [tracked] and result["head"] == git("rev-parse", "HEAD")
            assert f"TinyRig-Task: {task_id}" in git("log", "-1", "--format=%B")
            with pytest.raises(ValueError, match="operator authorization"):
                await native.call("integrator", "git.commit", id=task_id, message="Repeat denied")
        finally:
            await engine.close()

    asyncio.run(verify())
