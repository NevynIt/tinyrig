"""Operator-registered bench commands run with the local service account."""

import asyncio
import os
import re
import signal
import stat
import termios
import time
import tomllib
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path

from . import files, usb
from .config import NAME, boolean, integer, string, strings, table

OUTPUT_LIMIT = 32 * 1024
SHARED_FILE = "{shared_file}"


@dataclass(frozen=True)
class Command:
    description: str
    argv: tuple[str, ...]
    timeout: int
    task: str | None = None
    review: tuple[Path, ...] | None = None

    @property
    def accepts_shared_file(self) -> bool:
        return any(SHARED_FILE in argument for argument in self.argv[1:])


@dataclass(frozen=True)
class Registry:
    commands: dict[str, Command]
    ports: dict[str, usb.Port]


def load(state: Path, repository: Path) -> Registry:
    path = state / "bench.toml"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return Registry({}, {})
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(f"{path} must be a private regular file owned by the operator")
        definition = table(tomllib.load(stream), str(path), {"commands", "usb"})
    commands = {}
    for name, spec in table(definition.get("commands", {}), "bench commands").items():
        label = f"bench command {name}"
        if NAME.fullmatch(name) is None:
            raise ValueError(f"{label}: use lowercase letters, digits, underscores or hyphens")
        spec = table(spec, label, {"description", "argv", "timeout", "task", "review"})
        argv = spec.get("argv")
        if (not isinstance(argv, list) or not argv
                or any(not isinstance(arg, str) or "\0" in arg for arg in argv)):
            raise ValueError(f"{label}: argv must be a nonempty array of strings")
        executable = Path(argv[0])
        if (not executable.is_absolute() or executable.resolve().is_relative_to(repository)
                or not executable.is_file() or not os.access(executable, os.X_OK)):
            raise ValueError(f"{label}: use an absolute executable outside the project repository")
        task = spec.get("task")
        if task is not None and (not isinstance(task, str) or re.fullmatch(r"T[0-9]{3,}", task) is None):
            raise ValueError(f"{label}: task must be a TinyRig task ID")
        review = None
        if "review" in spec:
            review = tuple(map(Path, strings(spec["review"], f"{label}.review")))
            if len(review) > 8 or any(not item.is_absolute() for item in review):
                raise ValueError(f"{label}: review takes up to eight absolute file paths")
        commands[name] = Command(
            string(spec.get("description"), f"{label}.description"), tuple(argv),
            integer(spec.get("timeout", 30), f"{label}.timeout", 1, 300), task, review,
        )
    ports = {}
    for name, spec in table(definition.get("usb", {}), "bench USB ports").items():
        label = f"bench USB port {name}"
        if NAME.fullmatch(name) is None:
            raise ValueError(f"{label}: use lowercase letters, digits, underscores or hyphens")
        spec = table(spec, label, {"path", "baud", "assert_dtr"})
        path = string(spec.get("path"), f"{label}.path")
        if re.fullmatch(r"[1-9]\d*-[1-9]\d*(?:\.[1-9]\d*)*", path) is None:
            raise ValueError(f"{label}: use a Linux physical USB path such as 3-1.2")
        baud = spec.get("baud")
        if baud is not None and (type(baud) is not int or baud <= 0 or not hasattr(termios, f"B{baud}")):
            raise ValueError(f"{label}: baud must be a supported serial rate")
        assert_dtr = boolean(spec.get("assert_dtr", False), f"{label}.assert_dtr")
        if assert_dtr and baud is None:
            raise ValueError(f"{label}: assert_dtr requires a serial rate")
        ports[name] = usb.Port(path, baud, assert_dtr)
    return Registry(commands, ports)


def inspect(command: Command) -> dict:
    result = {"description": command.description, "task": command.task, "timeout": command.timeout,
              "accepts_shared_file": command.accepts_shared_file}
    if command.review is not None:
        result["argv"] = command.argv
        result["sources"] = {str(path): files.read_text(path.parent, Path(path.name))["content"]
                             for path in command.review}
    return result


async def run(command: Command, state: Path, shared_file: str | None = None, port: usb.Port | None = None) -> dict:
    if port is None:
        return await run_process(command, state, shared_file)
    finished = asyncio.Event()
    capture = asyncio.create_task(usb.capture(port, command.timeout + 3, finished))
    try:
        await asyncio.sleep(0)
        result = await run_process(command, state, shared_file, timestamps=True)
    finally:
        finished.set()
        serial = await capture
    return result | {"serial": serial}


async def run_process(command: Command, state: Path, shared_file: str | None, *, timestamps: bool = False) -> dict:
    if command.accepts_shared_file and shared_file is None:
        raise ValueError("This host bench command requires a shared_file path")
    if shared_file is not None and not command.accepts_shared_file:
        raise ValueError("This host bench command does not accept a shared_file path")
    argv = command.argv
    fds = ()
    with ExitStack() as cleanup:
        if shared_file is not None:
            relative = files.shared_path(shared_file)
            with files.directory_fd(state / "shared", relative.parts[:-1]) as directory:
                fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            cleanup.callback(os.close, fd)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("A bench input must be a regular shared file")
            input_path = f"/proc/self/fd/{fd}"
            argv = (argv[0], *(argument.replace(SHARED_FILE, input_path) for argument in argv[1:]))
            fds = (fd,)
        process = await asyncio.create_subprocess_exec(
            *argv, cwd=state, start_new_session=True, pass_fds=fds,
            env={"HOME": str(Path.home()), "PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    output = bytearray()
    events = []
    truncated = False
    timed_out = False
    complete = False
    try:
        async with asyncio.timeout(command.timeout):
            while chunk := await process.stdout.read(8192):
                take = min(len(chunk), OUTPUT_LIMIT - len(output))
                output.extend(chunk[:take])
                truncated |= take < len(chunk)
                if timestamps and take and len(events) < 512:
                    events.append({"at": time.time(), "text": chunk[:take].decode("utf-8", errors="replace")})
            await process.wait()
            complete = True
    except TimeoutError:
        timed_out = True
    finally:
        if not complete:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            # Drain the transport before waiting, even if the command filled the pipe.
            await process.communicate()
    result = {
        "exit_code": process.returncode, "timed_out": timed_out,
        "output": output.decode("utf-8", errors="replace"), "truncated": truncated,
    }
    if timestamps:
        result["output_events"] = events
    return result
