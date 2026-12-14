"""The authenticated operator conversation over a loopback HTTP listener."""

import hmac
import os
from base64 import b64decode
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from html import escape
from importlib.resources import files
from textwrap import shorten
from typing import Any
from urllib.parse import urlencode

from aiohttp import web
from markdown_it import MarkdownIt

Dispatch = Callable[[str, dict[str, Any], str], Awaitable[Any]]
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
STATIC = {
    "inbox.css": "text/css",
    "inbox.js": "text/javascript",
    "inbox-dials.js": "text/javascript",
    "inbox-budget-history.js": "text/javascript",
    "inbox-theme.js": "text/javascript",
}
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}


def _sender_name(sender: str) -> str:
    return "You" if sender == "human" else sender.replace("_", " ").replace("-", " ").title()


def _render_history(messages: list[dict[str, Any]]) -> str:
    if not messages:
        return '<p class="empty">Send a message to begin.</p>'
    parts = []
    for message in messages:
        sender = message["sender"]
        human = sender == "human"
        name = _sender_name(sender)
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


def _session_link(seat: str, label: str | None = None, **query) -> str:
    href = "session?" + urlencode({"seat": seat, **query})
    return f'<a href="{escape(href)}">{escape(label or seat)}</a>'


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
        name = seat["name"].replace("_", " ").replace("-", " ").title()
        color = colors.get(seat["template"], "other")
        dot = f'<i class="seat-dot {color}" aria-hidden="true"></i>'
        dots.append(dot)
        task = f'{escape(seat["task_id"])} · {escape(seat["title"])}' if seat["task_id"] else "Working"
        details.append(f"<li>{dot}<div><strong>{_session_link(seat['name'], name)}</strong><span>{task}</span></div></li>")
    if not activity["connected"]:
        details.append("<li>Codex disconnected</li>")
    elif not dots:
        details.append("<li>No seats working</li>")

    for key, singular, plural in (
        ("queued", "seat queued", "seats queued"),
        ("held_messages", "message on hold", "messages on hold"),
        ("uncertain_messages", "delivery uncertain", "deliveries uncertain"),
        ("recovering", "seat recovering", "seats recovering"),
        ("budget_waiting", "seat waiting on budget", "seats waiting on budget"),
        ("unavailable", "seat needs attention", "seats need attention"),
        ("open_tasks", "open task", "open tasks"),
        ("stalled_tasks", "task stalled", "tasks stalled"),
    ):
        count = activity.get(key, 0)
        if count:
            details.append(f"<li>{count} {singular if count == 1 else plural}</li>")
    return {"dots": "".join(dots), "details": "".join(details)}


def _render_task_summary(tasks: list[dict], queues: list[dict], issues: list[dict]) -> str:
    timestamp = datetime.now(UTC)
    parts = ['<article class="message task-summary" tabindex="-1">',
             f'<header><strong>TinyRig</strong><time datetime="{timestamp.isoformat()}">{timestamp:%H:%M:%S} UTC</time>'
             '</header><div class="markdown">']
    if not tasks:
        parts.append("<p>No open tasks.</p>")
    for heading, statuses in (
        ("Running now", ("running",)),
        ("Paused tasks", ("paused",)),
        ("Waiting for a turn", ("waiting",)),
        ("Seat unavailable", ("blocked",)),
        ("Queued tasks", ("assigned", "backlog")),
        ("Stalled tasks", ("stalled",)),
        ("Awaiting review", ("submitted",)),
    ):
        group = [task for task in tasks if task["activity"] in statuses]
        if not group:
            continue
        parts.append(f"<h2>{heading}</h2><ul>")
        for task in group:
            owner = task["owner"]
            parts.append(f'<li><strong>{escape(task["id"])}</strong> · {escape(task["title"])}')
            if owner:
                parts.append(f" · {_session_link(owner)}")
                if task["owner_state"] == "error":
                    parts.append(" · Seat in error")
            if task["activity"] == "waiting" and task["owner_state"] == "working":
                parts.append(" · Seat working on another turn")
            if task["status"] == "backlog" and not owner:
                parts.append(" · Backlog")
            reason = task.get("pause_reason") if task["activity"] == "paused" else task.get("reason")
            if reason:
                parts.append(f'<span class="task-reason">{escape(reason)}</span>')
            description = shorten(task.get("next_step") or task["description"], width=180, placeholder="…")
            parts.append(f'<span class="task-description">{escape(description)}</span></li>')
        parts.append("</ul>")
    if queues:
        parts.append('<h2>Queued messages by seat</h2><p><a href="queue">Read queued messages</a></p><ul>')
        for queue in queues:
            count = queue["count"]
            detail = f"{count} {'message' if count == 1 else 'messages'} · {queue['reason']}"
            if queue["task_ids"]:
                detail += " · " + ", ".join(queue["task_ids"])
            parts.append(f'<li><strong>{_session_link(queue["seat"])}</strong> · {escape(detail)}</li>')
        parts.append("</ul>")
    if issues:
        parts.append("<h2>Deliveries needing attention</h2><ul>")
        for issue in issues:
            label = f'Message {issue["id"]} · {issue["seat"]}'
            query = {"generation": issue["generation"]} if issue["generation"] else {}
            status = "Codex blocked the turn" if issue["state"] == "blocked" else "Delivery uncertain"
            task = f' · {escape(issue["task_id"])}' if issue["task_id"] else ""
            parts.append(f'<li>{_session_link(issue["seat"], label, **query)} · {status}{task}</li>')
        parts.append("</ul>")
    parts.append("</div></article>")
    return "".join(parts)


def _render_objectives(objectives: list[dict]) -> str:
    parts = ['<article class="message objective-summary" tabindex="-1">',
             '<header><strong>TinyRig</strong></header>',
             '<div class="markdown"><h2>Approved objectives</h2>']
    if not objectives:
        parts.append("<p>No approved objectives.</p>")
    stages = {"queued": "queued", "started": "in progress", "stalled": "stalled",
              "submitted": "in review", "completed": "done", "failed": "failed", "obsolete": "OBE"}
    for objective in objectives:
        timestamp = datetime.fromtimestamp(objective["created_at"], UTC)
        counts = objective["counts"]
        progress = " · ".join(f"{counts[key]} {label}" for key, label in stages.items() if counts.get(key))
        scope = shorten(objective["body"], width=180, placeholder="…")
        parts.append(
            f'<section><header><strong>{escape(objective["id"])}</strong>'
            f'<span>Approved <time datetime="{timestamp.isoformat()}">{timestamp:%b %d, %H:%M} UTC</time></span>'
            f'</header><p>{escape(scope)}</p><p class="objective-progress">{progress or "No tasks yet"}</p></section>'
        )
    parts.append("</div></article>")
    return "".join(parts)


def _render_page(project: str, history: str, activity: dict[str, str], inbox_seat: str) -> str:
    project = escape(project)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{project} · TinyRig Inbox</title>
  <script src="inbox-theme.js"></script>
  <link rel="stylesheet" href="inbox.css">
  <script src="inbox.js" type="module"></script>
</head>
<body>
  <main>
    <header class="top">
      <h1>{project}</h1>
      <details id="activity">
        <summary id="activity-dots" aria-label="Seat activity">{activity["dots"]}</summary>
        <div class="inbox-panel">
          <ul id="activity-list">{activity["details"]}</ul>
          <a data-snapshot="task-summary" href="task-summary">Tell me more</a>
          <a href="queue">Queued messages</a>
          <a data-snapshot="objective-summary" href="objectives">Objectives</a>
          <a href="standing">Standing authorizations</a>
          <a href="session">Codex sessions</a>
          <a href="seat-models">Models and reasoning</a>
        </div>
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
            <button type="button" class="dial-detent" id="dial-linear" aria-label="Set linear pacing"
                    aria-pressed="false" title="Linear pacing" disabled></button>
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
          <p class="budget-reset">Next allowance reset <time id="budget-reset">–</time></p>
          <figure class="budget-history">
            <figcaption>Last 24 hours · 15-minute samples</figcaption>
            <canvas id="budget-history" width="600" height="270" tabindex="0"
                    role="img" aria-label="Turns per minute and allowance left over time"></canvas>
            <div class="history-legend"><span>Turns/min</span><span>Allowance left</span><span>Linear baseline</span><span>Dial plan</span></div>
            <output id="budget-history-detail">Loading history…</output>
          </figure>
        </section>
      </details>
      <button id="theme" type="button" aria-label="Switch to dark theme" hidden>☾</button>
      <button id="refresh" type="button" aria-label="Refresh Inbox">↻</button>
    </header>
    <section id="history" class="history" role="log" aria-label="Message history" tabindex="0">{history}</section>
    <form id="compose">
      <label for="message">Message to {escape(_sender_name(inbox_seat))}</label>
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


def _session_page(title: str, content: str) -> web.Response:
    return web.Response(text=f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} · TinyRig</title>
  <script src="inbox-theme.js"></script>
  <link rel="stylesheet" href="inbox.css">
</head>
<body>
  <main>
    <header class="top"><h1>{escape(title)}</h1><a href="./">Back to Inbox</a></header>
    <section class="history">{content}</section>
  </main>
</body>
</html>""", content_type="text/html")


def _render_queue(page: dict, error: str = "") -> web.Response:
    parts = ['<p>Force send overrides TinyRig’s budget hold for one message. Codex still enforces its account limits.</p>']
    if receipt := page.get("receipt"):
        state = escape(receipt["state"].capitalize())
        detail = f' · {escape(receipt["error"])}' if receipt["error"] else ""
        parts.append(f'<p role="status">Force send for message #{int(receipt["id"])} · {state}{detail}</p>')
    if error:
        parts.append(f'<p role="alert">{escape(error)}</p>')
    for message in page["queued"]:
        mid = int(message["id"])
        sender = escape(_sender_name(message["sender"]))
        recipient = escape(_sender_name(message["recipient"]))
        preview = escape(shorten(message["body"], width=110, placeholder="…"))
        status = escape(message["delivery_wait"])
        parts.append(
            f'<details class="message queue-entry" id="queued-{mid}">'
            f'<summary><strong>{sender} → {recipient}</strong> · #{mid}'
            f'<span class="task-description">{preview}</span><span class="task-reason">{status}</span></summary>'
            f'<div class="markdown">{MARKDOWN.render(message["body"])}</div>'
        )
        if message.get("earlier_id"):
            parts.append(f'<p>Message #{int(message["earlier_id"])} from this sender goes first.</p>')
        elif message.get("forced_at") is not None:
            parts.append('<p role="status">Force send requested.</p>')
        elif message.get("force_available", True):
            parts.append(
                '<form method="post" action="queue">'
                f'<input type="hidden" name="id" value="{mid}">'
                '<button type="submit">Force send</button></form>'
            )
        parts.append("</details>")
    if not page["queued"]:
        parts.append('<p class="empty">The queue is empty.</p>')
    links = []
    for key, label in (("previous_offset", "Previous page"), ("next_offset", "Next page")):
        offset = page.get(key)
        if offset is not None:
            links.append(f'<a href="queue?offset={int(offset)}">{label}</a>')
    if links:
        parts.append(f'<nav aria-label="Queue pages">{" · ".join(links)}</nav>')
    response = _session_page("Queued messages", "".join(parts))
    if error:
        response.set_status(400)
    return response


def _render_session(view: dict) -> str:
    name = view["seat"]
    parts = ['<nav aria-label="Seat sessions"><a href="session">All seats</a>']
    for generation in reversed(view["generations"]):
        label = f"Generation {generation}"
        current = generation == view["generation"]
        link = f'<strong aria-current="page">{label}</strong>' if current else _session_link(name, label, generation=generation)
        parts.append(" · " + link)
    parts.append(f'</nav><p>{escape(view["state"])} · <code>{escape(view["thread"])}</code></p>')
    if view.get("unavailable"):
        parts.append(f'<p role="status">{escape(view["unavailable"])}</p>')
    elif not view["turns"]:
        parts.append("<p>No recorded turns.</p>")
    for turn in view["turns"]:
        parts.append(f'<article class="message"><header><strong>{escape(turn["status"].capitalize())}</strong></header>')
        if turn["error"]:
            parts.append(f'<p>{escape(turn["error"])}</p>')
        for entry in turn["entries"]:
            parts.append(f'<p><strong>{escape(entry["label"])}</strong></p>'
                         f'<div class="task-reason">{escape(entry["text"])}</div>')
        parts.append("</article>")
    if view["next_cursor"]:
        previous = _session_link(name, "Older turns", generation=view["generation"], cursor=view["next_cursor"])
        parts.append(f"<p>{previous}</p>")
    return "".join(parts)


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


def create_inbox(project: str, password: str, dispatch: Dispatch, *, inbox_seat: str = "strategist") -> web.Application:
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
            text=_render_page(project, _render_history(messages), _render_activity(status), inbox_seat),
            content_type="text/html",
        )

    async def activity(_request: web.Request) -> web.Response:
        status = await dispatch("inbox.activity", {}, "human")
        return web.json_response(_render_activity(status))

    async def task_summary(_request: web.Request) -> web.Response:
        summary = await dispatch("inbox.task_summary", {}, "human")
        return web.Response(
            text=_render_task_summary(summary["tasks"], summary["queues"], summary.get("issues", [])),
            content_type="text/html",
        )

    async def objectives(_request: web.Request) -> web.Response:
        approved = await dispatch("inbox.objectives", {}, "human")
        return web.Response(text=_render_objectives(approved), content_type="text/html")

    async def queue(request: web.Request) -> web.Response:
        try:
            args = {"offset": int(request.query.get("offset", "0"))}
            if "forced" in request.query:
                args["receipt"] = int(request.query["forced"])
            page = await dispatch("inbox.queue", args, "human")
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        return _render_queue(page)

    async def force_queue(request: web.Request) -> web.Response:
        if not _same_origin(request):
            raise web.HTTPForbidden(text="Force a delivery from the Inbox queue.")
        form = await request.post()
        try:
            message_id = int(str(form.get("id", "")))
        except ValueError as exc:
            raise web.HTTPBadRequest(text="Choose a queued message.") from exc
        try:
            await dispatch("queue.force", {"id": message_id}, "human")
        except ValueError as exc:
            page = await dispatch("inbox.queue", {}, "human")
            return _render_queue(page, error=str(exc))
        raise web.HTTPSeeOther(location=f"queue?forced={message_id}")

    async def seat_models(request: web.Request) -> web.Response:
        seat = request.query.get("seat")
        args = {} if seat is None else {"seat": seat}
        saved = ""
        try:
            if request.method == "POST":
                if not _same_origin(request):
                    raise web.HTTPForbidden(text="Change seat models from the Inbox.")
                form = await request.post()
                if "reset" in form:
                    provider, model, effort = "cloud", "", ""
                else:
                    choice = str(form.get("choice", "")).split("|")
                    if len(choice) == 2:
                        choice.insert(0, "cloud")
                    if len(choice) != 3:
                        raise ValueError("Choose a model and reasoning level.")
                    provider, model, effort = choice
                settings = await dispatch("seat.models.set", args | {
                    "provider": provider, "model": model, "effort": effort,
                }, "human")
                current = next(row for row in settings["seats"] if row["name"] == settings["seat"])
                if not current.get("pending_model"):
                    saved = '<p role="status">Saved for the next turn.</p>'
            else:
                settings = await dispatch("seat.models", args, "human")
        except ValueError as exc:
            response = _session_page("Models and reasoning", f'<p role="alert">{escape(str(exc))}</p>'
                                     '<p><a href="seat-models">Back to model settings</a></p>')
            response.set_status(400)
            return response
        catalogue = settings["catalogue"]
        local_catalogue = settings.get("local_catalogue", {})
        models = [(provider, key, entry) for provider, options in (("cloud", catalogue), ("local", local_catalogue))
                  for key, entry in options.items()]
        rows = []
        for current in settings["seats"]:
            name = escape(current["name"])
            model = escape(current["model"] or "Codex default")
            effort = escape(current["effort"])
            edit = ""
            provider = escape(current.get("provider", "cloud"))
            selected = current.get("pending_model") or current
            if models:
                groups = []
                for source, key, entry in models:
                    options = []
                    for level in entry["efforts"]:
                        chosen = " selected" if (source, key, level) == (
                            selected.get("provider"), selected["model"], selected["effort"],
                        ) else ""
                        options.append(f'<option value="{escape(source + "|" + key + "|" + level)}"{chosen}>'
                                       f'{escape(entry["label"])} · {escape(level)}</option>')
                    title = escape(f"{source.title()} · {entry['label']}")
                    groups.append(f'<optgroup label="{title}">{"".join(options)}</optgroup>')
                edit = f"""
                  <details>
                    <summary aria-label="Edit model settings for {name}">Edit</summary>
                    <form method="post" action="seat-models?seat={name}#seat-{name}">
                      <label for="model-{name}">Model and reasoning level</label>
                      <select id="model-{name}" name="choice" required>
                        <option value="">Choose a model and level</option>{"".join(groups)}
                      </select>
                      <button class="send" type="submit">Save</button>
                      <button type="submit" name="reset" value="1" formnovalidate>Use factory settings</button>
                    </form>
                  </details>"""
            receipt = saved if current["name"] == settings["seat"] else ""
            if pending := current.get("pending_model"):
                target = escape(f"{pending['provider']} · {pending['model'] or 'Codex default'} · {pending['effort']}")
                state = (f"Handoff failed: {escape(current['rotation_error'] or 'Retry the selection.')}"
                         if current["rotation"] == "failed" else "Provider handoff pending")
                receipt = f'<p role="status">{state} · {target}</p>'
            rows.append(f'<tr id="seat-{name}"><th scope="row">{name}</th><td>{model} <small>({provider})</small></td>'
                        f'<td>{effort}</td><td>{edit}{receipt}</td></tr>')
        status = '<p>The cloud model list is temporarily unavailable.</p>' if not catalogue else ""
        return _session_page("Models and reasoning", f"""
          {status}
          <p>Model and reasoning changes apply on the next turn. Switching providers starts a fresh session through a handoff.</p>
          <div class="markdown"><table>
            <thead><tr><th>Seat</th><th>Model</th><th>Reasoning</th><th>Settings</th></tr></thead>
            <tbody>{"".join(rows)}</tbody>
          </table></div>
        """)

    async def session(request: web.Request) -> web.Response:
        seat = request.query.get("seat")
        if seat is None:
            rows = await dispatch("seat.list", {}, "human")
            links = [f'<li>{_session_link(row["name"])} · {escape(row["state"])}</li>'
                     for row in rows if row["thread"] or row.get("generation")]
            content = f'<ul>{"".join(links)}</ul>' if links else "<p>No seats have started a session.</p>"
            return _session_page("Codex sessions", content)
        args: dict[str, Any] = {"seat": seat}
        try:
            if "generation" in request.query:
                args["generation"] = int(request.query["generation"])
            if "cursor" in request.query:
                args["cursor"] = request.query["cursor"]
            view = await dispatch("context.session", args, "human")
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        return _session_page(f"Codex session · {seat}", _render_session(view))

    def standing_page(body: str, max_bytes: int, error: str = "") -> web.Response:
        alert = f'<p role="alert">{escape(error)}</p>' if error else ""
        return web.Response(text=f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Standing authorizations · {escape(project)}</title>
  <script src="inbox-theme.js"></script>
  <link rel="stylesheet" href="inbox.css">
</head>
<body>
  <main>
    <header class="top"><h1>Standing authorizations</h1><a href="./">Back to Inbox</a></header>
    <form method="post" action="standing" id="compose">
      <label for="standing-body">Decisions the team should use within approved objectives</label>
      <textarea id="standing-body" name="body" rows="8" maxlength="{max_bytes}">{escape(body)}</textarea>
      <p>Keep this list current and within {max_bytes:,} bytes.</p>
      {alert}
      <div class="actions"><button class="send" type="submit">Save authorizations</button></div>
    </form>
  </main>
</body>
</html>""", status=400 if error else 200, content_type="text/html")

    async def standing(_request: web.Request) -> web.Response:
        entries = await dispatch("standing.show", {}, "human")
        return standing_page(entries["body"], entries["max_bytes"])

    async def save_standing(request: web.Request) -> web.Response:
        if not _same_origin(request):
            raise web.HTTPForbidden(text="Save authorizations from the Inbox page.")
        form = await request.post()
        body = form.get("body")
        if not isinstance(body, str):
            raise web.HTTPBadRequest(text="Provide the standing authorizations as text.")
        try:
            await dispatch("standing.set", {"body": body}, "human")
        except ValueError as error:
            entries = await dispatch("standing.show", {}, "human")
            return standing_page(body, entries["max_bytes"], str(error))
        raise web.HTTPSeeOther(location="standing")

    def budget_response(status: dict) -> web.Response:
        public = (
            "speed_position", "target_remaining_percent", "remaining_percent", "used_percent", "ideal_used_percent",
            "pacing_elapsed_fraction", "available_now_percent", "reason", "resets_at",
        )
        return web.json_response({key: status.get(key) for key in public})

    async def budget(_request: web.Request) -> web.Response:
        return budget_response(await dispatch("budget.status", {}, "human"))

    async def budget_history(_request: web.Request) -> web.Response:
        return web.json_response(await dispatch("budget.history", {}, "human"))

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
    app.router.add_get("/task-summary", task_summary)
    app.router.add_get("/objectives", objectives)
    app.router.add_get("/queue", queue)
    app.router.add_post("/queue", force_queue)
    app.router.add_get("/seat-models", seat_models)
    app.router.add_post("/seat-models", seat_models)
    app.router.add_get("/session", session)
    app.router.add_get("/standing", standing)
    app.router.add_post("/standing", save_standing)
    app.router.add_get("/budget", budget)
    app.router.add_get("/budget/history", budget_history)
    app.router.add_post("/budget", adjust_budget)
    app.router.add_get("/messages", history)
    app.router.add_post("/messages", send)
    app.router.add_get(r"/{file:inbox\.css|inbox\.js|inbox-dials\.js|inbox-budget-history\.js|inbox-theme\.js}", static)
    return app


async def start_inbox(project: str, port: int, password: str, dispatch: Dispatch, *,
                      host: str = "127.0.0.1", inbox_seat: str = "strategist") -> web.AppRunner:
    runner = web.AppRunner(create_inbox(project, password, dispatch, inbox_seat=inbox_seat), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, host=host, port=port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
