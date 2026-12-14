import asyncio
import json
import shutil
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from tinyrig import cli, config, server

ROOT = Path(__file__).resolve().parents[1]
FACTORY = ROOT / "factory.toml"
PROJECT = ROOT / "examples/two-modules/project.toml"


class QuietRuntime:
    def __init__(self, *_args, **_kwargs):
        pass

    async def open(self):
        pass

    async def limits(self):
        return {}

    async def close(self):
        pass


def test_cli_validates_offline_and_maps_structured_options(tmp_path, monkeypatch, capsys):
    assert cli.main(["validate", "--factory", str(FACTORY), "--project", str(PROJECT)]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert "strategist" in validated["seats"]
    assert cli.main(["inspect", "integrator", "--factory", str(FACTORY), "--project", str(PROJECT)]) == 0
    compiled = json.loads(capsys.readouterr().out)
    assert compiled["prompt_layers"][0]["source"] == "factory.templates.integrator.base_prompt"
    assert "commit_project_files" in {tool["name"] for tool in compiled["tools"]}

    def request(state, op, args):
        assert state == tmp_path
        assert op == "task.create"
        assert args == {
            "title": "Label",
            "description": "Implement the label formatter",
            "criteria": "Formats a label",
            "objective": "O001",
            "priority": 2,
            "owner": "formatter",
            "next_step": "Read the examples",
        }
        return {"id": "T003"}

    monkeypatch.setattr(cli, "request", request)
    assert cli.main([
        "--state-dir", str(tmp_path), "task", "create",
        "--title", "Label", "--description", "Implement the label formatter",
        "--criteria", "Formats a label", "--objective", "O001", "--priority", "2",
        "--owner", "formatter", "--next-step", "Read the examples",
    ]) == 0
    assert json.loads(capsys.readouterr().out) == {"id": "T003"}


def test_unix_service_is_private_exclusive_and_stops_cleanly(tmp_path, monkeypatch):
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


def test_factory_forwards_local_inference_to_private_socket(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "CodexRuntime", QuietRuntime)
    project = config.load(FACTORY, PROJECT)
    state = tmp_path / "s"
    state.mkdir(mode=0o700)

    async def verify():
        async def upstream(reader, writer):
            assert await reader.readexactly(4) == b"ping"
            writer.write(b"pong")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        port_probe = await asyncio.start_server(lambda reader, writer: writer.close(), "127.0.0.1", 0)
        port = port_probe.sockets[0].getsockname()[1]
        port_probe.close()
        await port_probe.wait_closed()
        model_server = await asyncio.start_unix_server(upstream, state / server.LOCAL_INFERENCE_SOCKET)
        inference = config.LocalInference(f"http://127.0.0.1:{port}/v1", 4, 32768, unix_socket=True)
        async with model_server, asyncio.timeout(5):
            service = asyncio.create_task(server.serve(replace(project, local_inference=inference), state))
            try:
                while not (state / server.SOCKET_NAME).is_socket():
                    if service.done():
                        await service
                    await asyncio.sleep(.01)
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(b"ping")
                await writer.drain()
                assert await reader.readexactly(4) == b"pong"
                assert not await reader.read()
                writer.close()
                await writer.wait_closed()
                await asyncio.to_thread(cli.request, state, server.SHUTDOWN, {})
                await service
                with pytest.raises(OSError):
                    await asyncio.open_connection("127.0.0.1", port)
            finally:
                if not service.done():
                    service.cancel()
                    await asyncio.gather(service, return_exceptions=True)

    asyncio.run(verify())


def test_folder_context_routes_two_live_projects(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(server, "CodexRuntime", QuietRuntime)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    monkeypatch.delenv("TINYRIG_STATE_DIR", raising=False)
    projects = {}
    for name, config_folder in (("First", "."), ("Second", "rig")):
        repo = tmp_path / name
        shutil.copytree(PROJECT.parent, repo)
        manifest_dir = repo / config_folder
        manifest_dir.mkdir(exist_ok=True)
        manifest = manifest_dir / "project.toml"
        manifest.write_text(PROJECT.read_text().replace("Label Line", name).replace(
            'repository = "."', 'repository = ".."' if config_folder == "rig" else 'repository = "."',
        ))
        if config_folder == "rig":
            (repo / "project.toml").unlink()
        shutil.copyfile(FACTORY, manifest_dir / "factory.toml")

        child = repo / "modules/formatter"
        monkeypatch.chdir(child)
        assert cli.main(["validate"]) == 0
        validated = json.loads(capsys.readouterr().out)
        assert validated["repository"] == str(repo)
        assert validated["project_path"] == str(manifest)
        assert cli.main(["inspect", "formatter"]) == 0
        assert json.loads(capsys.readouterr().out)["provenance"]["project_path"] == str(manifest)
        projects[name] = child, manifest, Path(validated["state_dir"])
    assert projects["First"][2] != projects["Second"][2]

    async def verify():
        services = []
        try:
            for _, manifest, state in projects.values():
                project = config.load_project(project=manifest)
                services.append(asyncio.create_task(server.serve(project, state)))
            async with asyncio.timeout(3):
                while not all((state / server.SOCKET_NAME).exists() for _, _, state in projects.values()):
                    for service in services:
                        if service.done():
                            await service
                    await asyncio.sleep(.01)

            async def command(args):
                assert await asyncio.to_thread(cli.main, args) == 0
                return json.loads(capsys.readouterr().out)

            for name, (child, _, _) in projects.items():
                monkeypatch.chdir(child)
                assert (await command(["status"]))["project"] == name
                assert (await command(["objective", "authorize", name]))["id"] == "O001"
                assert (await command(["objective", "list"]))[0]["body"] == name
                assert "tools" in await command(["inspect", "formatter"])
            assert (await command(["--state-dir", str(projects["First"][2]), "status"]))["project"] == "First"
            monkeypatch.setenv("TINYRIG_STATE_DIR", str(projects["First"][2]))
            assert (await command(["status"]))["project"] == "First"
            monkeypatch.delenv("TINYRIG_STATE_DIR")

            independent = projects["First"][0] / "independent"
            independent.mkdir()
            (independent / ".git").touch()
            monkeypatch.chdir(independent)
            assert cli.main(["status"]) == 1
            assert "No TinyRig project found here" in capsys.readouterr().err
            for child, _, _ in projects.values():
                monkeypatch.chdir(child)
                assert await command(["stop"]) == {"stopping": True}
            await asyncio.wait_for(asyncio.gather(*services), 3)
        finally:
            for service in services:
                service.cancel()
            await asyncio.gather(*services, return_exceptions=True)

    asyncio.run(verify())


def test_prompt_displays_ordered_layers_and_exact_base(capsys):
    offline = ["--factory", str(FACTORY), "--project", str(PROJECT)]
    profile = config.load(FACTORY, PROJECT)
    assert cli.main(["prompt", "strategist", *offline]) == 0
    human = capsys.readouterr().out
    assert human.index("factory.templates.strategist.base_prompt") < human.index("tinyrig.routing_protocol")
    assert "Context added at runtime" in human

    assert cli.main(["prompt", "strategist", "--format", "raw", *offline]) == 0
    assert capsys.readouterr().out == profile.seats["strategist"].prompt
    assert cli.main(["prompt", "--format", "json", *offline]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert [entry["seat"] for entry in catalog] == list(profile.seats)


def test_task_log_csv_preserves_structured_details(tmp_path, monkeypatch, capsys):
    import csv
    from io import StringIO

    event = {"event_id": 7, "task_id": "T001", "objective_id": "O001", "timestamp": 10,
             "actor": "encoder", "action": "stall", "details": {"reason": "Need input, then retry\n"}}

    def request(state, op, args):
        assert (state, op, args) == (tmp_path, "task.log", {"id": "T001"})
        return [event]

    monkeypatch.setattr(cli, "request", request)
    assert cli.main(["--state-dir", str(tmp_path), "task", "log", "T001", "--format", "csv"]) == 0
    row, = csv.DictReader(StringIO(capsys.readouterr().out))
    assert row["event_id"] == "7"
    assert json.loads(row["details"]) == event["details"]
