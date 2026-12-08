import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest

from test_engine_workflow import FakeCodex
from tinyrig import bench, codex, config, files, usb
from tinyrig.engine import Engine


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def bench_project(tmp_path):
    repo = tmp_path / "device"
    shutil.copytree(ROOT / "examples/two-modules", repo)
    for path in ("firmware", "hardware", "bench-evidence"):
        (repo / path).mkdir()
    project = repo / "project.toml"
    project.write_text(project.read_text() + """
[seats.hardware_testing]
template = "hardware_testing"
bench_path = "hardware"
evidence_path = "bench-evidence"
""")
    return config.load(ROOT / "factory.toml", project)


def test_architect_can_find_and_read_docs_anywhere_without_a_shell(bench_project, tmp_path):
    project = bench_project
    architect = project.seats["architect"]
    repo = project.repository
    for path in ("README.md", "firmware/modules.md", "hardware/bench.md"):
        (repo / path).write_text(path)
        assert files.read_file(project, architect, path)["content"] == path
    (repo / ".codex").mkdir()
    (repo / ".codex/private").touch()
    (repo / "linked.md").symlink_to(tmp_path / "outside")
    entries = files.list_directory(project, architect, ".")["entries"]
    assert {"README.md", "firmware/", "hardware/"} <= set(entries)
    assert not {".codex/", "project.toml", "linked.md"} & set(entries)
    for path in (".codex/private", "project.toml", "linked.md"):
        with pytest.raises(ValueError):
            files.read_file(project, architect, path)
    assert architect.write == (repo / "interfaces",)
    assert not architect.shell
    assert str(repo) not in codex._filesystem(tmp_path / "seats", architect, writable=True)


def test_host_command_is_scoped_to_its_seat_and_started_task(bench_project, tmp_path, monkeypatch):
    command = [sys.executable, "-c", "import os; print(os.getenv('SECRET', 'bench ok'))"]
    read_command = [
        sys.executable, "-c", "import sys; print(open(sys.argv[1].removeprefix('input:')).read())",
        "input:{shared_file}",
    ]
    registry = tmp_path / "bench.toml"
    review = tmp_path / "recipe.txt"
    review.write_text("Read the fixture without programming it.")
    registry.write_text(
        "[commands.preflight]\ndescription = 'Probe check'\nargv = " + json.dumps(command)
        + "\nreview = " + json.dumps([str(review)])
        + "\n[commands.program]\ndescription = 'Program target'\ntask = 'T999'\nargv = " + json.dumps(command)
        + "\n[commands.file-check]\ndescription = 'Read the shared fixture'\nargv = " + json.dumps(read_command)
        + "\n[usb.target]\npath = '3-1.2'\nbaud = 115200"
    )
    registry.chmod(0o600)
    monkeypatch.setenv("SECRET", "must not pass through")
    share = tmp_path / "shared/builder"
    share.mkdir(parents=True)
    (share / "fixture.txt").write_text("builder output")
    (share / "outside.txt").symlink_to(registry)

    async def workflow():
        engine = Engine(bench_project, tmp_path / "project.db", now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            await engine.dispatch("message.send", {"recipient": "architect", "body": "Check tool boundaries."})
            objective = await engine.dispatch("objective.create", {"body": "Check the probe."})
            task = await engine.dispatch("task.create", {
                "objective": objective["id"], "title": "Check probe", "description": "Use the fixture",
                "criteria": "Return the probe result",
            })
            task_id = task["id"]
            await engine.dispatch("task.assign", {"id": task_id, "seat": "hardware_testing"})
            await engine.step()
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("architect", "bench.run", id=task_id, name="preflight")
            assert (await native.call("hardware_testing", "bench.list"))[0]["name"] == "preflight"
            inspected = await native.call("hardware_testing", "bench.inspect", name="preflight")
            assert tuple(inspected["argv"]) == tuple(command)
            assert inspected["sources"][str(review)] == review.read_text()
            with pytest.raises(ValueError, match="started task"):
                await native.call("hardware_testing", "bench.run", id=task_id, name="preflight")
            await native.call("hardware_testing", "task.start", id=task_id)
            with pytest.raises(ValueError, match="unexpected"):
                await native.call("hardware_testing", "bench.run", id=task_id, name="preflight", argv=[])
            with pytest.raises(ValueError, match="Unknown"):
                await native.call("hardware_testing", "bench.run", id=task_id, name="missing")
            with pytest.raises(ValueError, match="registered for T999"):
                await native.call("hardware_testing", "bench.run", id=task_id, name="program")
            result = await native.call("hardware_testing", "bench.run", id=task_id, name="preflight")
            assert result == {"exit_code": 0, "output": "bench ok\n", "timed_out": False, "truncated": False}
            entries = await native.call("hardware_testing", "bench.list")
            assert next(item for item in entries if item["name"] == "file-check")["accepts_shared_file"]
            with pytest.raises(ValueError, match="requires"):
                await native.call("hardware_testing", "bench.run", id=task_id, name="file-check")
            with pytest.raises(ValueError, match="does not accept"):
                await native.call("hardware_testing", "bench.run", id=task_id, name="preflight",
                                  shared_file="builder/fixture.txt")
            with pytest.raises(ValueError, match="relative"):
                await native.call("hardware_testing", "bench.run", id=task_id, name="file-check",
                                  shared_file="builder/../../bench.toml")
            with pytest.raises(OSError):
                await native.call("hardware_testing", "bench.run", id=task_id, name="file-check",
                                  shared_file="builder/outside.txt")
            result = await native.call("hardware_testing", "bench.run", id=task_id, name="file-check",
                                       shared_file="builder/fixture.txt")
            assert result["exit_code"] == 0 and result["output"] == "builder output\n"
            task = await engine.dispatch("task.show", {"id": task_id})
            assert [event["action"] for event in task["history"][-2:]] == ["bench.run", "bench.result"]
            assert task["history"][-1]["details"]["shared_file"] == "builder/fixture.txt"
        finally:
            await engine.close()

    asyncio.run(workflow())


def test_private_registry_and_command_timeout(bench_project, tmp_path):
    registry = tmp_path / "bench.toml"
    registry.write_text("[commands.wait]\ndescription = 'A slow check'\nargv = " + json.dumps([
        sys.executable, "-c", "import time; print('started', flush=True); time.sleep(10)",
    ]) + "\ntimeout = 1")
    registry.chmod(0o644)
    with pytest.raises(ValueError, match="private regular file"):
        bench.load(tmp_path, bench_project.repository)
    registry.chmod(0o600)
    command = bench.load(tmp_path, bench_project.repository).commands["wait"]
    result = asyncio.run(bench.run(command, tmp_path))
    assert result["timed_out"] and result["exit_code"] != 0
    assert result["output"] == "started\n"


def test_serial_capture_follows_ports_and_correlates_command_output(tmp_path, monkeypatch):
    import os
    import pty
    import termios
    import tty

    async def workflow():
        port = usb.Port("3-1.2", 115200)
        first, first_tty = pty.openpty()
        second, second_tty = pty.openpty()
        os.set_blocking(first_tty, False)
        os.set_blocking(second_tty, False)
        tty.setraw(first_tty)
        tty.setraw(second_tty)
        endpoints = iter(((first_tty, "ttyACM0"), (second_tty, "ttyACM1")))
        connected = []

        def reconnect(_port):
            endpoint = next(endpoints, None)
            if endpoint:
                fd, name = endpoint
                connected.append(name)
                return fd, name, termios.tcgetattr(fd)
            return None

        monkeypatch.setattr(usb, "open_port", reconnect)
        command = bench.Command("Run a host process", (sys.executable, "-c", "print('host phase')"), 4)
        running = asyncio.create_task(bench.run(command, tmp_path, port=port))
        try:
            async with asyncio.timeout(2):
                while len(connected) < 1:
                    await asyncio.sleep(0.01)
                os.write(first, b"before reconnect\n")
                await asyncio.sleep(0.15)
                os.close(first)
                first = None
                while len(connected) < 2:
                    await asyncio.sleep(0.01)
                os.write(second, b"after reconnect\n")
            result = await running
            assert result["output"] == "host phase\n" and result["exit_code"] == 0
            assert result["output_events"][0]["at"] > 0
            events = result["serial"]["events"]
            assert [event["tty"] for event in events if event["event"] == "connected"] == connected
            assert "before reconnect" in "".join(event.get("text", "") for event in events)
            assert "after reconnect" in "".join(event.get("text", "") for event in events)
        finally:
            if first is not None:
                os.close(first)
            os.close(second)
            if not running.done():
                running.cancel()

    asyncio.run(workflow())


def test_usb_inventory_only_shows_ttys_on_the_configured_port(tmp_path, monkeypatch):
    root = tmp_path / "usb"
    tty_class = tmp_path / "tty"
    for port in ("3-1.2", "3-1.3"):
        device = root / port
        device.mkdir(parents=True)
        (device / "idVendor").write_text("1234\n")
        (device / "idProduct").write_text("abc0\n")
        (device / "interface").mkdir()
    for number, name in enumerate(("3-1.2", "3-1.3")):
        entry = tty_class / f"ttyACM{number}"
        entry.mkdir(parents=True)
        (entry / "device").symlink_to(root / name / "interface", target_is_directory=True)
    monkeypatch.setattr(usb, "SYSFS", root)
    monkeypatch.setattr(usb, "TTY_CLASS", tty_class)
    current = usb.inventory(usb.Port("3-1.2", 115200))
    assert current["vid_pid"] == "1234:abc0" and current["tty"] == ["ttyACM0"]
    assert usb.inventory(usb.Port("3-1.4", None))["vid_pid"] is None


def test_serial_dtr_is_asserted_at_port_open(tmp_path, monkeypatch):
    import os
    import pty
    import struct
    import termios

    master, slave = pty.openpty()
    try:
        device = os.fstat(slave).st_rdev
        tty_class = tmp_path / "ttyACM0"
        tty_class.mkdir()
        (tty_class / "dev").write_text(f"{os.major(device)}:{os.minor(device)}\n")
        requests = []
        with monkeypatch.context() as patches:
            patches.setattr(usb, "TTY_CLASS", tmp_path)
            patches.setattr(usb, "inventory", lambda _: {"tty": ["ttyACM0"]})
            patches.setattr(usb.os, "open", lambda *args: os.dup(slave))
            patches.setattr(usb.fcntl, "ioctl", lambda fd, op, request: requests.append((op, request)))
            for _ in range(2):
                usb.close_port(usb.open_port(usb.Port("3-1", 115200, assert_dtr=True)))
        assert requests == [(termios.TIOCMBIS, struct.pack("i", termios.TIOCM_DTR))] * 2
    finally:
        os.close(slave)
        os.close(master)
