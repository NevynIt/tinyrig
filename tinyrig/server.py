"""Foreground service and operator-only Unix socket for one TinyRig project."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import logging
import os
import signal
import sqlite3
import stat
import sys
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

from . import config
from .codex import CodexError, CodexRuntime
from .engine import Engine
from .deployment import Deployment
from .inbox import start_inbox

LOG = logging.getLogger(__name__)
SOCKET_NAME = "control.sock"
LOCAL_INFERENCE_SOCKET = "local-inference.sock"
SHUTDOWN = "server.shutdown"
MAX_REQUEST = 128 * 1024
MAX_RESPONSE = 16 * 1024 * 1024
CLIENT_TIMEOUT = 5


def state_directory(path: Path | None = None, *, project: Path | None = None) -> Path:
    if path is None:
        override = os.environ.get("TINYRIG_STATE_DIR")
        base = os.environ.get("XDG_STATE_HOME")
        path = (Path(base) if base else Path.home() / ".local/state") / "tinyrig"
        if override:
            path = Path(override)
        elif project is not None:
            key = hashlib.sha256(os.fsencode(project.resolve())).hexdigest()[:16]
            path = path / f"p-{key}"
    return path.expanduser().resolve()


def prepare_state(state: Path, repository: Path) -> None:
    if state.is_relative_to(repository) or repository.is_relative_to(state):
        raise ValueError("The TinyRig state directory must be separate from the project repository")
    if len(os.fsencode(state / SOCKET_NAME)) >= 108:
        raise ValueError("The TinyRig state directory is too long for a Unix control socket")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = state.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError(f"{state} must be owned by the operator and have mode 0700")


@contextmanager
def service_lock(state: Path):
    fd = os.open(state / ".server.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("The TinyRig service lock must be a regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"TinyRig is already running in {state}") from None
        yield
    finally:
        os.close(fd)


def _remove_stale_socket(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode):
        raise ValueError(f"Expected a Unix socket at {path}")
    path.unlink()


async def _control_request(reader, writer, dispatch, stopping) -> None:
    stop = False
    try:
        try:
            raw = await asyncio.wait_for(reader.readline(), CLIENT_TIMEOUT)
            if not raw:
                return
            if not raw.endswith(b"\n"):
                raise ValueError("Expected a newline-terminated JSON request")
            request = json.loads(raw)
            if (
                not isinstance(request, dict)
                or request.keys() != {"op", "args"}
                or not isinstance(request["op"], str)
                or not isinstance(request["args"], dict)
            ):
                raise ValueError("Expected a request with an operation and arguments")
            op, args = request["op"], request["args"]
            if op == SHUTDOWN:
                if args:
                    raise ValueError("Shutdown takes no arguments")
                stop = True
                result = {"stopping": True}
            else:
                result = await dispatch(op, args, "human")
            payload = json.dumps({"result": result}).encode() + b"\n"
            if len(payload) > MAX_RESPONSE:
                raise ValueError("Response exceeds the control socket size limit")
        except TimeoutError:
            payload = b'{"error":"Control request timed out"}\n'
        except (ValueError, OSError, CodexError) as error:
            payload = json.dumps({"error": str(error)}).encode() + b"\n"
        except Exception:
            LOG.exception("Control request failed")
            payload = b'{"error":"Control operation failed"}\n'
        writer.write(payload)
        await asyncio.wait_for(writer.drain(), CLIENT_TIMEOUT)
    except (ConnectionError, TimeoutError):
        pass
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), CLIENT_TIMEOUT)
        except (ConnectionError, TimeoutError, asyncio.CancelledError):
            writer.transport.abort()
        finally:
            if stop:
                stopping.set()


async def serve(
    project: config.Project,
    state: Path,
    *,
    password: str | None = None,
    port: int = 8765,
    executable: str = "codex",
    inbox_host: str = "127.0.0.1",
) -> None:
    prepare_state(state, project.repository)
    socket_path = state / SOCKET_NAME
    with service_lock(state):
        for name in ("project.db", "codex", "environments"):
            if (state / name).is_symlink():
                raise ValueError(f"TinyRig state path must not be a symlink: {state / name}")
        _remove_stale_socket(socket_path)
        await _run(project, state, socket_path, password=password, port=port, executable=executable, inbox_host=inbox_host)


async def forward_inference(reader, writer, socket_path):
    async def stream(source, destination):
        while data := await source.read(65536):
            destination.write(data)
            await destination.drain()
        destination.write_eof()

    upstream = None
    try:
        upstream_reader, upstream = await asyncio.open_unix_connection(socket_path)
        await asyncio.gather(stream(reader, upstream), stream(upstream_reader, writer))
    except OSError:
        pass
    finally:
        writer.close()
        if upstream is not None:
            upstream.close()


async def _run(project, state, socket_path, *, password, port, executable, inbox_host):
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    engine = Engine(project, state / "project.db", extensions=Deployment(project, state))
    runtime = CodexRuntime(state / "codex", state / "environments", project.seats, engine.emit, engine.tool,
                          executable, local_inference=project.local_inference)
    clients = set()
    control = inbox = pump = shutdown = inference_proxy = None

    def track(coroutine):
        task = asyncio.create_task(coroutine)
        clients.add(task)
        task.add_done_callback(clients.discard)

    def connected(reader, writer):
        if stopping.is_set():
            writer.close()
            return
        track(_control_request(reader, writer, engine.dispatch, stopping))

    signals = (signal.SIGINT, signal.SIGTERM)
    try:
        for signum in signals:
            loop.add_signal_handler(signum, stopping.set)
        inference = project.local_inference
        if inference and inference.unix_socket:
            endpoint = urlsplit(inference.url)
            inference_proxy = await asyncio.start_server(
                lambda reader, writer: track(forward_inference(reader, writer, state / LOCAL_INFERENCE_SOCKET)),
                endpoint.hostname, endpoint.port,
            )
        await engine.open(runtime)
        if password:
            inbox = await start_inbox(project.name, port, password, engine.dispatch,
                                      host=inbox_host, inbox_seat=project.inbox_seat)
            LOG.info("Inbox listening on http://%s:%s", inbox_host, port)
        control = await asyncio.start_unix_server(connected, path=socket_path, limit=MAX_REQUEST)
        socket_path.chmod(0o600)
        LOG.info("TinyRig ready at %s", socket_path)
        pump = asyncio.create_task(engine.run())
        shutdown = asyncio.create_task(stopping.wait())
        done, _ = await asyncio.wait((pump, shutdown), return_when=asyncio.FIRST_COMPLETED)
        if pump in done:
            await pump
    finally:
        stopping.set()
        if control is not None:
            control.close()
        if inference_proxy is not None:
            inference_proxy.close()
        tasks = [*clients, *(task for task in (pump, shutdown) if task is not None)]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for signum in signals:
            loop.remove_signal_handler(signum)
        try:
            if control is not None:
                await control.wait_closed()
                socket_path.unlink(missing_ok=True)
            if inference_proxy is not None:
                await inference_proxy.wait_closed()
            if inbox is not None:
                await inbox.cleanup()
        finally:
            await engine.close()


def add_config_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--factory", type=Path, help="Factory TOML path (beside project.toml by default)")
    parser.add_argument("--project", type=Path, help="Project TOML path (discovered from the current folder by default)")


def add_state_argument(parser: argparse.ArgumentParser, default=None) -> None:
    parser.add_argument(
        "--state-dir", type=Path, default=default,
        help="Override the private project state directory (also set by TINYRIG_STATE_DIR)",
    )


def add_server_arguments(parser: argparse.ArgumentParser, state_default=None) -> None:
    add_config_arguments(parser)
    add_state_argument(parser, state_default)
    parser.add_argument("--inbox-port", type=int, default=8765, help="Loopback Inbox port (default 8765)")
    parser.add_argument("--inbox-host", default="127.0.0.1", help="Inbox bind address (loopback by default)")
    parser.add_argument("--codex", default="codex", help="Codex CLI executable (default codex)")


def run(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    previous_umask = os.umask(0o077)
    password = os.environ.pop("TINYRIG_INBOX_PASSWORD", None)
    try:
        if not 1 <= args.inbox_port <= 65535:
            raise ValueError("Inbox port must be between 1 and 65535")
        project = config.load_project(args.factory, args.project)
        asyncio.run(serve(
            project, state_directory(args.state_dir, project=project.project_path),
            password=password, port=args.inbox_port, executable=args.codex, inbox_host=args.inbox_host,
        ))
        return 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, CodexError, sqlite3.Error) as error:
        print(f"tinyrigd: {error}", file=sys.stderr)
        return 1
    finally:
        if password is not None:
            os.environ["TINYRIG_INBOX_PASSWORD"] = password
        os.umask(previous_umask)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tinyrigd", description=__doc__)
    add_server_arguments(parser)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
