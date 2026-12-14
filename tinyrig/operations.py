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

# Capability, description, required arguments, optional arguments.
OPERATIONS = {
    "environment.packages.status": ("environment_setup", "Read the factory's managed package list and last rebuild result.", {}, {}),
    "environment.packages.set": ("environment_setup", "Replace the managed package list for the factory image. Use a started assignment. TinyRig builds it and restarts after active work finishes.",
                                 {"id": TEXT, "packages": TEXTS}, {}),
    "message.send": ("message", "Send a message to a seat. The Strategist can also address the human. The runtime supplies your sender identity.",
                     {"recipient": TEXT, "body": TEXT}, {"task_id": TEXT}),
    "queue.list": (None, "Inspect a seat’s active delivery and incoming queue. Results contain message IDs, bodies "
                   "and wait reasons. Use next_offset to page.", {"seat": TEXT}, {"limit": INT, "offset": INT}),
    "queue.reorder": ("task_manage", "Deliver the listed queued IDs first, in the requested order where possible. "
                      "Earlier messages from the same sender to the same seat keep their place ahead of a promoted message.",
                      {"ids": INTS}, {}),
    "queue.cancel": ("task_manage", "Cancel a waiting delivery and retain its message and reason in history.",
                     {"id": INT, "reason": TEXT}, {}),
    "queue.interrupt": ("task_manage", "Promote a queued message and request interruption of the recipient’s active turn. "
                        "If its seat is idle and slots are full, specify the active seat to free a slot. "
                        "Earlier messages on the same route still go first and pacing still applies.",
                        {"id": INT}, {"seat": TEXT}),
    "seat.list": ("message", "List declared seats, their capabilities, and their current activity and linked tasks.",
                  {}, {}),
    "objective.list": ("task_read", "List the human's explicitly approved objective IDs and scope.",
                       {}, {}),
    "standing.show": (None, "Read the operator's current standing authorizations within approved objectives.", {}, {}),
    "standing.source": ("message", "Read an original human Inbox message by ID before recording a standing decision.",
                        {"id": INT}, {}),
    "standing.set": ("message", "Replace the short standing authorization file with current operator decisions in your own words. Tell the operator what changed.",
                     {"body": TEXT}, {}),
    "task.list": ("task_read", "Read the authorized task backlog and its states.",
                  {}, {"status": TEXT, "seat": TEXT}),
    "task.show": ("task_read", "Read a task, its acceptance criteria, evidence, and history.",
                  {"id": TEXT}, {}),
    "task.create": ("task_manage", "Create a task under an approved objective. The optional write_scope applies only to repository edits. Shared folders follow seat ownership.",
                    {"title": TEXT, "description": TEXT, "criteria": TEXT, "objective": TEXT},
                    {"priority": INT, "dependencies": TEXTS, "write_scope": TEXTS}),
    "task.prioritize": ("task_manage", "Set an authorized task's priority.",
                        {"id": TEXT, "priority": INT}, {}),
    "task.assign": ("task_manage", "Assign a ready backlog task or transfer an assigned or stalled task to another execution seat. TinyRig keeps the task ID and history and delivers the new assignment.",
                    {"id": TEXT, "seat": TEXT}, {}),
    "task.accept": ("task_manage", "Accept submitted work after checking its evidence and criteria.",
                    {"id": TEXT}, {"reason": TEXT}),
    "task.reject": ("task_manage", "Return submitted work to its owner with precise rework feedback.",
                    {"id": TEXT, "reason": TEXT}, {}),
    "task.close-failed": ("task_manage", "Close unsuccessful work permanently, preserve its evidence and owner history, and release the assignment slot.",
                          {"id": TEXT, "reason": TEXT}, {}),
    "task.obe": ("task_manage", "Close work overtaken by events with a reason. Keep its history and evidence. This does not satisfy dependent tasks.",
                 {"id": TEXT, "reason": TEXT}, {}),
    "task.pause": ("task_manage", "Pause an individual task and notify its owner to stop at a safe checkpoint.",
                   {"id": TEXT, "reason": TEXT}, {}),
    "task.unpause": ("task_manage", "Lift a task pause. Any recorded blocker still needs resolution.",
                     {"id": TEXT}, {}),
    "task.start": ("task_report", "Report that you started your assigned task.",
                   {"id": TEXT}, {}),
    "task.stall": ("task_report", "Report a concrete blocker for your started task.",
                   {"id": TEXT, "reason": TEXT}, {}),
    "task.resume": ("task_report", "Resume a stalled assignment after its blocker is resolved.",
                    {"id": TEXT}, {}),
    "task.submit": ("task_report", "Submit your work with verification evidence for the Project Manager.",
                    {"id": TEXT, "evidence": TEXT}, {}),
    "budget.status": ("task_manage", "Read account pacing and discretionary work availability.",
                      {}, {}),
    "context.status": ("task_manage", "Inspect seat context and waiting rotations.",
                       {}, {}),
    "context.handover": (None, "Submit a structured handover only when requested by TinyRig.",
                         {field: TEXT for field in HANDOVER_FIELDS}, {}),
    "file.list": ("file_read", "List entries in a readable repository directory. Use '.' for the repository root if granted.",
                  {"path": TEXT}, {}),
    "file.read": ("file_read", "Read a UTF-8 repository file within your readable scope.",
                  {"path": TEXT}, {}),
    "file.write": ("file_write", "Write a UTF-8 repository file in your owned scope for a started assignment.",
                   {"path": TEXT, "content": TEXT}, {}),
    "shared.list": (None, "List a project shared folder. Use '.' to list the seat folders.",
                    {"path": TEXT}, {}),
    "shared.read": (None, "Read a shared UTF-8 file. Give the path starting with the owning seat name.",
                    {"path": TEXT}, {}),
    "shared.write": (None, "Write a shared UTF-8 file in your own seat's folder. Give the path starting with your seat name.",
                     {"path": TEXT, "content": TEXT}, {}),
    "shared.remove": (None, "Remove a file from your own shared folder. Give the path starting with your seat name.",
                      {"path": TEXT}, {}),
    "bench.list": ("bench", "List the host commands available to this project and their input requirements.",
                   {}, {}),
    "bench.inspect": ("bench", "Read a registered command and any review sources its configuration exposes, without executing it.",
                      {"name": TEXT}, {}),
    "bench.devices": ("bench", "Show the devices and serial endpoints currently present at the project's configured physical USB ports.",
                      {}, {}),
    "bench.capture": ("bench", "Listen for timestamped serial output at a named USB port in your started task. Follows the port when the device reconnects.",
                      {"id": TEXT, "port": TEXT, "seconds": INT}, {}),
    "bench.run": ("bench", "Run a registered host command in your started task. Pass a project-relative shared_file if accepted, and a configured USB port to record serial output during the command.",
                  {"id": TEXT, "name": TEXT}, {"shared_file": TEXT, "port": TEXT}),
    "bench.shell": ("bench_shell", "Run standard bench commands from a started assignment. Use argv directly or /bin/sh -c. Direct USB access uses /dev/bus/usb. Hotplug serial endpoints appear under /dev/bench-serial and enabled ALSA endpoints under /dev/snd. Set trace_port to an enabled USB port name to save a filtered PCAP while the command runs.",
                    {"id": TEXT, "argv": TEXTS}, {"timeout": INT, "trace_port": TEXT}),
    "git.status": ("file_read", "Show the checked-out Git branch, commit and changed paths visible to your seat.",
                   {}, {}),
    "git.commit": ("git_commit", "Commit tracked files in your started task's scoped paths after explicit operator approval.",
                   {"id": TEXT, "message": TEXT}, {}),
    "skill.read": (None, "Read an on-demand procedure selected for your own role.",
                   {"name": TEXT}, {}),
}

NATIVE_OPERATIONS = {"tinyrig_" + op.replace(".", "_").replace("-", "_"): op for op in OPERATIONS}


def can_call(seat: SeatSpec, op: str) -> bool:
    if op not in OPERATIONS or (op == "skill.read" and not seat.skills):
        return False
    if op == "queue.list":
        return seat.inbox_contact or "task_manage" in seat.capabilities
    if op in {"standing.source", "standing.set"} and not seat.inbox_contact:
        return False
    capability = OPERATIONS[op][0]
    return capability is None or capability in seat.capabilities


def arguments(op: str, values: dict) -> None:
    _, _, required, optional = OPERATIONS[op]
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
    for name, op in NATIVE_OPERATIONS.items():
        if not can_call(seat, op):
            continue
        _, description, required, optional = OPERATIONS[op]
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
