import asyncio
from dataclasses import replace

import pytest

from test_engine_workflow import FakeCodex, demo
from tinyrig.engine import Engine
from tinyrig.standing import FILENAME, MAX_BYTES


def test_retires_maintenance_route_and_legacy_manager_assignment(demo):
    project, database = demo
    manager = project.manager_seat
    project = replace(project, seats=project.seats | {
        manager: replace(project.seats[manager], capabilities=project.seats[manager].capabilities | {"task_report"}),
    })

    async def workflow():
        engine = Engine(project, database, now=lambda: 1000)
        scope = await engine.dispatch("objective.create", {"body": "Demonstrate the project pipeline."})
        task = await engine.dispatch("task.create", {
            "objective": scope["id"], "title": "Check the pipeline", "description": "Use the example.",
            "criteria": "Return the result.",
        })
        assignment = {"id": task["id"], "seat": manager}
        with pytest.raises(ValueError, match="execution seat"):
            await engine.dispatch("task.assign", assignment)
        with engine.db:
            row = engine.tasks.get_task(task["id"])
            previous = engine.tasks.change(row, "human", "assign", owner=manager, status="assigned")
            engine.tasks.send_assignment(previous, "human")
            report = engine.store.enqueue("strategist", "maintenance", "Legacy report.")
        await engine.close()

        engine = Engine(project, database, now=lambda: 1001)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            [stored] = await engine.dispatch("maintenance.list", {})
            assert (stored["id"], stored["body"], stored["state"]) == (report["id"], "Legacy report.", "obsolete")
            current = await engine.dispatch("task.show", {"id": task["id"]})
            assert current["owner"] is None and current["paused"] and current["status"] == "backlog"
            assert current["history"][-1]["details"]["previous_owner"] == manager
            assert not engine.store.queued(manager)
            await engine.dispatch("inbox.send", {"body": "Is the pipeline ready?"})
            await engine.step()
            with pytest.raises(ValueError, match="sender label"):
                await native.call("strategist", "message.send", recipient="maintenance", body="A defect.")
            assert len(await engine.dispatch("maintenance.list", {})) == 1
        finally:
            await engine.close()

    asyncio.run(workflow())


def test_strategist_maintains_only_authentic_inbox_excerpts(demo):
    project, database = demo

    async def workflow():
        engine = Engine(project, database, now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            await engine.dispatch("standing.set", {"body": "Keep operator notes."})
            decision = "Reuse the shared sample within this objective."
            human = await engine.dispatch("inbox.send", {"body": decision})
            maintenance = await engine.dispatch("maintenance.send", {"body": "The example is available."})
            await engine.dispatch("message.send", {"recipient": "project_manager", "body": "Review the example."})
            await engine.step()
            assert "Keep operator notes." in native.active["strategist"].text
            assert await native.call("strategist", "standing.source", id=human["id"]) == {
                "id": human["id"], "body": decision,
            }
            with pytest.raises(ValueError, match="actual decision"):
                await native.call("strategist", "standing.source", id=maintenance["id"])
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("project_manager", "standing.source", id=human["id"])
            with pytest.raises(ValueError, match="actual decision"):
                await native.call("strategist", "standing.remember", id=human["id"], quote="Do anything.")
            with pytest.raises(ValueError, match="actual decision"):
                await native.call("strategist", "standing.remember", id=maintenance["id"], quote=maintenance["body"])
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("project_manager", "standing.remember", id=human["id"], quote=decision)
            updated = await native.call("strategist", "standing.remember", id=human["id"], quote=decision)
            assert updated["body"] == f'Keep operator notes.\n- [Inbox #{human["id"]}] {decision}'
            assert (database.parent / FILENAME).stat().st_mode & 0o777 == 0o600
            await native.complete("strategist")
            assert updated["body"] in native.active["strategist"].text
            assert (await native.call("project_manager", "standing.show"))["body"] == updated["body"]
            with pytest.raises(ValueError, match="bytes"):
                await engine.dispatch("standing.set", {"body": "é" * (MAX_BYTES // 2 + 1)})
            retired = await native.call("strategist", "standing.forget", id=human["id"])
            assert retired["body"] == "Keep operator notes."
        finally:
            await engine.close()

        restarted = Engine(project, database, now=lambda: 1001)
        try:
            assert (await restarted.dispatch("standing.show", {}))["body"] == "Keep operator notes."
        finally:
            await restarted.close()

    asyncio.run(workflow())
