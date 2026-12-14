"""Operator commands for TinyRig."""

import argparse
import csv
import json
import os
import socket
import sys
from pathlib import Path

from . import config, factory_container, operations, server

TASK_LOG_FIELDS = ("event_id", "task_id", "objective_id", "timestamp", "actor", "action", "details")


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
    log = _action(actions, "log", "task.log", "Export chronological task history")
    log.add_argument("id", metavar="TASK", nargs="?", help="Restrict the export to one task")
    log.add_argument("--format", choices=("json", "csv"), default="json")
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
        ("assign", "Assign a backlog task or transfer an assigned or stalled task"),
        ("prioritize", "Set a task's priority"),
        ("start", "Report a task started"),
        ("stall", "Report a blocker"),
        ("resume", "Resume a stalled task"),
        ("submit", "Submit a task with evidence"),
        ("accept", "Accept submitted work"),
        ("reject", "Return submitted work for rework"),
        ("close-failed", "Close an unsuccessful task and release its assignment"),
        ("obe", "Mark a task overtaken by events and keep its evidence"),
        ("pause", "Pause a task at a safe checkpoint"),
        ("unpause", "Lift the pause on a task"),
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
            case "reject" | "close-failed" | "obe" | "pause":
                task.add_argument("--reason", required=True)


def _resource_actions(commands) -> None:
    context = commands.add_parser("context", help="Inspect context and rotate conversations").add_subparsers(required=True)
    _action(context, "status", "context.status", "Show context and rotation status")
    _action(context, "history", "context.history", "Show earlier conversation generations").add_argument("seat")
    session = _action(context, "session", "context.session", "Read a seat's Codex conversation")
    session.add_argument("seat")
    session.add_argument("--generation", type=int)
    session.add_argument("--cursor", help="Load older turns using next_cursor")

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
    container = commands.add_parser("container", help="Prepare and run the factory in rootless Podman")
    container_actions = container.add_subparsers(required=True)
    prepare = _action(container_actions, "prepare", "container.prepare", "Build this project's factory image")
    container_start = _action(container_actions, "start", "container.start", "Start a prepared factory container")
    for action in (prepare, container_start):
        server.add_config_arguments(action)
        server.add_state_argument(action, default=argparse.SUPPRESS)
    prepare.add_argument("--codex-bin", type=Path, help="Use a locally installed standalone Codex binary")
    prepare.add_argument("--auth-file", type=Path, help="Initialize this project's Codex login from an existing auth.json")
    repository = prepare.add_mutually_exclusive_group()
    repository.add_argument("--clone", nargs=2, metavar=("REPO", "DIRECTORY"), help="Clone a configured TinyRig project first")
    repository.add_argument("--init-git", action="store_true", help="Initialize an empty Git repository in the project")
    container_start.add_argument("--inbox-port", type=int, default=8765, help="Publish Inbox on this host loopback port")
    container_start.add_argument("--manage-packages", action="store_true", help="Supervise Environment package changes in the foreground")
    _action(commands, "stop", server.SHUTDOWN, "Stop the service")
    _action(commands, "status", "status", "Show project status")
    inspect = _action(commands, "inspect", "inspect", "Inspect a seat's resolved configuration")
    inspect.add_argument("seat")
    server.add_config_arguments(inspect)
    prompt = _action(commands, "prompt", "prompt.inspect", "Show the assembled base prompt and its source layers")
    prompt.add_argument("seat", nargs="?", help="Show all declared seats when omitted")
    prompt.add_argument("--format", choices=("layers", "raw", "json"), default="layers")
    server.add_config_arguments(prompt)

    _seat_actions(commands)
    _task_actions(commands)
    _resource_actions(commands)

    objectives = commands.add_parser("objective", help="Record human authorization").add_subparsers(required=True)
    _action(objectives, "list", "objective.list", "List approved objectives")
    _action(objectives, "authorize", "objective.create", "Record an approved objective").add_argument("body")

    messages = commands.add_parser("message", help="Inspect or retry delivery").add_subparsers(required=True)
    _action(messages, "list", "message.list", "Show recent messages for a seat").add_argument("seat")
    _action(messages, "retry", "message.retry", "Retry a failed or uncertain message").add_argument("id", type=int)
    queue = commands.add_parser("queue", help="Inspect and manage incoming seat messages").add_subparsers(required=True)
    listing = _action(queue, "list", "queue.list", "Show the active delivery and queue for a seat")
    listing.add_argument("seat")
    listing.add_argument("--limit", type=int)
    listing.add_argument("--offset", type=int)
    _action(queue, "reorder", "queue.reorder", "Promote messages in the listed order").add_argument(
        "ids", type=int, nargs="+")
    cancel = _action(queue, "cancel", "queue.cancel", "Cancel a waiting delivery")
    cancel.add_argument("id", type=int)
    cancel.add_argument("--reason", required=True)
    _action(queue, "force", "queue.force", "Send one waiting message through TinyRig's budget hold").add_argument(
        "id", type=int)
    interrupt = _action(queue, "interrupt", "queue.interrupt", "Promote a message and interrupt an active turn")
    interrupt.add_argument("id", type=int)
    interrupt.add_argument("--seat", help="Active seat to interrupt. Defaults to the recipient.")
    standing = commands.add_parser("standing", help="Read or edit standing authorizations").add_subparsers(required=True)
    _action(standing, "show", "standing.show", "Show the current project authorizations")
    _action(standing, "set", "standing.set", "Replace the operator authorization file").add_argument("body")

    maintenance = commands.add_parser("maintenance", help="Send harness updates or read the archive").add_subparsers(required=True)
    update = _action(maintenance, "send", "maintenance.send", "Send an Inbox update as Maintenance")
    update.add_argument("body")
    update.add_argument("--task", dest="task_id", help="Related task ID")
    _action(maintenance, "list", "maintenance.list", "List archived harness reports and updates")
    return parser


def print_result(options, result) -> None:
    if options.operation == "standing.show":
        print(result["body"])
    elif options.operation == "prompt.inspect" and options.format == "raw":
        sys.stdout.write(result[0]["base_prompt"])
    elif options.operation == "prompt.inspect" and options.format == "layers":
        for seat in result:
            print(f"## {seat['seat']} ({seat['template']})\n")
            print("Replacement base prompt, in order\n")
            for index, layer in enumerate(seat["prompt_layers"], 1):
                print(f"[{index}] {layer['source']}\n{layer['text']}\n")
            skills = ", ".join(skill["name"] for skill in seat["skills"])
            print(f"On-demand skills (separate from the base prompt) — {skills or 'none'}")
            print("Context added at runtime")
            for item in seat["runtime_context"]:
                print(f"- {item}")
            print()
    elif options.operation == "task.log" and options.format == "csv":
        writer = csv.DictWriter(sys.stdout, fieldnames=TASK_LOG_FIELDS, lineterminator="\n")
        writer.writeheader()
        for event in result:
            writer.writerow(event | {"details": json.dumps(event["details"], ensure_ascii=False)})
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    if options.operation == "start":
        return server.run(options)
    try:
        if options.operation in {"container.prepare", "container.start"}:
            factory_container.handle(options)
            return 0
        if options.operation == "prompt.inspect" and options.format == "raw" and options.seat is None:
            raise ValueError("Select one seat when exporting a raw base prompt")
        if options.operation == "validate":
            project = config.load_project(options.factory, options.project)
            result = {
                "project": project.name,
                "repository": str(project.repository),
                "factory": project.factory,
                "factory_version": project.factory_version,
                "factory_path": str(project.factory_path),
                "project_path": str(project.project_path),
                "state_dir": str(server.state_directory(options.state_dir, project=project.project_path)),
                "seats": list(project.seats),
            }
        else:
            override = options.state_dir is not None or bool(os.environ.get("TINYRIG_STATE_DIR"))
            discovered = None if override else config.discover_project()
            state = server.state_directory(options.state_dir, project=discovered)
            if options.operation in {"inspect", "prompt.inspect"} and (
                options.factory is not None or options.project is not None
                or (discovered is not None and not (state / server.SOCKET_NAME).exists())
            ):
                project = config.load_project(options.factory, options.project)
                result = project.inspect_prompts(options.seat)
                if options.operation == "inspect":
                    result = result[0] | {"tools": operations.native_tools(project.seats[options.seat])}
            else:
                if discovered is None and not override:
                    raise ValueError("No TinyRig project found here. Run from a project folder or pass --state-dir PATH.")
                args = {
                    key: value for key, value in vars(options).items()
                    if key not in {"operation", "state_dir", "format"} and value is not None
                }
                result = request(state, options.operation, args)
        print_result(options, result)
    except (ValueError, OSError) as error:
        print(f"tinyrig: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
