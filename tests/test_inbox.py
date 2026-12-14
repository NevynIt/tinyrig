from dataclasses import replace
import asyncio
import shutil
from base64 import b64encode
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from test_engine_workflow import FakeCodex
from tinyrig import config
from tinyrig.engine import Engine
from tinyrig.inbox import create_inbox

PASSWORD = "test-inbox-password"
AUTH = {"Authorization": "Basic " + b64encode(f"operator:{PASSWORD}".encode()).decode()}


def test_maintenance_update_has_its_own_inbox_and_seat_identity(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "example"
    shutil.copytree(root / "examples/two-modules", repo)
    project = config.load(root / "factory.toml", repo / "project.toml")

    async def verify():
        engine = Engine(project, tmp_path / "project.db", now=lambda: 1000)
        native = FakeCodex(engine)
        await engine.open(native)
        try:
            await engine.dispatch("inbox.send", {"body": "Review the labels.", "authorize": True})
            with pytest.raises(ValueError, match="only a body"):
                await engine.dispatch("maintenance.send", {"body": "Update.", "authorize": True})
            update = await engine.dispatch("maintenance.send", {"body": "The harness is ready."})
            assert update["sender"] == "maintenance" and update["recipient"] == "strategist"
            async with TestClient(TestServer(create_inbox(project.name, PASSWORD, engine.dispatch))) as client:
                page = await client.get("/messages", headers=AUTH)
                body = await page.text()
                assert "<strong>You</strong>" in body and "Review the labels." in body
                assert "<strong>Maintenance</strong>" in body and "The harness is ready." in body
            await engine.step()
            turn = native.active["strategist"]
            assert "from human" in turn.text and "from maintenance" in turn.text
            assert "Only the controlling human" in turn.text
            with pytest.raises(ValueError, match="unavailable"):
                await native.call("strategist", "send_maintenance_update", body="Impersonation attempt.")
            objectives = await native.call("strategist", "list_approved_objectives")
            assert [record["body"] for record in objectives] == ["Review the labels."]
        finally:
            await engine.close()

    asyncio.run(verify())


@pytest.mark.parametrize("contact", ["strategist", "architect"])
def test_authenticated_inbox_exchanges_messages_with_router(contact):
    async def verify():
        calls = []
        messages = []

        async def dispatch(operation, details, actor):
            calls.append((operation, details, actor))
            if operation == "inbox.history":
                return [message for message in messages if message["id"] > details.get("after", 0)]
            if operation == "inbox.activity":
                return {
                    "connected": True, "working": ["strategist", "usb_host"], "queued": 0,
                    "working_details": [
                        {"name": "strategist", "template": "strategist", "task_id": None, "title": None},
                        {"name": "usb_host", "template": "implementer", "task_id": "T012", "title": "Check USB reconnect"},
                    ],
                    "budget_waiting": 1, "unavailable": 0, "open_tasks": 2, "stalled_tasks": 1,
                }
            if operation in {"budget.status", "budget.dial"}:
                return {"speed_position": details.get("speed", 50), "reason": "stopped by operator",
                        "remaining_percent": 57, "used_percent": 43, "reset_credits": ["private"]}
            messages.extend(
                [
                    {"id": 1, "sender": "human", "body": details["body"], "timestamp": 1.0},
                    {"id": 2, "sender": "strategist", "body": "**I’ll review it.**", "timestamp": 2.0},
                ]
            )

        async with TestClient(TestServer(create_inbox("Project & partner", PASSWORD, dispatch,
                                                      inbox_seat=contact))) as client:
            response = await client.get("/")
            assert response.status == 401
            assert response.headers["WWW-Authenticate"].startswith("Basic ")
            assert response.headers["Cache-Control"] == "no-store"
            assert not calls

            response = await client.get("/", headers=AUTH)
            assert response.status == 200
            page = await response.text()
            assert "Project &amp; partner" in page
            assert f'Message to {contact.title()}</label>' in page
            assert 'id="budget-history"' in page and 'id="budget-reset"' in page
            assert 'id="dial-linear" aria-label="Set linear pacing"' in page
            assert 'href="task-summary">Tell me more</a>' in page
            assert 'href="objectives">Objectives</a>' in page
            assert 'href="standing">Standing authorizations</a>' in page
            assert 'id="theme"' in page and 'src="inbox-theme.js"' in page
            assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
            assert calls == [("inbox.history", {}, "human"), ("inbox.activity", {}, "human")]
            for headers, expected in ((None, 401), (AUTH, 200)):
                response = await client.get("/activity", headers=headers)
                assert response.status == expected
            activity = await response.json()
            assert activity["dots"].count("seat-dot") == 2
            assert "T012 · Check USB reconnect" in activity["details"]
            assert "1 seat waiting on budget" in activity["details"] and "1 task stalled" in activity["details"]
            assert (await client.get("/inbox.css", headers=AUTH)).content_type == "text/css"
            assert (await client.get("/inbox.js", headers=AUTH)).content_type == "text/javascript"
            assert (await client.get("/inbox-theme.js", headers=AUTH)).content_type == "text/javascript"

            message = {"body": "Please review the shared interface.", "authorize": True}
            response = await client.post("/messages", json=message, headers=AUTH)
            assert response.status == 403
            response = await client.post(
                "/messages", json=message, headers=AUTH | {"Origin": "https://other.invalid"}
            )
            assert response.status == 403
            assert all(call[0] != "inbox.send" for call in calls)

            origin = {"Origin": str(client.make_url("/").origin())}
            status = await client.get("/budget", headers=AUTH)
            budget = await status.json()
            assert budget["used_percent"] == 43 and "reset_credits" not in budget
            assert (await client.post("/budget", json={"speed": 0}, headers=AUTH)).status == 403
            assert (await client.post("/budget", json={"speed": 0}, headers=origin)).status == 401
            tuned = await client.post("/budget", json={"speed": 0}, headers=AUTH | origin)
            assert tuned.status == 200 and (await tuned.json())["speed_position"] == 0
            assert calls[-1] == ("budget.dial", {"speed": 0}, "human")
            response = await client.post("/messages", data=message["body"], headers=AUTH | origin)
            assert response.status == 415
            response = await client.post(
                "/messages", json={**message, "sender": "strategist"}, headers=AUTH | origin
            )
            assert response.status == 400
            response = await client.post("/messages", json=message, headers=AUTH | origin)
            assert response.status == 204
            assert calls[-1] == ("inbox.send", message, "human")

            response = await client.get("/messages", headers=AUTH)
            body = await response.text()
            assert "<strong>I’ll review it.</strong>" in body
            assert "<time datetime=" in body
            assert body.index("Please review") < body.index("I’ll review it.")
            response = await client.get("/messages?after=1", headers=AUTH)
            body = await response.text()
            assert 'data-message-id="2"' in body and "I’ll review it." in body
            assert "Please review" not in body
            assert calls[-1] == ("inbox.history", {"after": 1}, "human")
            response = await client.get("/messages?after=2", headers=AUTH)
            assert await response.text() == ""
            assert (await client.get("/messages?after=invalid", headers=AUTH)).status == 400
            response = await client.get("/", headers=AUTH)
            assert "I’ll review it." in await response.text()

    asyncio.run(verify())


def test_task_summary_is_a_read_only_system_message():
    async def verify():
        tasks = [
            {"id": "T001", "title": "Check USB", "owner": None, "status": "backlog",
             "description": "Check enumeration after reconnecting."},
            {"id": "T002", "title": "Recheck LEDs", "owner": "builder", "status": "assigned",
             "description": "Verify brightness with the new firmware."},
            {"id": "T003", "title": "Test <buttons>", "owner": "testing", "status": "stalled",
             "description": "Check short & long presses.", "reason": "Waiting for kit & cable"},
            {"id": "T004", "title": "Implement presets", "owner": "firmware", "status": "started",
             "description": "Save settings on reset. " + "More implementation detail. " * 10 + "Long ending."},
            {"id": "T005", "title": "Review startup", "owner": "reviewer", "status": "submitted",
             "description": "Check the startup time against the baseline."},
        ]
        for task in tasks:
            task["activity"] = "running" if task["status"] == "started" else task["status"]
            task["owner_state"] = "working" if task["activity"] == "running" else None
        tasks.append({
            "id": "T059", "title": "Check the restart", "owner": "builder", "status": "started",
            "activity": "paused", "owner_state": "error", "pause_reason": "Hold until reviewed.",
            "description": "Reproduce without a controller.",
        })
        queues = [
            {"seat": "testing", "count": 3, "task_ids": ["T003"], "reason": "Seat is handling another turn"},
            {"seat": "builder", "count": 1, "task_ids": [], "reason": "Seat in error"},
        ]

        async def dispatch(operation, details, actor):
            assert (operation, details, actor) == ("inbox.task_summary", {}, "human")
            return {"tasks": tasks, "queues": queues}

        async with TestClient(TestServer(create_inbox("Demo", PASSWORD, dispatch))) as client:
            assert (await client.get("/task-summary")).status == 401
            response = await client.get("/task-summary", headers=AUTH)
            assert response.status == 200
            body = await response.text()
            assert '<strong>TinyRig</strong>' in body and "data-message-id" not in body
            assert all(text in body for text in (
                "Queued tasks", "T001", "Check USB", "Backlog", "T002", "Recheck LEDs", "builder",
                "Check enumeration after reconnecting.", "Verify brightness with the new firmware.",
                "Stalled tasks", "T003", "Test &lt;buttons&gt;", "Waiting for kit &amp; cable",
                "Check short &amp; long presses.", "Running now", "T004", "firmware", "Save settings on reset.",
                "Awaiting review", "T005", "reviewer", "Check the startup time against the baseline.",
                "Queued messages by seat", "3 messages · Seat is handling another turn · T003",
                "1 message · Seat in error", 'href="session?seat=builder"', "Paused tasks", "Hold until reviewed.",
            ))
            assert body.count('class="task-description"') == 6
            assert "…" in body and "Long ending." not in body
            tasks.clear()
            response = await client.get("/task-summary", headers=AUTH)
            body = await response.text()
            assert "No open tasks." in body and "Queued messages by seat" in body

    asyncio.run(verify())


def test_objectives_shows_approval_and_compact_task_counts():
    async def verify():
        counts = {"queued": 2, "started": 1, "stalled": 1, "submitted": 1, "completed": 3}
        objectives = [
            {"id": "O002", "body": "Check the <start> button", "created_at": 2000, "counts": counts},
            {"id": "O001", "body": "Check controller mapping", "created_at": 1000,
             "counts": dict.fromkeys(counts, 0)},
        ]

        async def dispatch(operation, details, actor):
            assert (operation, details, actor) == ("inbox.objectives", {}, "human")
            return objectives

        async with TestClient(TestServer(create_inbox("Demo", PASSWORD, dispatch))) as client:
            assert (await client.get("/objectives")).status == 401
            response = await client.get("/objectives", headers=AUTH)
            body = await response.text()
            assert response.status == 200 and '<strong>TinyRig</strong>' in body
            assert body.index("O002") < body.index("O001")
            assert "Check the &lt;start&gt; button" in body and "Approved <time" in body
            assert "2 queued · 1 in progress · 1 stalled · 1 in review · 3 done" in body
            assert "No tasks yet" in body
            objectives.clear()
            response = await client.get("/objectives", headers=AUTH)
            assert "No approved objectives." in await response.text()

    asyncio.run(verify())


def test_markdown_preserves_formatting_and_disables_active_content():
    async def verify():
        script = "<script>alert(1)</script>"
        markdown = (
            "# Result\n\n- One\n- Two\n\n| Result |\n| --- |\n| Pass |\n\n"
            "```text\noutput\n```\n\n"
            "[Docs](https://example.test/) [Bad](javascript:alert%281%29)\n\n"
            "![Tracker](https://tracker.test/pixel)\n\n" + script
        )

        async def dispatch(_operation, _details, _actor):
            return [{"id": 1, "sender": "<img>", "body": markdown, "timestamp": 1.0}]

        async with TestClient(TestServer(create_inbox("Demo", PASSWORD, dispatch))) as client:
            response = await client.get("/messages", headers=AUTH)
            body = await response.text()
            assert "<h1>Result</h1>" in body
            assert "<li>One</li>" in body
            assert "<table>" in body
            assert '<pre><code class="language-text">' in body
            assert 'href="https://example.test/"' in body
            assert script not in body
            assert "&lt;script&gt;" in body
            assert '<a href="javascript:' not in body
            assert "<img" not in body

    asyncio.run(verify())


def test_inbox_requires_password_and_accepts_https_on_local_proxy():
    async def verify():
        async def dispatch(operation, details, actor):
            assert (operation, details, actor) == (
                "inbox.send", {"body": "Hello", "authorize": False}, "human"
            )

        with pytest.raises(ValueError, match="password"):
            create_inbox("Demo", "", dispatch)
        async with TestClient(TestServer(create_inbox("Demo", PASSWORD, dispatch))) as client:
            response = await client.post(
                "/messages",
                json={"body": "Hello", "authorize": False},
                headers=AUTH | {
                    "Host": "dev.tailnet.test",
                    "Origin": "https://dev.tailnet.test",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert response.status == 204

    asyncio.run(verify())

def test_inbox_standing_authorizations_editor(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "example"
    shutil.copytree(root / "examples/two-modules", repo)
    project = config.load(root / "factory.toml", repo / "project.toml")

    async def verify():
        engine = Engine(project, tmp_path / "project.db")
        try:
            async with TestClient(TestServer(create_inbox(project.name, PASSWORD, engine.dispatch))) as client:
                assert (await client.get("/standing")).status == 401
                assert (await client.post("/standing", data={"body": "Untrusted"}, headers=AUTH)).status == 403
                origin = {"Origin": str(client.make_url("/").origin())}
                response = await client.post("/standing", data={"body": "Use <test> & log."}, headers=AUTH | origin)
                assert response.status == 200 and str(response.url).endswith("/standing")
                assert "Use &lt;test&gt; &amp; log." in await response.text()
                response = await client.post("/standing", data={"body": "é" * 1025}, headers=AUTH | origin)
                assert response.status == 400 and "2048 bytes" in await response.text()
                assert (await engine.dispatch("standing.show", {}))["body"] == "Use <test> & log."
        finally:
            await engine.close()

    asyncio.run(verify())

def test_inbox_opens_read_only_paged_codex_sessions():
    async def verify():
        async def dispatch(operation, details, actor):
            assert actor == "human"
            if operation == "seat.list":
                return [{"name": "builder", "state": "error", "thread": "t2"}]
            assert operation == "context.session"
            assert details["seat"] == "builder"
            generation = details.get("generation", 2)
            return {
                "seat": "builder", "thread": f"t{generation}", "generation": generation, "generations": [1, 2],
                "state": "error" if generation == 2 else "archived",
                "next_cursor": "older&cursor" if "cursor" not in details else None,
                "turns": [{"id": "turn-1", "status": "failed", "error": "Provider error",
                           "entries": [{"label": "Codex", "text": "<script>unsafe</script>"}]}],
            }

        async with TestClient(TestServer(create_inbox("Demo", PASSWORD, dispatch))) as client:
            assert (await client.get("/session?seat=builder")).status == 401
            index = await (await client.get("/session", headers=AUTH)).text()
            assert 'href="session?seat=builder"' in index
            page = await (await client.get("/session?seat=builder", headers=AUTH)).text()
            assert "Provider error" in page and "&lt;script&gt;unsafe&lt;/script&gt;" in page
            assert 'cursor=older%26cursor' in page and "Generation 1" in page
            archive = await (await client.get("/session?seat=builder&generation=1", headers=AUTH)).text()
            assert "archived" in archive
            assert (await client.post("/session?seat=builder", headers=AUTH)).status == 405

    asyncio.run(verify())


def test_operator_can_read_queued_message_and_force_only_from_the_inbox():
    async def verify():
        calls = []
        message = {
            "id": 42, "sender": "usb_device", "recipient": "builder", "forced_at": None,
            "body": "Short preview.\n\n**Full details** <script>alert('unsafe')</script>",
            "delivery_wait": "Budget · Pacing wait", "earlier_id": None,
        }

        async def dispatch(operation, args, actor):
            calls.append((operation, args, actor))
            if operation == "inbox.queue":
                result = {"queued": [message]}
                if args.get("receipt") == 42:
                    result["receipt"] = {"id": 42, "state": "failed", "error": "Provider account limit"}
                return result
            assert operation == "queue.force"
            return {"id": args["id"], "state": "queued"}

        async with TestClient(TestServer(create_inbox("Toy project", PASSWORD, dispatch))) as client:
            response = await client.get("/queue", headers=AUTH)
            assert response.status == 200
            html = await response.text()
            assert "Usb Device → Builder" in html and "Short preview." in html
            assert "<strong>Full details</strong>" in html and "<script>alert" not in html
            assert "Force send" in html
            assert (await client.get("/queue")).status == 401
            assert (await client.post("/queue", data={"id": 42}, headers=AUTH)).status == 403
            origin = {"Origin": str(client.make_url("/").origin())}
            response = await client.post("/queue", data={"id": 42}, headers=AUTH | origin, allow_redirects=False)
            assert response.status == 303 and response.headers["Location"] == "queue?forced=42"
            assert calls[-1] == ("queue.force", {"id": 42}, "human")
            response = await client.get("/queue?forced=42", headers=AUTH)
            assert "Failed · Provider account limit" in await response.text()

    asyncio.run(verify())


def test_inbox_changes_model_for_next_turn_and_can_restore_defaults(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "example"
    shutil.copytree(root / "examples/two-modules", repo)
    project = replace(config.load(root / "factory.toml", repo / "project.toml"), local_inference=config.LocalInference(
        "http://127.0.0.1:39188/v1", 4, 131072, models=(("qwen4-local", ("low", "high")),),
    ))

    class ModelRuntime(FakeCodex):
        async def models(self):
            return {"test-model": {"label": "Test & model", "efforts": ["low", "medium"], "default": True}}

        async def turn(self, seat, thread, text, *, writable):
            self.selection = (seat.model, seat.effort)
            return await super().turn(seat, thread, text, writable=writable)

    async def verify():
        engine = Engine(project, tmp_path / "project.db", now=lambda: 1000)
        runtime = ModelRuntime(engine)
        await engine.open(runtime)
        try:
            await engine.dispatch("inbox.send", {"body": "Original settings."})
            await engine.step()
            previous = runtime.active["strategist"]
            async with TestClient(TestServer(create_inbox(project.name, PASSWORD, engine.dispatch))) as client:
                path = "/seat-models?seat=strategist"
                assert (await client.get(path)).status == 401
                page = await client.get("/seat-models", headers=AUTH)
                body = await page.text()
                assert "Test &amp; model · medium" in body
                for seat in project.seats:
                    assert f'id="seat-{seat}"' in body
                assert "<th>Model</th><th>Reasoning</th>" in body
                assert (await client.post(path, data={"choice": "test-model|medium"}, headers=AUTH)).status == 403
                headers = AUTH | {"Origin": str(client.make_url("/").origin())}
                assert (await client.post(path, data={"choice": "test-model|invalid"}, headers=headers)).status == 400
                page = await client.post(path, data={"choice": "test-model|medium"}, headers=headers)
                assert page.status == 200 and "Saved for the next turn" in await page.text()
                assert runtime.active["strategist"] is previous
                await engine.dispatch("inbox.send", {"body": "Next settings."})
                await runtime.complete("strategist")
                assert runtime.selection == ("test-model", "medium")
                assert runtime.active["strategist"].thread == previous.thread
                saved = Engine(project, tmp_path / "project.db")
                try:
                    assert saved.effective_seat("strategist").model == "test-model"
                finally:
                    await saved.close()
                page = await client.post(path, data={"choice": "test-model|medium", "reset": "1"}, headers=headers)
                assert page.status == 200
                assert engine.effective_seat("strategist").effort == project.seats["strategist"].effort
                assert "Local · qwen4-local" in body
                other = next(seat for seat in project.seats if seat != "strategist")
                path = "/seat-models?seat=" + other
                page = await client.post(path, data={"choice": "local|qwen4-local|medium"}, headers=headers)
                assert page.status == 400
                page = await client.post(path, data={"choice": "local|qwen4-local|high"}, headers=headers)
                assert page.status == 200 and engine.effective_seat(other).local
                assert engine.effective_seat(other).effort == "high"
                page = await client.post(path, data={"choice": "cloud|test-model|medium"}, headers=headers)
                assert page.status == 200 and not engine.effective_seat(other).local
        finally:
            await engine.close()

    asyncio.run(verify())
