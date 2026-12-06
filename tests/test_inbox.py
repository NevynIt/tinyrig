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
                return messages
            messages.extend(
                [
                    {"sender": "human", "body": details["body"], "timestamp": 1.0},
                    {"sender": "strategist", "body": "**I’ll review it.**", "timestamp": 2.0},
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
            assert "Project &amp; partner" in await response.text()
            assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
            assert calls == [("inbox.history", {}, "human")]
            assert (await client.get("/inbox.css", headers=AUTH)).content_type == "text/css"
            assert (await client.get("/inbox.js", headers=AUTH)).content_type == "text/javascript"

            message = {"body": "Please review the shared interface.", "authorize": True}
            response = await client.post("/messages", json=message, headers=AUTH)
            assert response.status == 403
            response = await client.post(
                "/messages", json=message, headers=AUTH | {"Origin": "https://other.invalid"}
            )
            assert response.status == 403
            assert all(call[0] == "inbox.history" for call in calls)

            origin = {"Origin": str(client.make_url("/").origin())}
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
            return [{"sender": "<img>", "body": markdown, "timestamp": 1.0}]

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
