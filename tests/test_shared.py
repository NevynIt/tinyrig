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
            await native.call("strategist", "write_shared_file", path=path, content=body)
            assert (await native.call("project_manager", "list_shared_directory", path="."))["entries"] == ["strategist/"]
            assert (await native.call("project_manager", "read_shared_file", path=path))["content"] == body
            with pytest.raises(ValueError, match="owning seat"):
                await native.call("project_manager", "remove_shared_file", path=path)
            with pytest.raises(ValueError, match="owning seat"):
                await native.call("project_manager", "write_shared_file", path=path, content="Other")
            with pytest.raises(ValueError, match="relative"):
                await native.call("strategist", "write_shared_file", path="strategist/../private.md", content=body)
            (tmp_path / "shared/strategist/link.md").symlink_to(repo / "README.md")
            with pytest.raises(ValueError, match="Cannot read"):
                await native.call("project_manager", "read_shared_file", path="strategist/link.md")
            await native.call("strategist", "remove_shared_file", path=path)
            assert (await native.call("project_manager", "list_shared_directory", path="strategist"))["entries"] == []
        finally:
            await engine.close()

    asyncio.run(workflow())


def test_image_seat_saves_only_its_generated_png_to_its_writable_directory(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = shutil.copytree(root / "examples/two-modules", tmp_path / "example")
    manifest = repo / "project.toml"
    manifest.write_text(manifest.read_text().replace('[seats.documentation]',
                                                    '[seats.documentation]\nimage_generation = true'))
    project = config.load(root / "factory.toml", manifest)
    png = b"\x89PNG\r\n\x1a\nimage data"

    async def workflow():
        engine = Engine(project, tmp_path / "project.db", now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            for name in ("strategist", "documentation"):
                await engine.dispatch("message.send", {"recipient": name, "body": "Review the illustration."})
            await engine.step()
            assert "save_generated_image" in native.started["documentation"]
            assert not project.seats["documentation"].shell
            native_image_root = tmp_path / "codex" / "generated_images"
            thread = native_image_root / native.active["documentation"].thread
            other_thread = native_image_root / native.active["strategist"].thread
            thread.mkdir(parents=True)
            other_thread.mkdir()
            (thread / "own.png").write_bytes(png)
            (other_thread / "other.png").write_bytes(png)
            (thread / "link.png").symlink_to(other_thread / "other.png")
            for filename in ("other.png", "link.png"):
                with pytest.raises(ValueError, match="Cannot read generated image"):
                    await native.call("documentation", "save_generated_image", filename=filename, path="docs/asset.png")
            with pytest.raises(ValueError, match="generated PNG filename"):
                await native.call("documentation", "save_generated_image", filename="../strategist-1/other.png",
                                  path="docs/asset.png")
            with pytest.raises(ValueError, match="outside this seat"):
                await native.call("documentation", "save_generated_image", filename="own.png", path="modules/asset.png")
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("strategist", "save_generated_image", filename="other.png", path="docs/asset.png")
            assert await native.call("documentation", "save_generated_image", filename="own.png", path="docs/asset.png") == {
                "path": "docs/asset.png", "bytes": len(png),
            }
            assert (repo / "docs/asset.png").read_bytes() == png
        finally:
            await engine.close()

    asyncio.run(workflow())
