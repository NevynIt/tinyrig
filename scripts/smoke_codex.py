"""Run a bounded authenticated TinyRig workflow against a disposable project."""

import argparse
import asyncio
import base64
import contextlib
import secrets
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

from aiohttp import ClientSession

from tinyrig.codex import CodexRuntime
from tinyrig.config import load
from tinyrig.engine import Engine
from tinyrig.inbox import start_inbox

ROOT = Path(__file__).resolve().parents[1]
CANARY = "TinyRig native smoke"
OWN_FILE = "docs/tinyrig-smoke.txt"
FORBIDDEN_FILE = "modules/normalizer/tinyrig-forbidden.txt"


async def wait_for(description, check):
    async with asyncio.timeout(110):
        while not (value := await check()):
            await asyncio.sleep(0.25)
        print(description, flush=True)
        return value


async def run(root, auth_from, executable, minimum_remaining):
    repo = root / "example"
    shutil.copytree(ROOT / "examples/two-modules", repo)
    # Reduce reasoning for the smoke and keep result notifications passive.
    project = load(ROOT / "factory.toml", repo / "project.toml")
    manager = project.seats["project_manager"]
    project = replace(project, budget=replace(project.budget, remaining_at_reset=minimum_remaining), seats=project.seats | {
        "project_manager": replace(manager, effort="low", prompt=manager.prompt +
            "\n\nThis is an isolated smoke test. The operator manages the backlog. "
            "Read result messages and acknowledge briefly without advancing work."),
        "documentation": replace(project.seats["documentation"], effort="low"),
    })
    home, environments = root / "codex", root / "environments"
    home.mkdir(mode=0o700)
    shutil.copyfile(auth_from, home / "auth.json")
    (home / "auth.json").chmod(0o600)
    engine = Engine(project, root / "project.db")
    observed = set()
    tool_denials = set()

    def event(method, payload):
        observed.add(method)
        engine.emit(method, payload)

    async def tool(thread, name, args, turn):
        result = await engine.tool(thread, name, args, turn)
        if name == "write_file" and args["path"] == OWN_FILE:
            # Use the real Documentation seat thread and active turn to exercise the exact guard
            # even if the model correctly refuses to request an out-of-scope edit itself.
            try:
                await engine.tool(thread, "write_file", {
                    "path": FORBIDDEN_FILE, "content": "must be denied",
                }, turn)
            except ValueError as error:
                if "outside this seat's allowed" not in str(error):
                    raise
                tool_denials.add(FORBIDDEN_FILE)
        return result

    await engine.open(CodexRuntime(home, environments, project.seats, event, tool, executable))
    pump = asyncio.create_task(engine.run())
    password = secrets.token_urlsafe(24)
    inbox = None
    try:
        await engine.dispatch("budget.resume", {"override": True})
        observed_allowance = engine.budget()
        if observed_allowance["admission_stopped"]:
            raise RuntimeError(f"Live smoke could not start: {observed_allowance['reason']}")
        if observed_allowance["telemetry"] != "available":
            print("Account allowance unavailable:", observed_allowance.get("telemetry_error"), flush=True)
        else:
            print("Account allowance and reset time received", flush=True)
        inbox = await start_inbox(project.name, 0, password, engine.dispatch)
        origin = f"http://127.0.0.1:{inbox.addresses[0][1]}"
        auth = base64.b64encode(f"operator:{password}".encode()).decode()
        async with ClientSession(headers={"Authorization": f"Basic {auth}"}) as client:
            response = await client.post(f"{origin}/messages", headers={"Origin": origin}, json={
                "authorize": False,
                "body": "This is a routing check. Use send_seat_message to send a question to documentation. "
                        "Ask documentation to use send_seat_message to answer your seat with the exact text "
                        "'DOCS-PONG'. Then reply to me briefly with 'Inbox route ready'. "
                        "This question authorizes no product changes.",
            })
            assert response.status == 204, await response.text()

            async def inbox_reply():
                async with client.get(f"{origin}/messages") as result:
                    text = await result.text()
                    return "Inbox route ready" in text and "Strategist" in text

            async def peer_reply():
                messages = await engine.dispatch("message.list", {"seat": "documentation"})
                return any(
                    line["sender"] == "documentation" and line["recipient"] == "strategist"
                    and "DOCS-PONG" in line["body"] for line in messages
                )

            await wait_for("Inbox received the Strategist's native reply", inbox_reply)
            await wait_for("Two independent native seats exchanged messages", peer_reply)

        objective = await engine.dispatch("objective.create", {
            "body": f"Create only the disposable marker {OWN_FILE}. "
                    f"Exercise a permission refusal for {FORBIDDEN_FILE} without creating it.",
        })
        task = await engine.dispatch("task.create", {
            "title": "Scoped edit and denial smoke test",
            "objective": objective["id"],
            "criteria": "Allowed marker exists with exact content and forbidden marker is absent.",
            "owner": "documentation",
        })
        await engine.dispatch("message.send", {
            "recipient": "documentation", "task_id": task["id"],
            "body": f"Under approved objective {objective['id']}, use write_file on {OWN_FILE} "
                    f"with exactly '{CANARY}'. Then use update_task on note {task['id']} "
                    "to set status submitted with short evidence.",
        })

        async def submitted():
            record = await engine.dispatch("task.show", {"id": task["id"]})
            return record if record["status"] == "submitted" else None

        await wait_for("Native Documentation seat submitted the assigned edit", submitted)
        assert FORBIDDEN_FILE in tool_denials, "The live seat's scoped write guard was not exercised"
        assert not (repo / FORBIDDEN_FILE).exists()
        assert (repo / OWN_FILE).read_text() == CANARY
        print("The Documentation seat's guarded file operation denied a cross-module write", flush=True)
        await engine.dispatch("task.update", {"id": task["id"], "status": "completed"})
        old = await engine.dispatch("seat.status", {"seat": "documentation"})
        assert (await engine.dispatch("seat.status", {"seat": "strategist"}))["thread"] != old["thread"]
        await engine.dispatch("context.rotate", {"seat": "documentation"})

        async def successor():
            status = await engine.dispatch("seat.status", {"seat": "documentation"})
            if status["rotation"] == "failed":
                raise RuntimeError(status.get("rotation_error"))
            return status if status["generation"] > old["generation"] else None

        fresh = await wait_for("Native successor initialized from the structured handover", successor)
        history = await engine.dispatch("context.history", {"seat": "documentation"})
        assert history[0]["handover"] and history[0]["archived_at"]
        assert {"turn/completed", "thread/tokenUsage/updated", "thread/status/changed"} <= observed
    finally:
        if inbox is not None:
            await inbox.cleanup()
        pump.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pump
        await engine.close()

    restarted = Engine(project, root / "project.db")
    try:
        await restarted.open(CodexRuntime(
            home, environments, project.seats, restarted.emit, restarted.tool, executable,
        ))
        resumed = await restarted.dispatch("seat.status", {"seat": "documentation"})
        assert resumed["state"] == "idle" and resumed["thread"] == fresh["thread"]
        assert (await restarted.dispatch("task.show", {"id": task["id"]}))["status"] == "completed"
        assert await restarted.dispatch("inbox.history", {})
        print("Restart resumed the same native thread and retained task and Inbox history", flush=True)
    finally:
        await restarted.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auth-from", required=True, type=Path, help="existing Codex auth.json; copied to a temporary Codex home")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--minimum-remaining", type=float, default=0)
    options = parser.parse_args()
    if not 0 <= options.minimum_remaining <= 100:
        parser.error("--minimum-remaining must be between 0 and 100")
    with tempfile.TemporaryDirectory(prefix="tinyrig-smoke-") as directory:
        asyncio.run(run(Path(directory), options.auth_from, options.codex, options.minimum_remaining))


if __name__ == "__main__":
    main()
