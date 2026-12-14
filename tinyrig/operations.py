"""Role allowlists and the App Server's typed TinyRig operation catalogue."""

from .config import SeatSpec

TEXT = {"type": "string"}
INT = {"type": "integer"}
TEXTS = {"type": "array", "items": TEXT}
INTS = {"type": "array", "items": INT}
HANDOVER_FIELDS = (
    "responsibilities", "decisions", "knowledge", "lessons", "open_tasks",
    "questions", "references", "next_action",
)

# Model-facing name, capability, description, required arguments, optional arguments.
OPERATIONS = {
    "environment.packages.status": ("get_environment_packages", "environment_setup", "Read the factory's managed package list and last rebuild result.", {}, {}),
    "environment.packages.set": ("set_environment_packages", "environment_setup", "Replace the factory image package list. The launcher rebuilds and restarts after active work finishes.",
                                 {"packages": TEXTS}, {}),
    "message.send": ("send_seat_message", "message", "Send a message to another seat. The Inbox contact can also address the human. The runtime supplies your sender identity.",
                     {"recipient": TEXT, "body": TEXT}, {"task_id": TEXT}),
    "queue.list": ("list_queued_messages", None, "Inspect a seat’s active deliveries and incoming queue. Results contain message IDs, bodies "
                   "and wait reasons. Use next_offset to page.", {"seat": TEXT}, {"limit": INT, "offset": INT}),
    "queue.reorder": ("reorder_queue", "task_manage", "Deliver the listed queued IDs first, in the requested order where possible. "
                      "Earlier messages from the same sender to the same seat keep their place ahead of a promoted message.",
                      {"ids": INTS}, {}),
    "queue.cancel": ("cancel_queued_message", "task_manage", "Cancel a waiting delivery and retain its message and reason in history.",
                     {"id": INT, "reason": TEXT}, {}),
    "queue.interrupt": ("interrupt_for_message", "task_manage", "Promote a queued message and request interruption of the recipient’s active turn. "
                        "If its seat is idle and slots are full, specify the active seat to free a slot. "
                        "Earlier messages on the same route still go first and pacing still applies.",
                        {"id": INT}, {"seat": TEXT}),
    "seat.list": ("list_seats", "message", "List declared seats with their effective provider, model, reasoning level, capabilities, activity and linked tasks.",
                  {}, {}),
    "objective.list": ("list_approved_objectives", "task_read", "List the human's explicitly approved objective IDs and scope.",
                       {}, {}),
    "standing.show": ("read_standing_authorizations", None, "Read the operator's current standing authorizations within approved objectives.", {}, {}),
    "standing.source": ("read_operator_message", "message", "Read an original human Inbox message by ID before recording a standing decision.",
                        {"id": INT}, {}),
    "standing.set": ("update_standing_authorizations", "message", "Replace the short standing authorization file with current operator decisions in your own words. Tell the operator what changed.",
                     {"body": TEXT}, {}),
    "task.list": ("list_tasks", "task_read", "Read the team's task notes.", {}, {"status": TEXT, "seat": TEXT}),
    "task.show": ("get_task", "task_read", "Read a task note, its evidence, and edit history.", {"id": TEXT}, {}),
    "task.create": ("create_task", "task_manage", "Record a task note for yourself or another seat. Message the recipient when you delegate work.",
                    {"title": TEXT}, {"description": TEXT, "criteria": TEXT, "objective": TEXT, "owner": TEXT,
                                      "priority": INT, "next_step": TEXT}),
    "task.update": ("update_task", "task_report", "Update the note you own. The task coordinator may edit any note and change ownership. "
                    "Notes never start, stop, or authorize work. Send decisions and requests directly.",
                    {"id": TEXT}, {"title": TEXT, "description": TEXT, "criteria": TEXT, "owner": TEXT,
                                   "status": TEXT, "reason": TEXT, "pause_reason": TEXT, "evidence": TEXT,
                                   "priority": INT, "next_step": TEXT}),
    "budget.status": ("get_budget_status", "task_manage", "Read account pacing and queue availability.",
                      {}, {}),
    "context.status": ("get_seat_context", "task_manage", "Inspect seat context and waiting rotations.",
                       {}, {}),
    "context.handover": ("submit_handover", None, "Submit a structured handover only when requested by TinyRig.",
                         {field: TEXT for field in HANDOVER_FIELDS}, {}),
    "file.list": ("list_directory", "file_read", "List entries in a readable repository directory. Use '.' for the repository root if granted.",
                  {"path": TEXT}, {}),
    "file.read": ("read_file", "file_read", "Read a UTF-8 repository file within your readable scope.",
                  {"path": TEXT}, {}),
    "file.write": ("write_file", "file_write", "Write a UTF-8 repository file within your seat's writable directories.",
                   {"path": TEXT, "content": TEXT}, {}),
    "image.save": ("save_generated_image", "image_generation", "Copy a PNG generated by Codex in this conversation into your writable "
                   "repository directory. Use the generated PNG's filename and a repository-relative .png path. "
                   "Share the saved path when someone needs the image.",
                   {"filename": TEXT, "path": TEXT}, {}),
    "shared.list": ("list_shared_directory", None, "List a project shared folder. Use '.' to list the seat folders.",
                    {"path": TEXT}, {}),
    "shared.read": ("read_shared_file", None, "Read a shared UTF-8 file. Give the path starting with the owning seat name.",
                    {"path": TEXT}, {}),
    "shared.write": ("write_shared_file", None, "Write a shared UTF-8 file in your own seat's folder. Give the path starting with your seat name.",
                     {"path": TEXT, "content": TEXT}, {}),
    "shared.remove": ("remove_shared_file", None, "Remove a file from your own shared folder. Give the path starting with your seat name.",
                      {"path": TEXT}, {}),
    "bench.list": ("list_bench_commands", "bench", "List the host commands available to this project and their input requirements.",
                   {}, {}),
    "bench.inspect": ("inspect_bench_command", "bench", "Read a registered command and any review sources its configuration exposes, without executing it.",
                      {"name": TEXT}, {}),
    "bench.devices": ("list_bench_devices", "bench", "Show the devices and serial endpoints currently present at the project's configured physical USB ports.",
                      {}, {}),
    "bench.capture": ("capture_serial", "bench", "Listen for timestamped serial output at a named USB port. Follows the port when the device reconnects.",
                      {"port": TEXT, "seconds": INT}, {}),
    "bench.run": ("run_bench_command", "bench", "Run a registered host command. Pass a project-relative shared_file if accepted, and a configured USB port to record serial output during the command.",
                  {"name": TEXT}, {"shared_file": TEXT, "port": TEXT}),
    "bench.shell": ("run_device_command", "bench_shell", "Run native CLI commands against the devices mapped to this factory. Use argv directly or /bin/sh -c. Direct USB access uses /dev/bus/usb. Hotplug serial endpoints appear under /dev/bench-serial and enabled ALSA endpoints under /dev/snd. Set trace_port to an enabled USB port name to save a filtered PCAP while the command runs.",
                    {"argv": TEXTS}, {"timeout": INT, "trace_port": TEXT}),
    "git.status": ("get_git_status", "file_read", "Show the checked-out Git branch, commit and changed paths visible to your seat.",
                   {}, {}),
    "git.commit": ("commit_project_files", "git_commit", "Commit tracked files within a one-use, path-scoped operator grant.",
                   {"message": TEXT}, {}),
    "skill.read": ("read_skill", None, "Read an on-demand procedure selected for your own role.",
                   {"name": TEXT}, {}),
}

NATIVE_OPERATIONS = {spec[0]: op for op, spec in OPERATIONS.items()}


def can_call(seat: SeatSpec, op: str) -> bool:
    if op not in OPERATIONS or (op == "skill.read" and not seat.skills):
        return False
    if seat.shell and op.startswith(("file.", "shared.")):
        return False
    if op == "queue.list":
        return seat.inbox_contact or "task_manage" in seat.capabilities
    if op == "image.save":
        return {"image_generation", "file_write"} <= seat.capabilities and seat.image_generation and not seat.local
    if op in {"standing.source", "standing.set"} and not seat.inbox_contact:
        return False
    if op == "task.update" and "task_manage" in seat.capabilities:
        return True
    capability = OPERATIONS[op][1]
    return capability is None or capability in seat.capabilities


def arguments(op: str, values: dict) -> None:
    _, _, _, required, optional = OPERATIONS[op]
    if required.keys() - values.keys() or values.keys() - required.keys() - optional.keys():
        raise ValueError(f"{op}: unexpected or missing arguments")
    for key, schema in (required | optional).items():
        if key not in values:
            continue
        value = values[key]
        valid = {
            "string": lambda: isinstance(value, str),
            "integer": lambda: type(value) is int,
            "array": lambda: isinstance(value, list) and all(
                type(item) is (int if schema["items"] == INT else str) for item in value
            ),
        }
        if not valid[schema["type"]]():
            raise ValueError(f"{op}: invalid {key}")


def native_tools(seat: SeatSpec) -> list[dict]:
    tools = []
    for op, (name, _, description, required, optional) in OPERATIONS.items():
        if not can_call(seat, op):
            continue
        if op == "skill.read":
            description += " Available procedures. " + " ".join(
                f"{skill.name} — {skill.description}" for skill in seat.skills
            )
        tools.append({
            "name": name,
            "description": description,
            "inputSchema": {
                "type": "object", "properties": required | optional,
                "required": list(required), "additionalProperties": False,
            },
        })
    return tools
