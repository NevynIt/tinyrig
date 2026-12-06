"""The authenticated operator conversation over a loopback HTTP listener."""

import hmac
import os
from base64 import b64decode
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from html import escape
from importlib.resources import files
from typing import Any

from aiohttp import web
from markdown_it import MarkdownIt

Dispatch = Callable[[str, dict[str, Any], str], Awaitable[Any]]
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
STATIC = {
    "inbox.css": "text/css",
    "inbox.js": "text/javascript",
}
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def _render_history(messages: list[dict[str, Any]]) -> str:
    if not messages:
        return '<p class="empty">Send a message to the Strategist to begin.</p>'
    parts = []
    for message in messages:
        sender = message["sender"]
        human = sender == "human"
        name = "You" if human else sender.replace("_", " ").replace("-", " ").title()
        timestamp = datetime.fromtimestamp(message["timestamp"], UTC)
        parts.append(
            '<article class="message you">' if human else '<article class="message">'
        )
        parts.append(
            f'<header><strong>{escape(name)}</strong>'
            f'<time datetime="{timestamp.isoformat()}">{timestamp:%b %d, %H:%M} UTC</time>'
            '</header><div class="markdown">'
            f'{MARKDOWN.render(message["body"])}</div></article>'
        )
    return "".join(parts)


def _render_page(project: str, history: str) -> str:
    project = escape(project)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{project} · TinyRig Inbox</title>
  <link rel="stylesheet" href="/inbox.css">
  <script src="/inbox.js" type="module"></script>
</head>
<body>
  <main>
    <header class="top">
      <div>
        <p>TinyRig Inbox</p>
        <h1>{project}</h1>
      </div>
      <button id="refresh" type="button">Refresh</button>
    </header>
    <section id="history" class="history" aria-label="Message history" tabindex="0">{history}</section>
    <form id="compose">
      <label for="message">Message to the Strategist</label>
      <textarea id="message" rows="3" required></textarea>
      <div class="actions">
        <label class="authorize"><input id="authorize" type="checkbox"> Authorize work described in this message</label>
        <button class="send" type="submit">Send</button>
      </div>
      <p id="status" role="status"></p>
      <noscript>Enable JavaScript to send and refresh messages.</noscript>
    </form>
  </main>
</body>
</html>"""


def _same_origin(request: web.Request) -> bool:
    # A loopback reverse proxy can terminate HTTPS before forwarding the request.
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme)
    return (
        scheme in {"http", "https"}
        and request.headers.get("Origin") == f"{scheme}://{request.host}"
        and request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
    )


def _authenticated(header: str, expected: bytes) -> bool:
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        supplied = b64decode(encoded.strip(), validate=True)
    except ValueError:
        return False
    return hmac.compare_digest(supplied, expected)


def create_inbox(project: str, password: str, dispatch: Dispatch) -> web.Application:
    if not password:
        raise ValueError("An Inbox password is required")
    username = os.environ.get("TINYRIG_INBOX_USERNAME", "operator")
    expected_credentials = f"{username}:{password}".encode("utf-8")

    @web.middleware
    async def authenticate(request: web.Request, handler: Callable):
        if not _authenticated(request.headers.get("Authorization", ""), expected_credentials):
            response = web.Response(
                status=401,
                text="TinyRig Inbox requires operator authentication.",
                headers={"WWW-Authenticate": 'Basic realm="TinyRig Inbox", charset="UTF-8"'},
            )
        else:
            try:
                response = await handler(request)
            except web.HTTPException as error:
                error.headers.update(SECURITY_HEADERS)
                raise
        response.headers.update(SECURITY_HEADERS)
        return response

    async def home(_request: web.Request) -> web.Response:
        messages = await dispatch("inbox.history", {}, "human")
        return web.Response(text=_render_page(project, _render_history(messages)), content_type="text/html")

    async def history(_request: web.Request) -> web.Response:
        messages = await dispatch("inbox.history", {}, "human")
        return web.Response(text=_render_history(messages), content_type="text/html")

    async def send(request: web.Request) -> web.Response:
        if not _same_origin(request):
            raise web.HTTPForbidden(text="Send messages from the Inbox page.")
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Inbox messages use JSON.")
        try:
            message = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid message JSON.") from None
        if (
            not isinstance(message, dict)
            or message.keys() != {"body", "authorize"}
            or not isinstance(message["body"], str)
            or not message["body"].strip()
            or not isinstance(message["authorize"], bool)
        ):
            raise web.HTTPBadRequest(text="Provide a message and an authorization choice.")
        try:
            await dispatch("inbox.send", message, "human")
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        return web.Response(status=204)

    async def static(request: web.Request) -> web.Response:
        name = request.match_info["file"]
        source = files("tinyrig").joinpath("static", name).read_text(encoding="utf-8")
        return web.Response(text=source, content_type=STATIC[name])

    app = web.Application(client_max_size=128 * 1024, middlewares=[authenticate])
    app.router.add_get("/", home)
    app.router.add_get("/messages", history)
    app.router.add_post("/messages", send)
    app.router.add_get(r"/{file:inbox\.css|inbox\.js}", static)
    return app


async def start_inbox(project: str, port: int, password: str, dispatch: Dispatch) -> web.AppRunner:
    runner = web.AppRunner(create_inbox(project, password, dispatch), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, host="127.0.0.1", port=port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
