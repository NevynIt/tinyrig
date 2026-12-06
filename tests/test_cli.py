import asyncio
import json
import stat
from pathlib import Path

import pytest

from tinyrig import cli, config, server

ROOT = Path(__file__).resolve().parents[1]
FACTORY = ROOT / "factory.toml"
PROJECT = ROOT / "examples/two-modules/project.toml"


def test_cli_validates_offline_and_maps_structured_options(tmp_path, monkeypatch, capsys):
    assert cli.main(["validate", "--factory", str(FACTORY), "--project", str(PROJECT)]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert "strategist" in validated["seats"]
    assert cli.main(["inspect", "integrator", "--factory", str(FACTORY), "--project", str(PROJECT)]) == 0
    compiled = json.loads(capsys.readouterr().out)
    assert compiled["prompt_layers"][0]["source"] == "factory.templates.integrator.base_prompt"
    assert "tinyrig_git_commit" in {tool["name"] for tool in compiled["tools"]}

    def request(state, op, args):
        assert state == tmp_path
        assert op == "task.create"
        assert args == {
            "title": "Label",
            "description": "Implement the label formatter",
            "criteria": "Formats a label",
            "objective": "O001",
            "priority": 2,
            "dependencies": ["T001", "T002"],
            "write_scope": ["modules/formatter"],
        }
        return {"id": "T003"}

    monkeypatch.setattr(cli, "request", request)
    assert cli.main([
        "--state-dir", str(tmp_path), "task", "create",
        "--title", "Label", "--description", "Implement the label formatter",
        "--criteria", "Formats a label", "--objective", "O001", "--priority", "2",
        "--depends-on", "T001", "--depends-on", "T002", "--write-scope", "modules/formatter",
    ]) == 0
    assert json.loads(capsys.readouterr().out) == {"id": "T003"}


def test_unix_service_is_private_exclusive_and_stops_cleanly(tmp_path, monkeypatch):
    class QuietRuntime:
        def __init__(self, *_args):
            pass

        async def open(self):
            pass

        async def limits(self):
            return {}

        async def close(self):
            pass

    monkeypatch.setattr(server, "CodexRuntime", QuietRuntime)
    project = config.load(FACTORY, PROJECT)
    state = tmp_path / "state"
    socket_path = state / server.SOCKET_NAME

    async def verify():
        service = asyncio.create_task(server.serve(project, state))
        try:
            async with asyncio.timeout(3):
                while not socket_path.exists():
                    if service.done():
                        await service
                    await asyncio.sleep(.01)
            assert stat.S_IMODE(state.stat().st_mode) == 0o700
            assert stat.S_IMODE(socket_path.stat().st_mode) == 0o600
            with pytest.raises(ValueError, match="already running"):
                await server.serve(project, state)

            reader, writer = await asyncio.open_unix_connection(socket_path)
            writer.write(b'{"op":"status","args":{},"actor":"strategist"}\n')
            await writer.drain()
            rejected = json.loads(await reader.readline())
            writer.close()
            await writer.wait_closed()
            assert "error" in rejected

            status = await asyncio.to_thread(cli.request, state, "status", {})
            assert status["project"] == project.name
            assert status["connected"]
            result = await asyncio.to_thread(
                cli.request, state, "objective.create", {"body": "Implement the label formatter"}
            )
            assert result["id"] == "O001"
            assert await asyncio.to_thread(cli.request, state, server.SHUTDOWN, {}) == {"stopping": True}
            await asyncio.wait_for(service, 3)
            assert not socket_path.exists()
        finally:
            if not service.done():
                service.cancel()
                await asyncio.gather(service, return_exceptions=True)

    asyncio.run(verify())
