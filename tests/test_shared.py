import asyncio
import shutil
from pathlib import Path

import pytest

from test_engine_workflow import FakeCodex
from tinyrig import config
from tinyrig.engine import Engine


def test_shell_free_seats_can_share_text_and_clean_their_own_folder(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "example"
    shutil.copytree(root / "examples/two-modules", repo)
    project = config.load(root / "factory.toml", repo / "project.toml")
    (tmp_path / "shared/strategist").mkdir(parents=True)

    async def workflow():
        engine = Engine(project, tmp_path / "project.db", now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            for name in ("strategist", "project_manager"):
                await engine.dispatch("message.send", {"recipient": name, "body": "Check the shared folder."})
            await engine.step()
            path = "strategist/decision.md"
            body = "Use the existing public interface."
            await native.call("strategist", "shared.write", path=path, content=body)
            assert (await native.call("project_manager", "shared.list", path="."))["entries"] == ["strategist/"]
            assert (await native.call("project_manager", "shared.read", path=path))["content"] == body
            with pytest.raises(ValueError, match="owning seat"):
                await native.call("project_manager", "shared.remove", path=path)
            with pytest.raises(ValueError, match="owning seat"):
                await native.call("project_manager", "shared.write", path=path, content="Other")
            with pytest.raises(ValueError, match="relative"):
                await native.call("strategist", "shared.write", path="strategist/../private.md", content=body)
            (tmp_path / "shared/strategist/link.md").symlink_to(repo / "README.md")
            with pytest.raises(ValueError, match="Cannot read"):
                await native.call("project_manager", "shared.read", path="strategist/link.md")
            await native.call("strategist", "shared.remove", path=path)
            assert (await native.call("project_manager", "shared.list", path="strategist"))["entries"] == []
        finally:
            await engine.close()

    asyncio.run(workflow())
