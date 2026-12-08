import os
import shutil
from pathlib import Path

import pytest

from tinyrig import cli, config, factory_container, gitops, server, usb


ROOT = Path(__file__).resolve().parents[1]


def test_factory_container_can_initialize_and_clone_git(tmp_path, monkeypatch):
    source = tmp_path / "source"
    shutil.copytree(ROOT / "examples/two-modules", source)
    shutil.copyfile(ROOT / "factory.toml", source / "factory.toml")
    monkeypatch.chdir(source)
    prepared = []
    monkeypatch.setattr(factory_container, "prepare", lambda settings, state, *_: prepared.append(state))
    assert cli.main(["container", "prepare", "--init-git", "--state-dir", str(tmp_path / "source-state")]) == 0
    assert gitops.status(source, ["."])["branch"] == "main"
    gitops._git(source, "add", ".")
    gitops._git(source, "commit", "--no-gpg-sign", "-m", "Initial project")

    checkout = tmp_path / "checkout"
    assert cli.main(["container", "prepare", "--clone", str(source), str(checkout),
                     "--state-dir", str(tmp_path / "checkout-state")]) == 0
    gitops.check_container_checkout(checkout)
    assert gitops.current(checkout) == gitops.current(source)
    assert prepared == [tmp_path / "source-state", tmp_path / "checkout-state"]

    linked = tmp_path / "linked"
    gitops._git(source, "worktree", "add", "--detach", str(linked))
    with pytest.raises(ValueError, match="standalone clone"):
        gitops.check_container_checkout(linked)


@pytest.mark.parametrize("midi_sequencer", [False, True])
def test_factory_container_launch_mounts_only_project_state_and_selected_devices(tmp_path, monkeypatch, midi_sequencer):
    repo = tmp_path / "project"
    shutil.copytree(ROOT / "examples/two-modules", repo)
    shutil.copyfile(ROOT / "factory.toml", repo / "factory.toml")
    project = config.load(repo / "factory.toml", repo / "project.toml")
    state = tmp_path / "state"
    server.prepare_state(state, repo)
    settings = factory_container.load_settings(state, prepare=True)
    assert (state / "container.toml").stat().st_mode & 0o777 == 0o600
    settings["usb"] = {"target": {"path": "3-1", "ids": ["2e8a:0003"]}}
    settings["midi_sequencer"] = midi_sequencer
    monkeypatch.setattr(factory_container, "MIDI_SEQUENCER", Path("/dev/null"))
    devices = []

    def resolve_device(name, port):
        devices.append((name, port.path, port.ids))
        return Path("/dev/bus/usb/003/012")

    monkeypatch.setattr(usb, "device_node", resolve_device)
    monkeypatch.setattr(factory_container, "podman", lambda _: ["podman"])
    launches = []

    def launch(args):
        import socket

        launches.extend(args)
        with socket.socket(socket.AF_UNIX) as control:
            control.bind(str(state / server.SOCKET_NAME))

    monkeypatch.setattr(factory_container, "run_podman", launch)
    monkeypatch.setenv("TINYRIG_INBOX_PASSWORD", "test-inbox-password")
    factory_container.start(settings, state, project, 9876)
    assert devices == [("target", "3-1", ("2e8a:0003",))]
    assert {arg for arg in launches if arg.startswith("--volume=")} == {
        f"--volume={repo}:{repo}:rw", f"--volume={state}:/var/lib/tinyrig:rw",
    }
    device_args = [
        "--device=/dev/bus/usb/003/012:/dev/bus/usb/003/012:rw",
    ]
    if midi_sequencer:
        device_args.append("--device=/dev/null:/dev/null:rw")
    assert [arg for arg in launches if arg.startswith("--device=")] == device_args
    assert "--publish=127.0.0.1:9876:8765" in launches
    assert "test-inbox-password" not in launches
    assert {"--read-only", "--cap-drop=ALL", f"--user={os.getuid()}:{os.getgid()}"} <= set(launches)


def test_factory_container_device_selection_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(usb, "SYSFS", tmp_path)
    settings = {"usb": {"probe": {"path": "3-2", "ids": ["2e8a:000c"]}}}
    with pytest.raises(ValueError, match="no available device at 3-2"):
        factory_container.selected_usb(settings)
    port = tmp_path / "3-2"
    port.mkdir()
    for field, value in (("idVendor", "2e8a"), ("idProduct", "0003"), ("busnum", "3"),
                         ("devnum", "12"), ("dev", "189:267")):
        (port / field).write_text(value)
    with pytest.raises(ValueError, match="unexpected device 2e8a:0003"):
        factory_container.selected_usb(settings)


def test_factory_container_packages_the_standalone_codex_tool_host(tmp_path, monkeypatch):
    codex = tmp_path / "codex"
    tool_host = codex.with_name("codex-code-mode-host")
    codex.write_bytes(b"CLI")
    tool_host.write_bytes(b"tool host")
    monkeypatch.setattr(factory_container, "podman", lambda _: ["podman"])
    monkeypatch.setattr(factory_container, "requires", lambda _: [])
    contexts = []

    def build(args):
        context = Path(args[-1])
        contexts.append((context.joinpath("codex").read_bytes(), context.joinpath(tool_host.name).read_bytes()))
        assert "COPY codex codex-code-mode-host /usr/local/bin/" in (context / "Containerfile").read_text()

    monkeypatch.setattr(factory_container, "run_podman", build)
    factory_container.prepare({}, tmp_path, codex, None)
    assert contexts == [(b"CLI", b"tool host")]
