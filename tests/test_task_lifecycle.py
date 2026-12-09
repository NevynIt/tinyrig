import asyncio
import shutil
from pathlib import Path

import pytest

from test_engine_workflow import FakeCodex
from tinyrig import config
from tinyrig.engine import Engine


def test_obsolete_work_leaves_the_queue_but_keeps_scope_and_history(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "example"
    shutil.copytree(root / "examples/two-modules", repo)
    project = config.load(root / "factory.toml", repo / "project.toml")

    async def workflow():
        engine = Engine(project, tmp_path / "project.db", now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            scope = "Build and test the pipeline in several slices."
            objective = (await engine.dispatch("objective.create", {"body": scope}))["id"]
            template = {"objective": objective, "description": "Check the route.", "criteria": "Show its result."}
            old = (await engine.dispatch("task.create", template | {"title": "Original route"}))["id"]
            follow = (await engine.dispatch("task.create", template | {"title": "Alternate route"}))["id"]
            dependent = (await engine.dispatch("task.create", template | {
                "title": "Requires original", "dependencies": [old],
            }))["id"]
            for name in ("strategist", "project_manager"):
                await engine.dispatch("message.send", {"recipient": name, "body": "Review the obsolete work."})
            await engine.step()
            report = await native.call(
                "strategist", "message.send", recipient="maintenance", body="The old runner is missing.", task_id=old,
            )
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("project_manager", "maintenance.obe", id=report["id"], reason="No longer needed.")
            retired = await native.call("strategist", "maintenance.obe", id=report["id"], reason="Runner replaced.")
            assert retired["body"] == report["body"] and retired["error"] == "Runner replaced."
            assert (await native.call("strategist", "maintenance.list"))[0]["state"] == "obsolete"
            assert (await engine.dispatch("inbox.activity", {}))["maintenance_waiting"] == 0
            with pytest.raises(ValueError, match="marked OBE"):
                await engine.dispatch("maintenance.reply", {"id": report["id"], "body": "Late response."})

            await native.call("project_manager", "task.assign", id=old, seat="builder")
            await native.call("project_manager", "task.obe", id=old, reason="Use the alternate route.")
            stored = await engine.dispatch("task.show", {"id": old})
            assert stored["status"] == "obsolete" and stored["history"][-1]["action"] == "obe"
            assert not (await engine.dispatch("task.show", {"id": dependent}))["ready"]
            assert (await engine.dispatch("inbox.activity", {}))["open_tasks"] == 2
            assert [row["kind"] for row in engine.store.queued("builder")] == ["task-control"]
            await native.call("project_manager", "task.assign", id=follow, seat="builder")
            assert (await native.call("project_manager", "objective.list"))[0]["body"] == scope
            assert (await engine.dispatch("inbox.objectives", {}))[0]["counts"]["obsolete"] == 1
        finally:
            await engine.close()

    asyncio.run(workflow())


def test_manager_closes_a_failed_attempt_and_frees_the_seat(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "example"
    shutil.copytree(root / "examples/two-modules", repo)
    project = config.load(root / "factory.toml", repo / "project.toml")

    async def workflow():
        engine = Engine(project, tmp_path / "project.db", now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            await engine.dispatch("message.send", {"recipient": "project_manager", "body": "Review the attempt."})
            objective = (await engine.dispatch("objective.create", {"body": "Verify two routes."}))["id"]
            template = {"objective": objective, "description": "Check the route.", "criteria": "Show its result."}
            old = (await engine.dispatch("task.create", template | {"title": "Original route"}))["id"]
            follow = (await engine.dispatch("task.create", template | {"title": "Alternate route"}))["id"]
            dependent = (await engine.dispatch("task.create", template | {
                "title": "Requires original", "dependencies": [old],
            }))["id"]
            await engine.dispatch("task.assign", {"id": old, "seat": "builder"})
            await engine.step()
            await native.call("builder", "task.start", id=old)
            await native.call("builder", "task.submit", id=old, evidence="Tool returned a verified negative result.")
            await native.call("project_manager", "task.reject", id=old, reason="Investigate options.")
            manager = native.active["project_manager"]
            args = {"id": old, "reason": "Original route superseded after a failed attempt."}
            with pytest.raises(ValueError, match="current turn"):
                await engine.tool(manager.thread, "tinyrig_task_close_failed", args, manager.turn)
            with pytest.raises(ValueError, match="assignment limit"):
                await native.call("project_manager", "task.assign", id=follow, seat="builder")
            # Keep the rework assignment queued until the manager closes it.
            with engine.db:
                engine.db.execute("UPDATE seats SET stopped=1 WHERE name='builder'")
            await native.complete("builder")
            failed = await engine.tool(manager.thread, "tinyrig_task_close_failed", args, manager.turn)
            assert failed["status"] == failed["result"] == "failed"
            assert failed["owner"] == "builder" and failed["evidence"] == "Tool returned a verified negative result."
            assert not engine.tasks.task(engine.tasks.get_task(dependent))["ready"]
            assert not any(task["id"] == old for task in engine.tasks.outstanding())
            assert (await engine.dispatch("inbox.activity", {}))["open_tasks"] == 2
            assert engine.db.execute("""
                SELECT state FROM messages WHERE task_id=? AND kind='assignment' ORDER BY id DESC LIMIT 1
            """, (old,)).fetchone()["state"] == "cancelled"
            new = await native.call("project_manager", "task.assign", id=follow, seat="builder")
            assert new["status"] == "assigned"
            with pytest.raises(ValueError, match="expected submitted"):
                await native.call("project_manager", "task.accept", id=old)
        finally:
            await engine.close()

    asyncio.run(workflow())


def test_task_pause_holds_delivery_and_managed_writes(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "example"
    shutil.copytree(root / "examples/two-modules", repo)
    project = config.load(root / "factory.toml", repo / "project.toml")

    async def workflow():
        engine = Engine(project, tmp_path / "project.db", now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            objective = (await engine.dispatch("objective.create", {"body": "Check the output."}))["id"]
            task = (await engine.dispatch("task.create", {
                "objective": objective, "title": "Check", "description": "Check build output.",
                "criteria": "Return evidence.",
            }))["id"]
            await engine.dispatch("task.assign", {"id": task, "seat": "builder"})
            reason = "Wait for the operator's decision."
            held = await engine.dispatch("task.pause", {"id": task, "reason": reason})
            assert held["paused"] and held["status"] == "assigned"
            await engine.step()
            started = native.active["builder"]
            assert not started.writable and f"Paused: {reason}" in started.text
            with pytest.raises(ValueError, match="unpause"):
                await native.call("builder", "task.start", id=task)
            await native.complete("builder")
            assert "builder" not in native.active
            assert (await engine.dispatch("seat.status", {"seat": "builder"}))["state"] == "idle"
            await engine.dispatch("task.unpause", {"id": task})
            await engine.step()
            assert "Task hold: clear." in native.active["builder"].text
            await native.complete("builder")
            assert "Task assignment" in native.active["builder"].text
            await native.call("builder", "task.start", id=task)
            await engine.dispatch("task.pause", {"id": task, "reason": reason})
            with pytest.raises(ValueError, match="started task"):
                await native.call("builder", "file.write", path="out/receipt.txt", content="test")
            await native.call("builder", "task.stall", id=task, reason="Input missing.")
            current = await engine.dispatch("task.unpause", {"id": task})
            assert not current["paused"] and current["status"] == "stalled"
            assert current["reason"] == "Input missing."
        finally:
            await engine.close()

    asyncio.run(workflow())
