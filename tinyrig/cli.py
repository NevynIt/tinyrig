"""Operator commands for TinyRig."""

import argparse
import json
import socket
import sys
from pathlib import Path

from . import config, operations, server


def request(state: Path, op: str, args: dict):
    endpoint = state / server.SOCKET_NAME
    data = json.dumps({"op": op, "args": args}).encode() + b"\n"
    if len(data) > server.MAX_REQUEST:
        raise ValueError("Request exceeds the control socket size limit")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(90)
        try:
            connection.connect(str(endpoint))
        except (FileNotFoundError, ConnectionRefusedError):
            raise ValueError(f"No running TinyRig service at {endpoint}") from None
        connection.sendall(data)
        with connection.makefile("rb") as stream:
            raw = stream.readline(server.MAX_RESPONSE + 1)
    if not raw.endswith(b"\n") or len(raw) > server.MAX_RESPONSE:
        raise ValueError("Incomplete or oversized response from TinyRig")
    response = json.loads(raw)
    if isinstance(response, dict) and response.keys() == {"result"}:
        return response["result"]
    if isinstance(response, dict) and response.keys() == {"error"}:
        raise ValueError(response["error"])
    raise ValueError("Invalid response from TinyRig")


def _action(actions, name, operation, help_text):
    parser = actions.add_parser(name, help=help_text)
    parser.set_defaults(operation=operation)
    return parser


def _seat_actions(commands) -> None:
    actions = commands.add_parser("seat", help="Inspect and operate declared seats").add_subparsers(required=True)
    _action(actions, "list", "seat.list", "List declared seats")
    for action, help_text in (
        ("status", "Show seat state"),
        ("start", "Activate a seat"),
        ("stop", "Stop a seat"),
        ("resume", "Resume a seat's native conversation"),
    ):
        _action(actions, action, f"seat.{action}", help_text).add_argument("seat")
    send = _action(actions, "send", "message.send", "Send a message to a seat")
    send.add_argument("recipient", metavar="seat")
    send.add_argument("body")
    send.add_argument("--task", dest="task_id", help="Related task ID")


def _task_actions(commands) -> None:
    actions = commands.add_parser("task", help="Manage the structured backlog").add_subparsers(required=True)
    listing = _action(actions, "list", "task.list", "List tasks")
    listing.add_argument("--status")
    listing.add_argument("--seat")
    create = _action(actions, "create", "task.create", "Create a task under an approved objective")
    create.add_argument("--title", required=True)
    create.add_argument("--description", required=True)
    create.add_argument("--criteria", required=True)
    create.add_argument("--objective", required=True, help="Approved objective ID")
    create.add_argument("--priority", type=int)
    create.add_argument("--depends-on", dest="dependencies", metavar="ID", action="append")
    create.add_argument("--write-scope", metavar="PATH", action="append")
    for action, help_text in (
        ("show", "Show a task and its history"),
        ("assign", "Assign a task to a declared seat"),
        ("prioritize", "Set a task's priority"),
        ("start", "Report a task started"),
        ("stall", "Report a blocker"),
        ("resume", "Resume a stalled task"),
        ("submit", "Submit a task with evidence"),
        ("accept", "Accept submitted work"),
        ("reject", "Return submitted work for rework"),
        ("authorize-commit", "Authorize one scoped local commit for a task"),
    ):
        task = _action(actions, action, f"task.{action}", help_text)
        task.add_argument("id", metavar="task")
        match action:
            case "assign":
                task.add_argument("seat")
            case "prioritize":
                task.add_argument("priority", type=int)
            case "stall":
                task.add_argument("reason")
            case "submit":
                task.add_argument("--evidence", required=True)
            case "reject":
                task.add_argument("--reason", required=True)


def _resource_actions(commands) -> None:
    context = commands.add_parser("context", help="Inspect context and rotate conversations").add_subparsers(required=True)
    _action(context, "status", "context.status", "Show context and rotation status")
    _action(context, "history", "context.history", "Show earlier conversation generations").add_argument("seat")
    rotate = _action(context, "rotate", "context.rotate", "Request rotation at a safe boundary")
    rotate.add_argument("seat")
    rotate.add_argument("--checkpoint", action="store_true", help="Confirm a safe checkpoint for a stalled task")

    budget = commands.add_parser("budget", help="Inspect and control account pacing").add_subparsers(required=True)
    _action(budget, "status", "budget.status", "Show allowance and admission status")
    _action(budget, "pause", "budget.pause", "Pause discretionary work")
    resume = _action(budget, "resume", "budget.resume", "Resume discretionary work")
    resume.add_argument("--override", action="store_true", help="Override pacing subject to provider limits")
    target = _action(budget, "target", "budget.target", "Set remaining allowance at reset")
    target.add_argument("percent", type=float)

    watchdog = commands.add_parser("watchdog", help="Inspect and control reminders").add_subparsers(required=True)
    _action(watchdog, "status", "watchdog.status", "Show watchdog status")
    _action(watchdog, "enable", "watchdog.enable", "Enable the watchdog")
    _action(watchdog, "disable", "watchdog.disable", "Disable the watchdog")
    interval = _action(watchdog, "interval", "watchdog.interval", "Set the check interval")
    interval.add_argument("minutes", type=float)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tinyrig", description=__doc__)
    server.add_state_argument(parser)
    commands = parser.add_subparsers(required=True)
    validate = _action(commands, "validate", "validate", "Validate the factory and project files")
    server.add_config_arguments(validate)
    start = _action(commands, "start", "start", "Run the service in the foreground")
    server.add_server_arguments(start, state_default=argparse.SUPPRESS)
    _action(commands, "stop", server.SHUTDOWN, "Stop the service")
    _action(commands, "status", "status", "Show project status")
    inspect = _action(commands, "inspect", "inspect", "Inspect a seat's resolved configuration")
    inspect.add_argument("seat")
    inspect.add_argument("--factory", type=Path, help="Factory TOML path for offline inspection")
    inspect.add_argument("--project", type=Path, help="Project TOML path for offline inspection")

    _seat_actions(commands)
    _task_actions(commands)
    _resource_actions(commands)

    objectives = commands.add_parser("objective", help="Record human authorization").add_subparsers(required=True)
    _action(objectives, "list", "objective.list", "List approved objectives")
    _action(objectives, "authorize", "objective.create", "Record an approved objective").add_argument("body")

    messages = commands.add_parser("message", help="Inspect or retry delivery").add_subparsers(required=True)
    _action(messages, "list", "message.list", "Show recent messages for a seat").add_argument("seat")
    _action(messages, "retry", "message.retry", "Retry a failed or uncertain message").add_argument("id", type=int)
    return parser


def main(argv: list[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    if options.operation == "start":
        return server.run(options)
    try:
        if options.operation == "validate":
            project = config.load(options.factory, options.project)
            result = {
                "project": project.name,
                "repository": str(project.repository),
                "factory": project.factory,
                "factory_version": project.factory_version,
                "seats": list(project.seats),
            }
        elif options.operation == "inspect" and (options.factory is not None or options.project is not None):
            project = config.load(options.factory or Path("factory.toml"), options.project or Path("project.toml"))
            seat = project.seats.get(options.seat)
            if seat is None:
                raise ValueError(f"Unknown declared seat: {options.seat}")
            result = project.inspect(options.seat) | {"tools": operations.native_tools(seat)}
        else:
            args = {
                key: value for key, value in vars(options).items()
                if key not in {"operation", "state_dir"} and value is not None
            }
            result = request(server.state_directory(options.state_dir), options.operation, args)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except (ValueError, OSError) as error:
        print(f"tinyrig: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
