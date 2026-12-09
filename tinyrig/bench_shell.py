"""Runs a seat command with the devices selected by the container launcher."""

import os
import re
from pathlib import Path

from . import usb_trace
from .bench import Command, run_process
from .config import integer
from .usb import HOTPLUG_SERIAL, USBFS

DEVICE_ENV = "TINYRIG_BENCH_DEVICES"
DEVICE_PATH = re.compile(r"/dev/(?:bus/usb/\d{3}/\d{3}|tty(?:ACM|USB)\d+|snd/seq)")
ALSA_DEVICES = Path("/dev/snd")
DEVICE_DIRECTORIES = (USBFS, HOTPLUG_SERIAL, ALSA_DEVICES)


def devices() -> tuple[Path, ...]:
    return tuple(
        path for path in map(Path, os.environ.get(DEVICE_ENV, "").split(":"))
        if (path in DEVICE_DIRECTORIES and path.is_dir())
        or (DEVICE_PATH.fullmatch(str(path)) and path.is_char_device())
    )


async def run(state: Path, seat: str, argv: list[str], timeout: int, trace_port: str | None = None) -> dict:
    selected = devices()
    if not selected:
        raise ValueError("No bench devices are mapped into this factory container")
    if not argv or not argv[0] or len(argv) > 40 or any("\0" in arg for arg in argv):
        raise ValueError("Supply a command and up to 39 arguments")
    timeout = integer(timeout, "device shell timeout", 1, 180)
    scratch = state / "environments" / seat / "scratch"
    shared = state / "shared"
    own = shared / seat
    toolchains = state / "toolchains"
    for path in (scratch, shared, own, toolchains):
        if not path.is_dir() or path.resolve() != path:
            raise ValueError("Bench workspace directories must exist without symbolic links")
    args = [
        "/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session",
        "--ro-bind", "/usr", "/usr", "--ro-bind", "/sys", "/sys",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--dev", "/dev", "--tmpfs", "/tmp",
        "--ro-bind", str(shared), str(shared), "--bind", str(own), str(own),
        "--ro-bind", str(toolchains), str(toolchains), "--bind", str(scratch), str(scratch),
        "--setenv", "HOME", str(scratch), "--setenv", "TMPDIR", str(scratch),
        "--setenv", "TINYRIG_SHARED", str(shared), "--setenv", "TINYRIG_TOOLCHAINS", str(toolchains),
        "--chdir", str(scratch),
    ]
    for path in ("/etc/ld.so.cache", "/etc/asound.conf", "/opt/tinyrig/venv"):
        if Path(path).exists():
            args.extend(("--ro-bind", path, path))
    for device in selected:
        args.extend(("--dev-bind", str(device), str(device)))
    args.extend(("--", *argv))
    command = Command("Run an assigned bench command", tuple(args), timeout)
    if trace_port is not None:
        return await usb_trace.around(state, seat, trace_port, lambda: run_process(command, state, None))
    return await run_process(command, state, None)
