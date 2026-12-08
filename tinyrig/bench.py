"""Operator-registered bench commands run with the local service account."""

import asyncio
import os
import re
import signal
import stat
import tomllib
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path

from . import files
from .config import NAME, integer, string, table

OUTPUT_LIMIT = 32 * 1024
SHARED_FILE = "{shared_file}"


@dataclass(frozen=True)
class Command:
    description: str
    argv: tuple[str, ...]
    timeout: int
    task: str | None = None

    @property
    def accepts_shared_file(self) -> bool:
        return any(SHARED_FILE in argument for argument in self.argv[1:])


def load(state: Path, repository: Path) -> dict[str, Command]:
    path = state / "bench.toml"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(f"{path} must be a private regular file owned by the operator")
        definition = table(tomllib.load(stream), str(path), {"commands"})
    commands = {}
    for name, spec in table(definition.get("commands", {}), "bench commands").items():
        label = f"bench command {name}"
        if NAME.fullmatch(name) is None:
            raise ValueError(f"{label}: use lowercase letters, digits, underscores or hyphens")
        spec = table(spec, label, {"description", "argv", "timeout", "task"})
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
        commands[name] = Command(
            string(spec.get("description"), f"{label}.description"), tuple(argv),
            integer(spec.get("timeout", 30), f"{label}.timeout", 1, 300), task,
        )
    return commands


async def run(command: Command, state: Path, shared_file: str | None = None) -> dict:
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
    truncated = False
    timed_out = False
    complete = False
    try:
        async with asyncio.timeout(command.timeout):
            while chunk := await process.stdout.read(8192):
                take = min(len(chunk), OUTPUT_LIMIT - len(output))
                output.extend(chunk[:take])
                truncated |= take < len(chunk)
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
    return {
        "exit_code": process.returncode, "timed_out": timed_out,
        "output": output.decode("utf-8", errors="replace"), "truncated": truncated,
    }
