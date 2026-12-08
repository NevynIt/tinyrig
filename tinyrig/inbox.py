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
    "inbox-dials.js": "text/javascript",
    "inbox-theme.js": "text/javascript",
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
        classes = "message you" if human else "message"
        parts.append(f'<article class="{classes}" data-message-id="{int(message["id"])}">')
        parts.append(
            f'<header><strong>{escape(name)}</strong>'
            f'<time datetime="{timestamp.isoformat()}">{timestamp:%b %d, %H:%M} UTC</time>'
            '</header><div class="markdown">'
            f'{MARKDOWN.render(message["body"])}</div></article>'
        )
    return "".join(parts)


def _render_activity(activity: dict[str, Any]) -> dict[str, str]:
    dots = []
    details = []
    colors = {
        "strategist": "coordination", "project_manager": "coordination", "architect": "coordination",
        "implementer": "engineering", "builder": "engineering", "integrator": "engineering",
        "testing": "verification", "reviewer": "verification", "ux": "verification",
        "researcher": "research", "documentation": "research", "continuous_improvement": "research",
        "hardware_evidence": "hardware",
    }
    for seat in activity["working_details"]:
        name = escape(seat["name"].replace("_", " ").replace("-", " ").title())
        color = colors.get(seat["template"], "other")
        dot = f'<i class="seat-dot {color}" aria-hidden="true"></i>'
        dots.append(dot)
        task = f'{escape(seat["task_id"])} · {escape(seat["title"])}' if seat["task_id"] else "Working"
        details.append(f"<li>{dot}<div><strong>{name}</strong><span>{task}</span></div></li>")
    if not activity["connected"]:
        details.append("<li>Codex disconnected</li>")
    elif not dots:
        details.append("<li>No seats working</li>")

    for key, singular, plural in (
        ("queued", "seat queued", "seats queued"),
        ("budget_waiting", "seat waiting on budget", "seats waiting on budget"),
        ("unavailable", "seat needs attention", "seats need attention"),
        ("open_tasks", "open task", "open tasks"),
        ("stalled_tasks", "task stalled", "tasks stalled"),
    ):
        count = activity[key]
        if count:
            details.append(f"<li>{count} {singular if count == 1 else plural}</li>")
    return {"dots": "".join(dots), "details": "".join(details)}


def _render_page(project: str, history: str, activity: dict[str, str]) -> str:
    project = escape(project)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{project} · TinyRig Inbox</title>
  <script src="/inbox-theme.js"></script>
  <link rel="stylesheet" href="/inbox.css">
  <script src="/inbox.js" type="module"></script>
</head>
<body>
  <main>
    <header class="top">
      <h1>{project}</h1>
      <details id="activity">
        <summary id="activity-dots" aria-label="Seat activity">{activity["dots"]}</summary>
        <ul id="activity-list" class="inbox-panel">{activity["details"]}</ul>
      </details>
      <details id="budget">
        <summary id="allowance" aria-label="Allowance">
          <svg width="29" height="29" viewBox="0 0 30 30" aria-hidden="true">
            <circle class="ring-base" cx="15" cy="15" r="11"/>
            <circle id="allowance-arc" class="ring-left" cx="15" cy="15" r="11" pathLength="100"
                    stroke-dasharray="0 100" transform="rotate(-90 15 15)"/>
            <circle class="ring-center" cx="15" cy="15" r="2.4"/>
          </svg>
        </summary>
        <section class="inbox-panel budget-panel" aria-label="Allowance and burn rate">
          <div class="dial-face">
            <svg id="dial-graphic" viewBox="0 0 270 211" aria-hidden="true">
              <g id="dial-ticks"></g>
              <path id="usage-track" class="usage-track"/>
              <path id="used-arc" class="used-arc"/>
              <path id="keep-track" class="keep-track"/>
              <path id="keep-arc" class="keep-arc"/>
              <line id="plan-marker" class="plan-marker"/>
              <circle id="speed-handle" r="6.8" class="speed-handle"/>
              <circle id="keep-handle" r="6.2" class="keep-handle"/>
            </svg>
            <div class="dial-reading"><strong id="remaining">–</strong><span>left</span><output id="dial-state">Loading allowance</output></div>
            <input id="dial-speed" type="range" min="0" max="100" value="50" aria-label="Burn rate, outer dial" disabled>
            <input id="dial-target" type="range" min="0" max="100" value="0" step="any"
                   aria-label="Percentage to keep at reset, inner dial" disabled>
            <span class="dial-slow">Stop</span><span class="dial-fast">Use now</span>
          </div>
          <div class="dial-legend">
            <span><i class="used-swatch"></i> Used <strong id="budget-used">–</strong></span>
            <span><i class="plan-swatch"></i> Plan <strong id="budget-plan">–</strong></span>
            <span><i class="keep-swatch"></i> Keep at reset <output id="budget-target">–</output></span>
          </div>
        </section>
      </details>
      <button id="theme" type="button" aria-label="Switch to dark theme" hidden>☾</button>
      <button id="refresh" type="button" aria-label="Refresh Inbox">↻</button>
    </header>
    <section id="history" class="history" role="log" aria-label="Message history" tabindex="0">{history}</section>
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
        status = await dispatch("inbox.activity", {}, "human")
        return web.Response(
            text=_render_page(project, _render_history(messages), _render_activity(status)),
            content_type="text/html",
        )

    async def activity(_request: web.Request) -> web.Response:
        status = await dispatch("inbox.activity", {}, "human")
        return web.json_response(_render_activity(status))

    def budget_response(status: dict) -> web.Response:
        public = (
            "speed_position", "target_remaining_percent", "remaining_percent", "ideal_used_percent",
            "pacing_elapsed_fraction", "available_now_percent", "reason",
        )
        return web.json_response({key: status.get(key) for key in public})

    async def budget(_request: web.Request) -> web.Response:
        return budget_response(await dispatch("budget.status", {}, "human"))

    async def adjust_budget(request: web.Request) -> web.Response:
        if not _same_origin(request):
            raise web.HTTPForbidden(text="Adjust the dials from the Inbox page.")
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Dial adjustments use JSON.")
        try:
            args = await request.json()
            status = await dispatch("budget.dial", args, "human")
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        return budget_response(status)

    async def history(request: web.Request) -> web.Response:
        cursor = request.query.get("after")
        try:
            args = {} if cursor is None else {"after": int(cursor)}
            messages = await dispatch("inbox.history", args, "human")
        except ValueError as error:
            raise web.HTTPBadRequest(text="Invalid message cursor.") from error
        markup = _render_history(messages) if messages or cursor is None else ""
        return web.Response(text=markup, content_type="text/html")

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
    app.router.add_get("/activity", activity)
    app.router.add_get("/budget", budget)
    app.router.add_post("/budget", adjust_budget)
    app.router.add_get("/messages", history)
    app.router.add_post("/messages", send)
    app.router.add_get(r"/{file:inbox\.css|inbox\.js|inbox-dials\.js|inbox-theme\.js}", static)
    return app


async def start_inbox(project: str, port: int, password: str, dispatch: Dispatch, *,
                      host: str = "127.0.0.1") -> web.AppRunner:
    runner = web.AppRunner(create_inbox(project, password, dispatch), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, host=host, port=port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
