"""Prepare and run an opted-in project in a rootless Podman container."""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import tomllib
from importlib.metadata import requires
from pathlib import Path

from . import config, gitops, server, usb
from .bench_shell import ALSA_DEVICES, DEVICE_DIRECTORIES, DEVICE_ENV
from .usb_trace import TRACE_ENV
from .container_packages import APT_INSTALL, PACKAGE_RECEIPT, package_names

DEFAULTS = '''\
base_image = "docker.io/library/debian:bookworm-slim"
codex_version = "0.174.0"
packages = []

# Allow ALSA MIDI clients to use the host sequencer.
# midi_sequencer = true
# usb_hotplug = "/dev/tinyrig/my-factory"

# Select only the USB ports this factory should see. List each allowed USB ID.
# [usb.target]
# path = "3-1"
# ids = ["2e8a:0003"]
# serial = true
# sound = true  # ALSA RawMIDI and PCM for this port (requires USB hotplug).
# trace = true  # Filtered USB packet capture (requires hotplug and tcpdump).
'''
CONTAINER_STATE = "/var/lib/tinyrig"
MIDI_SEQUENCER = ALSA_DEVICES / "seq"
MANAGED_PACKAGES = "managed-packages.json"


def load_settings(state: Path, *, prepare: bool) -> dict:
    path = state / "container.toml"
    if prepare and not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(DEFAULTS)
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(f"{path} must be a private regular file owned by the operator")
        return config.table(tomllib.load(stream), str(path), {
            "base_image", "codex_version", "packages", "keep_groups", "runtime", "usb", "midi_sequencer", "usb_hotplug",
        })


def selected_usb(settings: dict) -> list[Path]:
    devices = []
    for name, spec in config.table(settings.get("usb", {}), "container USB devices").items():
        label = f"container USB device {name}"
        spec = config.table(spec, label, {"path", "ids", "serial", "sound", "trace"})
        path = config.string(spec.get("path"), f"{label}.path")
        if re.fullmatch(r"[1-9]\d*-[1-9]\d*(?:\.[1-9]\d*)*", path) is None:
            raise ValueError(f"{label}: use a Linux physical USB path such as 3-1.2")
        ids = config.strings(spec.get("ids"), f"{label}.ids")
        if ids != ["*"] and (not ids or any(
            re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", identity) is None for identity in ids
        )):
            raise ValueError(f'{label}: list lowercase USB IDs such as 2e8a:0003 or use ["*"] for any ID on this port')
        for interface in ("sound", "trace"):
            if config.boolean(spec.get(interface, False), f"{label}.{interface}"):
                raise ValueError(f"{label}: {interface} requires USB hotplug")
        port = usb.Port(path, None, ids=tuple(ids))
        devices.append(usb.device_node(name, port))
        if config.boolean(spec.get("serial", False), f"{label}.serial"):
            devices.extend(usb.serial_device_nodes(port))
    return list(dict.fromkeys(devices))


def hotplug_mounts(settings: dict) -> list[tuple[Path, Path]]:
    value = settings.get("usb_hotplug")
    if value is None:
        return []
    root = Path(config.string(value, "container usb_hotplug"))
    if root.parent != Path("/dev/tinyrig") or config.NAME.fullmatch(root.name) is None:
        raise ValueError("Use a prepared USB hotplug directory directly under /dev/tinyrig")
    ports = config.table(settings.get("usb", {}), "container USB devices")
    sound_enabled = [
        config.boolean(config.table(spec, f"USB port {name}").get("sound", False), f"USB port {name}.sound")
        for name, spec in ports.items()
    ]
    sources = (root / "usb", root / "serial")
    if any(sound_enabled):
        sources += (root / "sound",)
    for path in (root.parent, root, *sources):
        if (not path.is_dir() or path.is_symlink() or path.stat().st_uid != 0
                or path.stat().st_mode & 0o022):
            raise ValueError(f"{path} must be a root-owned USB hotplug directory")
    return list(zip(sources, DEVICE_DIRECTORIES[:len(sources)], strict=True))


def trace_mounts(settings: dict) -> tuple[dict[str, str], list[str]]:
    ports = config.table(settings.get("usb", {}), "container USB devices")
    selected = {}
    for name, spec in ports.items():
        spec = config.table(spec, f"USB port {name}")
        if config.boolean(spec.get("trace", False), f"USB port {name}.trace"):
            path = config.string(spec.get("path"), f"USB port {name}.path")
            if re.fullmatch(r"[1-9]\d*-[1-9]\d*(?:\.[1-9]\d*)*", path) is None:
                raise ValueError(f"USB port {name}: use a Linux physical USB path")
            selected[name] = path
    mounts = []
    if selected:
        root = Path(settings["usb_hotplug"]) / "monitor"
        if not root.is_dir() or root.is_symlink() or root.stat().st_uid != 0 or root.stat().st_mode & 0o022:
            raise ValueError(f"{root} must be a root-owned USB monitor directory")
        for bus in sorted({path.split("-")[0] for path in selected.values()}):
            monitor = root / f"usbmon{bus}"
            if not monitor.is_char_device() or monitor.is_symlink():
                raise ValueError(f"Run USB hotplug setup to prepare {monitor}")
            mounts.append(f"--device={monitor}:/dev/{monitor.name}:r")
    return selected, mounts


def image_name(state: Path) -> str:
    return "tinyrig-factory-" + hashlib.sha256(os.fsencode(state)).hexdigest()[:16]


def podman(settings: dict) -> list[str]:
    executable = shutil.which("podman")
    if os.geteuid() == 0 or executable is None:
        raise ValueError("Run this command as an unprivileged user with Podman installed")
    runtime = settings.get("runtime")
    if runtime is None:
        return [executable]
    return [executable, f"--runtime={config.string(runtime, 'container runtime')}"]


def run_podman(args: list[str]) -> None:
    result = subprocess.run(args, check=False)
    if result.returncode:
        raise ValueError(f"Podman exited with status {result.returncode}")


def prepare(settings: dict, state: Path, codex_bin: Path | None, auth_file: Path | None) -> None:
    base = config.string(settings.get("base_image", "docker.io/library/debian:bookworm-slim"), "base image")
    version = config.string(settings.get("codex_version", "0.174.0"), "Codex version")
    packages = package_names(settings.get("packages", []))
    if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_:@-]*", base) is None:
        raise ValueError("Use a valid Debian-compatible base image reference")
    if re.fullmatch(r"\d+\.\d+\.\d+", version) is None:
        raise ValueError("Use a Codex release version such as 0.174.0")
    dependencies = [item for item in requires("tinyrig") or () if "; extra" not in item]
    with tempfile.TemporaryDirectory(prefix="tinyrig-factory-build-") as temporary:
        context = Path(temporary)
        shutil.copytree(Path(__file__).parent, context / "tinyrig", ignore=shutil.ignore_patterns("__pycache__"))
        (context / "requirements.txt").write_text("\n".join(dependencies) + "\n")
        entry = context / "tiny-entry"
        entry.write_text('#!/bin/sh\nexec /opt/tinyrig/venv/bin/python -m tinyrig.cli "$@"\n')
        entry.chmod(0o755)
        install = ["bubblewrap", "ca-certificates", "git", "python3-venv", *packages]
        if codex_bin is None:
            install.extend(("nodejs", "npm"))
            codex_setup = f"RUN npm install -g @openai/codex@{version}"
        else:
            binary = codex_bin.resolve()
            host = binary.with_name("codex-code-mode-host")
            if not host.is_file():
                raise ValueError(f"Use a standalone Codex distribution with its companion binary at {host}")
            for source, name in ((binary, "codex"), (host, host.name)):
                shutil.copyfile(source, context / name)
                (context / name).chmod(0o755)
            codex_setup = "COPY codex codex-code-mode-host /usr/local/bin/"
        (context / "Containerfile").write_text(f'''\
FROM {base}
USER root
RUN apt-get update -qq && apt-get install -y --no-install-recommends {' '.join(install)} && rm -rf /var/lib/apt/lists/*
{codex_setup}
RUN codex --version
COPY requirements.txt /tmp/requirements.txt
RUN /usr/bin/python3 -m venv /opt/tinyrig/venv && /opt/tinyrig/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt
COPY tinyrig /opt/tinyrig/tinyrig
COPY tiny-entry /usr/local/bin/tinyrig
ENV PYTHONPATH=/opt/tinyrig
''')
        image = f"localhost/{image_name(state)}"
        run_podman([*podman(settings), "build", "--pull=missing", "--tag", f"{image}:base", temporary])
        saved = state / MANAGED_PACKAGES
        managed = package_names(json.loads(saved.read_text())) if saved.is_file() else []
        build_packages(settings, image, managed, image)
    if auth_file is not None:
        home = state / "codex"
        home.mkdir(mode=0o700, exist_ok=True)
        if home.is_symlink():
            raise ValueError(f"Codex state directory must not be a symlink: {home}")
        with auth_file.open("rb") as source:
            fd = os.open(home / "auth.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as target:
                shutil.copyfileobj(source, target)
    print(f"Container settings are in {state / 'container.toml'}")


def build_packages(settings: dict, image: str, packages: list[str], output: str) -> None:
    packages = package_names(packages)
    if not packages:
        run_podman([*podman(settings), "tag", f"{image}:base", output])
        return
    names = " ".join(packages)
    with tempfile.TemporaryDirectory(prefix="tinyrig-packages-") as directory:
        (Path(directory) / "Containerfile").write_text(
            f"FROM {image}:base\n"
            f"RUN apt-get update -qq && {APT_INSTALL} {names} "
            "&& dpkg-query -W -f='${binary:Package}\\t${Version}\\t${db:Status-Status}\\n' "
            f"-- {names} > {PACKAGE_RECEIPT} "
            "&& rm -rf /var/lib/apt/lists/*\n"
        )
        run_podman([*podman(settings), "build", "--pull=never", "--tag", output, directory])


def start(settings: dict, state: Path, project: config.Project, port: int, *, manage_packages: bool = False) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("Inbox port must be between 1 and 65535")
    for path in (project.project_path, project.factory_path):
        if not path.is_relative_to(project.repository):
            raise ValueError("Keep the factory and project TOML files inside the mounted project repository")
    if (project.repository / ".git").exists():
        gitops.check_container_checkout(project.repository)
    hotplug = hotplug_mounts(settings)
    devices = [] if hotplug else selected_usb(settings)
    midi_sequencer = config.boolean(settings.get("midi_sequencer", False), "container midi_sequencer")
    if midi_sequencer and all(destination != ALSA_DEVICES for _, destination in hotplug):
        if not MIDI_SEQUENCER.is_char_device() or not os.access(MIDI_SEQUENCER, os.R_OK | os.W_OK):
            raise ValueError(f"The service account needs read and write access to {MIDI_SEQUENCER} for ALSA MIDI")
        devices.append(MIDI_SEQUENCER)
    name = image_name(state)
    args = [*podman(settings), "run", "--detach", "--rm", "--pull=never", f"--name={name}",
            "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--userns=keep-id",
            f"--user={os.getuid()}:{os.getgid()}",
            f"--volume={project.repository}:{project.repository}:rw", f"--volume={state}:{CONTAINER_STATE}:rw",
            f"--workdir={project.repository}", f"--env=HOME={CONTAINER_STATE}",
            f"--env=TINYRIG_STATE_DIR={CONTAINER_STATE}"]
    if manage_packages:
        args.append("--env=TINYRIG_MANAGE_PACKAGES=1")
    if config.boolean(settings.get("keep_groups", False), "container keep_groups"):
        args.append("--group-add=keep-groups")
    if os.environ.get("TINYRIG_INBOX_PASSWORD"):
        args.extend((f"--publish=127.0.0.1:{port}:8765", "--env=TINYRIG_INBOX_PASSWORD", "--env=TINYRIG_INBOX_USERNAME"))
    for source, destination in hotplug:
        args.append(f"--volume={source}:{destination}:ro,dev,noexec")
    if hotplug:
        trace_ports, monitors = trace_mounts(settings)
        if trace_ports:
            args.extend((f"--env={TRACE_ENV}={json.dumps(trace_ports)}", *monitors))
    for device in devices:
        args.append(f"--device={device}:{device}:rw")
    visible_devices = [*devices, *(destination for _, destination in hotplug)]
    if visible_devices:
        args.append(f"--env={DEVICE_ENV}={':'.join(map(str, visible_devices))}")
    run_podman([*args, "--entrypoint=/usr/local/bin/tinyrig", f"localhost/{name}", "start",
                "--inbox-host", "0.0.0.0", "--factory", str(project.factory_path), "--project", str(project.project_path)])
    for _ in range(50):
        if (state / server.SOCKET_NAME).is_socket():
            print(f"Factory container {name} ready. Use tinyrig status in this project folder.")
            return
        time.sleep(0.2)
    raise ValueError(f"Factory control socket did not appear. Check podman logs {name}")


def wait_removed(command: list[str], name: str) -> None:
    for _ in range(120):
        if subprocess.run([*command, "container", "exists", name], check=False).returncode == 1:
            return
        time.sleep(0.25)
    raise ValueError("The previous factory container did not exit")


def supervise(settings: dict, state: Path, project: config.Project, port: int) -> None:
    from .cli import request

    command = podman(settings)
    name = image_name(state)
    image = f"localhost/{name}"
    base = subprocess.run([*command, "image", "exists", f"{image}:base"], check=False)
    if base.returncode:
        raise ValueError("Run container prepare before starting managed packages")
    start(settings, state, project, port, manage_packages=True)
    while (state / server.SOCKET_NAME).is_socket():
        pending = request(state, "environment.packages.status", {})["request"]
        if not pending or pending["state"] != "queued":
            time.sleep(2)
            continue
        candidate = f"{image}:candidate"
        previous = subprocess.check_output([*command, "image", "inspect", "--format", "{{.Id}}", image], text=True).strip()
        try:
            build_packages(settings, image, pending["packages"], candidate)
        except ValueError as exc:
            request(state, "container.packages.finish", {"error": str(exc)})
            continue
        while not request(state, "container.packages.drain", {})["ready"]:
            time.sleep(1)
        request(state, server.SHUTDOWN, {})
        wait_removed(command, name)
        try:
            run_podman([*command, "tag", candidate, image])
            start(settings, state, project, port, manage_packages=True)
        except ValueError as exc:
            run_podman([*command, "stop", "--ignore", name])
            wait_removed(command, name)
            run_podman([*command, "tag", previous, image])
            start(settings, state, project, port, manage_packages=True)
            request(state, "container.packages.finish", {"error": str(exc)})
            continue
        with tempfile.NamedTemporaryFile(mode="w", dir=state, delete=False) as manifest:
            json.dump(pending["packages"], manifest)
        os.replace(manifest.name, state / MANAGED_PACKAGES)
        request(state, "container.packages.finish", {})


def handle(options) -> None:
    preparing = options.operation == "container.prepare"
    if preparing and options.clone:
        source, directory = options.clone
        checkout = Path(directory).expanduser().resolve()
        gitops.clone(source, checkout)
        project_path = checkout / options.project if options.project else config.discover_project(checkout)
        if project_path is None:
            raise ValueError(f"Cloned to {checkout}. Add project.toml and factory.toml there, then run container prepare from that folder.")
        project = config.load_project(checkout / options.factory if options.factory else None, project_path)
        if project.repository != checkout:
            raise ValueError("The cloned TinyRig project must use the new checkout as its repository root")
        print(f"Project checkout: {checkout}")
    else:
        project = config.load_project(options.factory, options.project)
    if preparing and options.init_git:
        gitops.init_checkout(project.repository)
    state = server.state_directory(options.state_dir, project=project.project_path)
    server.prepare_state(state, project.repository)
    settings = load_settings(state, prepare=preparing)
    if preparing:
        prepare(settings, state, options.codex_bin, options.auth_file)
    else:
        with server.service_lock(state):
            server._remove_stale_socket(state / server.SOCKET_NAME)
        if options.manage_packages:
            supervise(settings, state, project, options.inbox_port)
        else:
            start(settings, state, project, options.inbox_port)
