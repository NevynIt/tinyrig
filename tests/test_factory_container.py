import os
import runpy
import shutil
from pathlib import Path

import pytest

from tinyrig import cli, config, factory_container, gitops, server, usb
from tinyrig.container_packages import package_names


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("value", [["--option"], ["https://example.test/a.deb"], ["tree;pwd"], ["tree=1"], ["tree-"], "tree"])
def test_managed_packages_only_accept_repository_package_names(value):
    with pytest.raises(ValueError, match="Debian package names"):
        package_names(value)


def test_managed_package_layer_replaces_previous_layer(tmp_path, monkeypatch):
    monkeypatch.setattr(factory_container, "podman", lambda _: ["podman"])
    calls = []

    def run(args):
        if args[1] == "build":
            calls.append((Path(args[-1]) / "Containerfile").read_text())
        else:
            calls.append(args)

    monkeypatch.setattr(factory_container, "run_podman", run)
    factory_container.build_packages({}, "localhost/fixture", ["tree", "tree"], "candidate")
    factory_container.build_packages({}, "localhost/fixture", [], "candidate")
    assert calls[0].startswith("FROM localhost/fixture:base\n")
    assert "install -y --no-install-recommends tree &&" in calls[0]
    assert "dpkg-query -W" in calls[0]
    assert "-- tree > /opt/tinyrig/managed-packages.tsv" in calls[0]
    assert calls[1] == ["podman", "tag", "localhost/fixture:base", "candidate"]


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


@pytest.mark.parametrize("midi_sequencer,hotplug,sound", [
    (False, False, False), (True, False, False), (True, True, False), (True, True, True),
])
def test_factory_container_launch_mounts_only_project_state_and_selected_devices(
    tmp_path, monkeypatch, midi_sequencer, hotplug, sound,
):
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
    if hotplug:
        mounts = [
            (Path("/dev/tinyrig/fixture/usb"), Path("/dev/bus/usb")),
            (Path("/dev/tinyrig/fixture/serial"), Path("/dev/bench-serial")),
        ]
        if sound:
            mounts.append((Path("/dev/tinyrig/fixture/sound"), Path("/dev/snd")))
            monkeypatch.setattr(factory_container, "trace_mounts", lambda _: (
                {"target": "3-1"}, ["--device=/dev/tinyrig/fixture/monitor/usbmon3:/dev/usbmon3:r"],
            ))
        monkeypatch.setattr(factory_container, "hotplug_mounts", lambda _: mounts)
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
    assert devices == ([] if hotplug else [("target", "3-1", ("2e8a:0003",))])
    volumes = {
        f"--volume={repo}:{repo}:rw", f"--volume={state}:/var/lib/tinyrig:rw",
    }
    device_args = []
    expected_nodes = []
    if hotplug:
        volumes.update({
            "--volume=/dev/tinyrig/fixture/usb:/dev/bus/usb:ro,dev,noexec",
            "--volume=/dev/tinyrig/fixture/serial:/dev/bench-serial:ro,dev,noexec",
        })
    else:
        device_args.append("--device=/dev/bus/usb/003/012:/dev/bus/usb/003/012:rw")
        expected_nodes.append("/dev/bus/usb/003/012")
    if midi_sequencer and not sound:
        device_args.append("--device=/dev/null:/dev/null:rw")
        expected_nodes.append("/dev/null")
    if hotplug:
        expected_nodes.extend(("/dev/bus/usb", "/dev/bench-serial"))
    if sound:
        volumes.add("--volume=/dev/tinyrig/fixture/sound:/dev/snd:ro,dev,noexec")
        expected_nodes.append("/dev/snd")
        device_args.append("--device=/dev/tinyrig/fixture/monitor/usbmon3:/dev/usbmon3:r")
        assert '--env=TINYRIG_BENCH_TRACE_PORTS={"target": "3-1"}' in launches
    assert {arg for arg in launches if arg.startswith("--volume=")} == volumes
    assert [arg for arg in launches if arg.startswith("--device=")] == device_args
    assert f"--env=TINYRIG_BENCH_DEVICES={':'.join(expected_nodes)}" in launches
    assert "--publish=127.0.0.1:9876:8765" in launches
    assert "test-inbox-password" not in launches
    assert {"--read-only", "--cap-drop=ALL", f"--user={os.getuid()}:{os.getgid()}"} <= set(launches)


def test_hotplug_audio_projects_only_selected_card_endpoints(tmp_path):
    helper = runpy.run_path(str(ROOT / "scripts" / "tinyrig-usb-hotplug"))
    sysfs = tmp_path / "class" / "sound"
    sysfs.mkdir(parents=True)
    target = tmp_path / "devices" / "3-1"
    card = target / "3-1:1.2" / "sound" / "card2"
    nodes = {
        "controlC2": card,
        "midiC2D0": card,
        "pcmC2D0p": card,
        "pcmC2D0c": card,
        "pcmC3D0p": target / "3-1.1" / "3-1.1:1.0" / "sound" / "card3",
        "controlC0": tmp_path / "devices" / "host" / "card0",
        "seq": card,
    }
    for minor, (name, parent) in enumerate(nodes.items()):
        node = parent / name
        node.mkdir(parents=True)
        (node / "dev").write_text(f"116:{minor}\n")
        (sysfs / name).symlink_to(node)
    exposed = dict(helper["endpoints"](sysfs, helper["SOUND_NODE"], target, Path("/dev/snd")))
    assert exposed == {Path("/dev/snd") / name: f"116:{i}" for i, name in enumerate(tuple(nodes)[:4])}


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
        if args[1] == "tag":
            return
        context = Path(args[-1])
        contexts.append((context.joinpath("codex").read_bytes(), context.joinpath(tool_host.name).read_bytes()))
        assert "COPY codex codex-code-mode-host /usr/local/bin/" in (context / "Containerfile").read_text()

    monkeypatch.setattr(factory_container, "run_podman", build)
    factory_container.prepare({}, tmp_path, codex, None)
    assert contexts == [(b"CLI", b"tool host")]
