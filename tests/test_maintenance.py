import asyncio
import shutil
from pathlib import Path

import pytest

from test_engine_workflow import FakeCodex
from tinyrig import config
from tinyrig.engine import Engine


def test_strategist_round_trip_with_maintenance(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "example"
    shutil.copytree(root / "examples/two-modules", repo)
    project = config.load(root / "factory.toml", repo / "project.toml")

    async def workflow():
        engine = Engine(project, tmp_path / "project.db", now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            for name in ("strategist", "project_manager"):
                await engine.dispatch("message.send", {"recipient": name, "body": "Check the maintenance route."})
            await engine.step()
            with pytest.raises(ValueError, match="maintenance contact"):
                await native.call("project_manager", "message.send", recipient="maintenance", body="A defect")
            report = await native.call("strategist", "message.send", recipient="maintenance", body="A defect")
            assert (await engine.dispatch("maintenance.list", {}))[0]["id"] == report["id"]
            reply = await engine.dispatch("maintenance.reply", {"id": report["id"], "body": "A fix is available."})
            assert reply["sender"] == "maintenance" and reply["recipient"] == "strategist"
            assert (await engine.dispatch("maintenance.list", {}))[1]["state"] == "processed"
            assert (await engine.dispatch("inbox.history", {"after": report["id"]})) == []
            await native.complete("strategist")
            assert "A fix is available." in native.active["strategist"].text
        finally:
            await engine.close()

    asyncio.run(workflow())
