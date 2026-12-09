import asyncio

from test_engine_workflow import FakeCodex, demo
from tinyrig.engine import Engine


def test_obsolete_and_failed_notes_keep_evidence_without_cancelling_messages(demo):
    project, db = demo

    async def workflow():
        engine = Engine(project, db, now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            objective = (await engine.dispatch("objective.create", {"body": "Verify two routes"}))["id"]
            original = (await engine.dispatch("task.create", {
                "objective": objective, "owner": "builder", "title": "Original route",
            }))["id"]
            replacement = (await engine.dispatch("task.create", {
                "objective": objective, "owner": "builder", "title": "Alternate route",
            }))["id"]
            first = await engine.dispatch("message.send", {
                "recipient": "builder", "task_id": original, "body": "Keep the original receipt.",
            })
            await engine.dispatch("message.send", {"recipient": "project_manager", "body": "Update the notes."})
            await engine.step()
            await native.call("builder", "task.update", id=original, status="submitted", evidence="A verified negative.")
            await native.call("project_manager", "task.update", id=original, status="failed", reason="Unsuccessful.")
            await native.call("project_manager", "task.update", id=replacement, status="obsolete", reason="Scope changed.")
            assert (await engine.dispatch("inbox.activity", {}))["open_tasks"] == 0
            assert engine.store.message(first["id"])["state"] == "delivered"
            note = await engine.dispatch("task.show", {"id": original})
            assert note["status"] == "failed" and note["evidence"] == "A verified negative."
            counts = (await engine.dispatch("inbox.objectives", {}))[0]["counts"]
            assert counts["failed"] == counts["obsolete"] == 1
        finally:
            await engine.close()

    asyncio.run(workflow())


def test_recorded_pause_does_not_hold_a_peer_message(demo):
    project, db = demo

    async def workflow():
        engine = Engine(project, db, now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            task = (await engine.dispatch("task.create", {"title": "Check the example", "owner": "formatter"}))["id"]
            await engine.dispatch("task.update", {"id": task, "pause_reason": "Wait for product input."})
            await engine.dispatch("message.send", {
                "recipient": "formatter", "task_id": task, "body": "Can you point me to the design?",
            })
            await engine.step()
            assert native.active["formatter"].writable
            assert "Recorded pause" in native.active["formatter"].text
            await native.call("formatter", "task.update", id=task, next_step="Read the draft.")
            assert (await engine.dispatch("task.show", {"id": task}))["next_step"] == "Read the draft."
        finally:
            await engine.close()

    asyncio.run(workflow())
