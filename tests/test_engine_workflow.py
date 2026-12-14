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
from tinyrig.deployment import Deployment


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

    async def call(self, seat, tool_name, /, **args):
        active = self.active[seat]
        return await self.engine.tool(active.thread, tool_name, args, active.turn)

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


@pytest.fixture
def planning(tmp_path):
    repository = shutil.copytree(ROOT / "examples/architecture-planning", tmp_path / "planning")
    return load(repository / "factory.toml", repository / "project.toml"), tmp_path / "project.db"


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
            guide = await native.call("strategist", "read_skill", name="tinyrig_operator_guide")
            assert "tinyrig budget status" in guide["instructions"] and "approval checkbox" in guide["instructions"]
            assert (await engine.dispatch("inbox.activity", {}))["working"] == ["strategist"]
            assert await native.call("strategist", "list_approved_objectives") == []
            roster = {seat["name"]: seat for seat in await native.call("strategist", "list_seats")}
            assert roster["integrator"]["template"] == "integrator"
            assert "git_commit" in roster["integrator"]["capabilities"]
            assert "write_file" not in native.started["strategist"]
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("strategist", "tinyrig_seat_list")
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
                await native.call("strategist", "create_task", objective=objective)
            with pytest.raises(ValueError, match="unexpected or missing arguments"):
                await native.call("strategist", "send_seat_message", recipient="project_manager", body="Scope",
                                  sender="human")
            await native.call("strategist", "send_seat_message", recipient="project_manager",
                              body=f"Approved objective {objective}. Coordinate both modules.")
            await native.complete("strategist", "Work is approved and has been relayed.")

            normalizing = await native.call(
                "project_manager", "create_task", objective=objective, owner="normalizer",
                title="Casefold label text", criteria="Mixed case becomes lowercase",
            )
            normalizer_id = normalizing["id"]
            formatting = await native.call(
                "project_manager", "create_task", objective=objective, owner="formatter",
                title="Change label delimiters", criteria="Output is wrapped in parentheses",
            )
            formatter_id = formatting["id"]
            summary = await engine.dispatch("inbox.task_summary", {})
            assert {task["id"] for task in summary["tasks"]} == {normalizer_id, formatter_id}
            assert summary["queues"] == []
            for seat, task_id in (("normalizer", normalizer_id), ("formatter", formatter_id)):
                await native.call("project_manager", "send_seat_message", recipient=seat, task_id=task_id,
                                  body="Make the approved change in your module and report evidence.")
            progress, = await engine.dispatch("inbox.objectives", {})
            assert progress["counts"]["queued"] == 2
            await native.complete("project_manager")
            assert set(native.active) == {"normalizer", "formatter"}
            assert f"Related task note: {normalizer_id}" in native.active["normalizer"].text
            assert "Current TinyRig budget" not in native.active["normalizer"].text
            assert (await engine.dispatch("seat.status", {"seat": "normalizer"}))["active_task"] == normalizer_id
            with pytest.raises(ValueError, match="Skill is not selected"):
                await native.call("normalizer", "read_skill", name="tinyrig_operator_guide")

            normalized = "def normalize(text: str) -> str:\n    return text.strip().casefold()\n"
            assert {"read_file", "write_file", "write_shared_file"}.isdisjoint(native.started["normalizer"])
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("normalizer", "read_file", path=NORMALIZER)
            turn = native.active["normalizer"]
            with pytest.raises(ValueError, match="calling seat and turn"):
                await engine.tool(turn.thread, "update_task", {"id": normalizer_id}, "other-turn")
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("normalizer", "write_file", path=NORMALIZER, content=normalized)
            assert turn.writable
            (project.repository / NORMALIZER).write_text(normalized)
            assert label(project, "  MiXeD  ") == "[mixed]"
            await native.call("normalizer", "update_task", id=normalizer_id, status="submitted",
                              evidence="The label command returned [mixed] for mixed case input.")
            await native.call("normalizer", "send_seat_message", recipient="project_manager", task_id=normalizer_id,
                              body="The normalizer casefolds mixed case.")
            await native.complete("normalizer")

            assert native.active["formatter"].writable
            (project.repository / FORMATTER).write_text('def format_label(text: str) -> str:\n    return f"({text})"\n')
            assert label(project, "  MiXeD  ") == "(mixed)"
            assert label(project, "  ") == "()"
            await native.call("formatter", "update_task", id=formatter_id, status="submitted",
                              evidence="The command produced (mixed) and () for mixed case and blank input.")
            await native.call("formatter", "send_seat_message", recipient="project_manager", task_id=formatter_id,
                              body="Parentheses were verified with mixed case and blank inputs.")
            await native.complete("formatter")
            submission = await native.call("project_manager", "get_task", id=normalizer_id)
            assert submission["status"] == "submitted" and "[mixed]" in submission["evidence"]
            await native.call("project_manager", "update_task", id=normalizer_id, status="completed")
            await native.complete("project_manager")
            accepted = await native.call("project_manager", "update_task", id=formatter_id, status="completed")
            assert accepted["status"] == "completed"
            progress, = await engine.dispatch("inbox.objectives", {})
            assert progress["counts"] == {"queued": 0, "started": 0, "stalled": 0, "submitted": 0, "completed": 2}
            await native.call("project_manager", "send_seat_message", recipient="strategist",
                              body="Both notes completed. Outputs (mixed) and () were verified.")
            await native.complete("project_manager")

            report = "Both label changes passed verification. The command renders `(mixed)` for mixed case input."
            await native.call("strategist", "send_seat_message", recipient="human", body=report)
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


def test_combined_architect_takes_approval_through_independent_review(planning):
    project, database = planning

    async def run():
        engine = Engine(project, database, now=lambda: 1000, extensions=Deployment(project, database.parent))
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            await engine.dispatch("inbox.send", {"body": "What is the smallest offline slice?"})
            await engine.step()
            assert list(native.active) == ["architect"]
            await native.complete("architect", "Save and reopen a short note on one device.")
            assert not native.active
            assert await engine.dispatch("objective.list", {}) == []
            assert await engine.dispatch("task.list", {}) == []

            approval = await engine.dispatch("inbox.send", {"body": "Design that offline slice.", "authorize": True})
            await engine.step()
            objective = approval["objective"]
            assert f"Approved work {objective}" in native.active["architect"].text
            assert await native.call("architect", "read_operator_message", id=approval["id"]) == {
                "id": approval["id"], "body": f"Approved work {objective}\n\nDesign that offline slice.",
            }
            assert "create_task" in native.started["architect"]
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("architect", "authorize_objective", body="Approve implementation too.")
            with pytest.raises(ValueError, match="authenticated human"):
                await engine.dispatch("inbox.send", {"body": "Approve implementation", "authorize": True},
                                      actor="architect")
            with pytest.raises(ValueError, match="unexpected or missing arguments"):
                await native.call("architect", "send_seat_message", recipient="reviewer", body="Scope", sender="human")
            with pytest.raises(ValueError, match="different seat"):
                await native.call("architect", "send_seat_message", recipient="architect", body="Approval received.")
            with pytest.raises(ValueError, match="outside this seat"):
                await native.call("architect", "write_file", path="reviews/self.md", content="Independent review")
            with pytest.raises(ValueError, match="Authoritative configuration"):
                await native.call("architect", "read_file", path="project.toml")

            design = await native.call("architect", "create_task", objective=objective, owner="architect",
                                       title="Draft the offline design")
            await native.call("architect", "write_file", path="design/storage.md", content="Use device-local storage.")
            await native.call("architect", "update_task", id=design["id"], status="completed")
            review = await native.call("architect", "create_task", objective=objective, owner="reviewer",
                                       title="Review the offline design")
            await native.call("architect", "send_seat_message", recipient="reviewer", task_id=review["id"],
                              body="Check design/storage.md for a material gap in offline recovery.")
            thread = native.active["architect"].thread
            await native.call("architect", "send_seat_message", recipient="human",
                              body="The draft is ready for independent review.")
            await native.complete("architect", "I sent the draft status to the operator.")

            assert list(native.active) == ["reviewer"]
            assert "Use device-local storage." in (
                await native.call("reviewer", "read_file", path="design/storage.md")
            )["content"]
            with pytest.raises(ValueError, match="Only the Inbox contact"):
                await native.call("reviewer", "send_seat_message", recipient="human", body="I'm the Inbox contact.")
            finding = "Verify the note can be reopened after the app closes."
            await native.call("reviewer", "write_file", path="reviews/storage.md", content=finding)
            await native.call("reviewer", "update_task", id=review["id"], status="submitted", evidence=finding)
            await native.call("reviewer", "send_seat_message", recipient="architect", task_id=review["id"], body=finding)
            await native.complete("reviewer")

            assert list(native.active) == ["architect"] and native.active["architect"].thread == thread
            assert finding in native.active["architect"].text
            await native.call("architect", "write_file", path="plans/checks.md", content=finding)
            await native.call("architect", "update_task", id=review["id"], status="completed")
            report = "Design and independent review are complete. The plan includes reopening the saved note."
            await native.call("architect", "send_seat_message", recipient="human", body=report)
            await native.complete("architect", "Reviewed the findings.")

            history = await engine.dispatch("inbox.history", {})
            assert [row["sender"] for row in history] == ["human", "architect", "human", "architect", "architect"]
            assert history[-1]["body"] == report
            assert (await engine.dispatch("objective.list", {}))[0]["id"] == objective
            assert engine.db.execute("SELECT COUNT(*) FROM objectives").fetchone()[0] == 1
            assert engine.db.execute("SELECT COUNT(*) FROM messages WHERE sender=recipient").fetchone()[0] == 0
            assert set(native.persisted.threads.values()) == {"architect", "reviewer"}
            assert len(native.persisted.threads) == 2 and not native.active
        finally:
            await engine.close()

    asyncio.run(run())


def test_one_seat_can_own_and_finish_its_approved_work(planning):
    project, database = planning
    config = project.project_path
    config.write_text(config.read_text().split("[seats.reviewer]")[0])
    project = load(project.factory_path, config)
    assert set(project.seats) == {project.inbox_seat} == {project.manager_seat}

    async def run():
        engine = Engine(project, database, now=lambda: 1000, extensions=Deployment(project, database.parent))
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            approved = await engine.dispatch("inbox.send", {"body": "Plan the first offline check.", "authorize": True})
            await engine.step()
            task = await native.call("architect", "create_task", objective=approved["objective"], owner="architect",
                                     title="Plan the first check")
            await native.call("architect", "write_file", path="plans/first.md", content="Save a note and reopen it.")
            await native.call("architect", "update_task", id=task["id"], status="completed", evidence="plans/first.md")
            thread = native.active["architect"].thread
            await native.complete("architect", "The verification plan is saved in plans/first.md.")
            assert not native.active
            assert (await engine.dispatch("task.show", {"id": task["id"]}))["status"] == "completed"
        finally:
            await engine.close()

        engine = Engine(project, database, now=lambda: 1000)
        resumed = FakeCodex(engine, native.persisted)
        await engine.open(resumed)
        try:
            await engine.dispatch("inbox.send", {"body": "Where is the plan?"})
            for _ in range(3):
                await engine.step()
                await asyncio.sleep(0)
            assert resumed.resumed == {"architect": thread} and not resumed.started
            await resumed.complete("architect", "See plans/first.md.")
            history = await engine.dispatch("inbox.history", {})
            assert [(row["sender"], row["recipient"]) for row in history] == [
                ("human", "architect"), ("architect", "human"), ("human", "architect"), ("architect", "human"),
            ]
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


def test_scoped_local_commit_requires_operator_grant_without_task(demo):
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
        engine = Engine(project, database, now=lambda: 1000, extensions=Deployment(project, database.parent))
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            await engine.dispatch("message.send", {"recipient": "integrator", "body": "Verify wiring."})
            await engine.step()
            assert "commit_project_files" in native.started["integrator"]
            assert "get_git_status" in native.started["integrator"]
            assert native.active["integrator"].writable
            source = (repository / tracked).read_text()
            (repository / tracked).write_text(source + "\n# Scoped assembly change.\n")
            status = await native.call("integrator", "get_git_status")
            assert status == {"branch": "main", "head": git("rev-parse", "HEAD"),
                              "changes": [{"path": tracked, "status": ".M"}], "truncated": False}
            with pytest.raises(ValueError, match="operator authorization"):
                await native.call("integrator", "commit_project_files", message="Record wiring")
            grant = await engine.dispatch("git.authorize", {"seat": "integrator", "paths": [tracked]})
            assert grant["scope"] == [tracked] and grant["target"]["head"] == git("rev-parse", "HEAD")
            result = await native.call("integrator", "commit_project_files", message="Record verified wiring")
            assert result["paths"] == [tracked] and result["head"] == git("rev-parse", "HEAD")
            assert git("log", "-1", "--format=%B") == "Record verified wiring"
            with pytest.raises(ValueError, match="operator authorization"):
                await native.call("integrator", "commit_project_files", message="Repeat denied")
        finally:
            await engine.close()

    asyncio.run(verify())
