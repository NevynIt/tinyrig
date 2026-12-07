import asyncio
from base64 import b64encode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tinyrig.inbox import create_inbox

PASSWORD = "test-inbox-password"
AUTH = {"Authorization": "Basic " + b64encode(f"operator:{PASSWORD}".encode()).decode()}


def test_authenticated_inbox_exchanges_messages_with_router():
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
                        "remaining_percent": 57, "reset_credits": ["private"]}
            messages.extend(
                [
                    {"id": 1, "sender": "human", "body": details["body"], "timestamp": 1.0},
                    {"id": 2, "sender": "strategist", "body": "**I’ll review it.**", "timestamp": 2.0},
                ]
            )

        async with TestClient(TestServer(create_inbox("Project & partner", PASSWORD, dispatch))) as client:
            response = await client.get("/")
            assert response.status == 401
            assert response.headers["WWW-Authenticate"].startswith("Basic ")
            assert response.headers["Cache-Control"] == "no-store"
            assert not calls

            response = await client.get("/", headers=AUTH)
            assert response.status == 200
            page = await response.text()
            assert "Project &amp; partner" in page
            assert 'id="theme"' in page and 'src="/inbox-theme.js"' in page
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
            assert "reset_credits" not in await status.json()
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
