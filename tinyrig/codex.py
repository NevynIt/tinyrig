"""Private, stdio-only client for the Codex App Server protocol."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__

if TYPE_CHECKING:
    from .config import LocalInference, SeatSpec


LOG = logging.getLogger(__name__)
RPC_TIMEOUT = 30
MAX_LINE = 16 * 1024 * 1024
TERMINAL_TURN_STATES = {"completed", "failed", "interrupted"}
_DISABLED_FEATURES = (
    "apps", "artifact", "auth_elicitation", "browser_use", "browser_use_external",
    "catalog_apps_instructions", "code_mode", "computer_use", "daemon_auto_start",
    "daybreak_program_propagation", "default_mode_request_user_input", "goals",
    "hooks", "image_generation", "image_generation_animation", "memories", "multi_agent_v2",
    "plugins", "remote_plugin", "request_permissions_tool", "shell_snapshot",
    "shell_tool", "skill_mcp_dependency_install", "sleep_tool", "tool_suggest",
    "view_image", "wake_on_agent_messages",
)


class CodexError(RuntimeError):
    """An App Server rejection (code set) or transport failure (code unset)."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def thread_missing(error: CodexError) -> bool:
    return error.code is not None and any(text in str(error).casefold() for text in (
        "thread not found", "no rollout found", "unknown thread", "no thread with id",
    ))


def visible_turn(turn: dict) -> dict:
    entries = []
    for item in turn.get("items") or []:
        kind = item.get("type")
        if kind == "userMessage":
            text = "\n".join(part["text"] for part in item.get("content", [])
                             if part.get("type") == "text" and isinstance(part.get("text"), str))
            label = "Message to seat"
        elif kind == "agentMessage":
            text = item.get("text", "")
            label = "Codex"
        elif kind in {"dynamicToolCall", "mcpToolCall", "commandExecution", "fileChange", "webSearch"}:
            label = item.get("tool") or {
                "commandExecution": "Shell", "fileChange": "File change", "webSearch": "Web search",
            }.get(kind, "Tool")
            text = item.get("status") or "Recorded"
            if type(item.get("exitCode")) is int:
                text += f" · exit {item['exitCode']}"
        else:
            continue
        if text:
            entries.append({"label": label, "text": text if len(text) <= 4000 else text[:4000] + "…"})
    error = turn.get("error")
    return {"id": turn["id"], "status": turn["status"], "entries": entries[-40:],
            "error": (error.get("message") or "")[:600] if isinstance(error, dict) else ""}


def _profile(seat: SeatSpec, *, writable: bool) -> str:
    mode = "write" if writable else "read"
    return f"tinyrig-{mode}-{seat.name}"


def _quote(value: str | Path) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _filesystem(cwd: Path, seat: SeatSpec, *, writable: bool) -> dict[str, str]:
    access = {":root": "deny", ":minimal": "read", str(cwd / seat.name): "read"}
    if seat.shell:
        access[str(cwd / seat.name / "scratch")] = "write"
        access[str(cwd.parent / "shared")] = "read"
        access[str(cwd.parent / "shared" / seat.name)] = "write"
        access[str(cwd.parent / "toolchains")] = (
            "write" if writable and "environment_setup" in seat.capabilities else "read"
        )
    access.update(dict.fromkeys((str(path) for path in seat.read if path != seat.text_only_root), "read"))
    access.update(dict.fromkeys(map(str, seat.write), "write" if writable else "read"))
    return access


def render_config(cwd: Path, seats: Mapping[str, SeatSpec], local_inference: LocalInference | None = None) -> str:
    """Generate read-only and writable sandbox profiles for every seat."""
    lines = [
        'default_permissions = "tinyrig-deny"',
        'approval_policy = "never"',
        'web_search = "disabled"',
        'project_doc_max_bytes = 0',
        'allow_login_shell = false',
        '', '[agents]', 'enabled = false',
        '', '[skills]', 'include_instructions = false',
        '', '[skills.bundled]', 'enabled = false',
        '', '[shell_environment_policy]', 'inherit = "core"',
        '', '[features]',
        *(f'{feature} = false' for feature in _DISABLED_FEATURES),
        f'network_proxy = {str(any(seat.network_domains for seat in seats.values())).lower()}',
        '', '[permissions.tinyrig-deny.filesystem]',
        '":root" = "deny"', '":minimal" = "read"',
        '', '[permissions.tinyrig-deny.network]', 'enabled = false',
    ]
    if local_inference is not None:
        lines.extend(('', '[model_providers.tinyrig-local]', 'name = "TinyRig local"',
                      f'base_url = {_quote(local_inference.url)}', 'wire_api = "responses"',
                      'requires_openai_auth = false'))
    for seat in seats.values():
        for writable in (False, True):
            profile = _quote(_profile(seat, writable=writable))
            filesystem = _filesystem(cwd, seat, writable=writable)
            lines.extend([
                '', f'[permissions.{profile}.filesystem]',
                *(f'{_quote(path)} = {_quote(mode)}' for path, mode in sorted(filesystem.items())),
                '', f'[permissions.{profile}.network]',
                f'enabled = {str(bool(seat.network_domains)).lower()}',
            ])
            if seat.network_domains:
                lines.extend([
                    f'[permissions.{profile}.network.domains]',
                    *(f'{_quote(domain)} = "allow"' for domain in seat.network_domains),
                ])
    return "\n".join(lines) + "\n"


class CodexRuntime:
    def __init__(
        self,
        home: Path,
        cwd: Path,
        seats: Mapping[str, SeatSpec],
        event: Callable[[str, dict], None],
        tool: Callable[[str, str, dict, str], Awaitable[object]],
        executable: str = "codex",
        *, local_inference: LocalInference | None = None,
    ):
        self.home = home.resolve()
        self.cwd = cwd.resolve()
        self.seats = seats
        self.event = event
        self.tool = tool
        self.executable = executable
        self.local_inference = local_inference
        self.auth_mode: str | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._tool_tasks: set[asyncio.Task] = set()
        self._pending: dict[int, asyncio.Future] = {}
        self._seat_by_thread: dict[str, str] = {}
        self._next_id = 0
        self._closing = False

    async def open(self) -> None:
        if self._process is not None:
            raise CodexError("Codex App Server is already open")
        self._closing = False
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(seat.shell for seat in self.seats.values()):
            toolchains = self.cwd.parent / "toolchains"
            if toolchains.is_symlink():
                raise CodexError(f"Toolchain directory must not be a symlink: {toolchains}")
            toolchains.mkdir(mode=0o700, exist_ok=True)
        for name in self.seats:
            (self.cwd / name).mkdir(mode=0o700, exist_ok=True)
            shared = self.cwd.parent / "shared" / name
            if shared.is_symlink() or shared.parent.is_symlink():
                raise CodexError(f"Shared directory must not be a symlink: {shared}")
            shared.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.seats[name].shell:
                scratch = self.cwd / name / "scratch"
                if scratch.is_symlink():
                    raise CodexError(f"Scratch directory must not be a symlink: {scratch}")
                scratch.mkdir(mode=0o700, exist_ok=True)
        (self.home / "config.toml").write_text(render_config(self.cwd, self.seats, self.local_inference), encoding="utf-8")
        env = {**os.environ, "CODEX_HOME": str(self.home)}
        self._process = await asyncio.create_subprocess_exec(
            self.executable, "app-server", "--strict-config", "--listen", "stdio://",
            cwd=self.cwd, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, limit=MAX_LINE,
        )
        self._reader = asyncio.create_task(self._read())
        try:
            result = await self._call("initialize", {
                "clientInfo": {"name": "tinyrig", "version": __version__},
                "capabilities": {"experimentalApi": True},
            })
            if result.get("codexHome") != str(self.home):
                raise CodexError("Codex App Server did not use the isolated TinyRig home")
            await self._send({"method": "initialized"})
            config = (await self._call("config/read", {"cwd": str(self.cwd)}))["config"]
            self._verify_config(config)
            account = (await self._call("account/read", {"refreshToken": False})).get("account")
            self.auth_mode = account["type"] if account else None
        except BaseException:
            await self.close()
            raise

    def _verify_config(self, config: dict) -> None:
        features = config.get("features") or {}
        skills = config.get("skills") or {}
        active_mcp = any(
            setting.get("enabled", True) is not False
            for setting in (config.get("mcp_servers") or {}).values()
        )
        if (
            active_mcp
            or any(features.get(name) is not False for name in _DISABLED_FEATURES)
            or features.get("network_proxy") != any(seat.network_domains for seat in self.seats.values())
            or (config.get("agents") or {}).get("enabled") is not False
            or skills.get("include_instructions") is not False
            or (skills.get("bundled") or {}).get("enabled") is not False
            or config.get("web_search") != "disabled"
            or config.get("project_doc_max_bytes") != 0
        ):
            raise CodexError("Inherited or unsupported Codex tools are enabled")
        if config.get("default_permissions") != "tinyrig-deny" or config.get("approval_policy") != "never":
            raise CodexError("Codex App Server rejected the default TinyRig sandbox")
        profiles = config.get("permissions") or {}
        for seat in self.seats.values():
            for writable in (False, True):
                name = _profile(seat, writable=writable)
                profile = profiles.get(name) or {}
                entries = profile.get("filesystem") or {}
                fs = {key: value for key, value in entries.items() if value is not None}
                if (
                    fs != _filesystem(self.cwd, seat, writable=writable)
                    or profile.get("extends")
                    or profile.get("workspace_roots")
                ):
                    raise CodexError(f"Unexpected effective filesystem permissions for {name}")
                expected_network = {"enabled": bool(seat.network_domains)}
                if seat.network_domains:
                    expected_network["domains"] = dict.fromkeys(seat.network_domains, "allow")
                network = {key: value for key, value in (profile.get("network") or {}).items() if value is not None}
                if network != expected_network or profile.get("credentials"):
                    raise CodexError(f"Unexpected effective network or credential permissions for {name}")

    async def close(self) -> None:
        process = self._process
        if process is None:
            return
        self._closing = True
        if process.stdin:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 2)
        except TimeoutError:
            if process.returncode is None:
                process.kill()
            await process.wait()
        if self._reader is not None:
            await self._reader
        tasks = list(self._tool_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._seat_by_thread.clear()
        self._reader = None
        self._process = None

    def _thread_params(self, seat: SeatSpec) -> dict:
        params: dict[str, Any] = {
            "cwd": str(self.cwd / seat.name),
            "baseInstructions": seat.prompt,
            "permissions": _profile(seat, writable=False),
            "approvalPolicy": "never",
            "config": {
                "web_search": "live" if seat.web_search else "disabled",
                "features": {
                    "shell_tool": seat.shell,
                    "image_generation": seat.image_generation and not seat.local and self.auth_mode == "chatgpt",
                },
            },
        }
        if seat.model:
            params["model"] = seat.model
        if seat.shell:
            params["config"]["shell_environment_policy"] = {
                "set": {"TMPDIR": str(self.cwd / seat.name / "scratch"),
                        "TINYRIG_TOOLCHAINS": str(self.cwd.parent / "toolchains"),
                        "TINYRIG_SHARED": str(self.cwd.parent / "shared")},
            }
        if seat.effort:
            params["config"]["model_reasoning_effort"] = seat.effort
        if seat.local:
            if self.local_inference is None:
                raise CodexError("Local inference must be configured")
            params["modelProvider"] = "tinyrig-local"
            context = self.local_inference.context_tokens
            params["config"].update(model_context_window=context, model_auto_compact_token_limit=context * 3 // 4)
        elif self.auth_mode == "apiKey":
            params["config"]["model_auto_compact_token_limit"] = 180_000
        return params

    def _bind(self, seat: SeatSpec, response: dict, *, resuming: bool = False) -> dict:
        profile = response.get("activePermissionProfile") or {}
        thread = response["thread"]
        if seat.local != (thread.get("modelProvider") == "tinyrig-local"):
            raise CodexError(f"Codex did not bind the intended provider for {seat.name}")
        allowed = {_profile(seat, writable=False)}
        if resuming and self._seat_by_thread.get(thread["id"]) == seat.name:
            # Warm resume can report the last turn's profile. The next turn sets its own.
            allowed.add(_profile(seat, writable=True))
        if (
            profile.get("id") not in allowed
            or profile.get("extends") is not None
            or response.get("approvalPolicy") != "never"
            or response.get("instructionSources") != []
            or response.get("cwd") != str(self.cwd / seat.name)
        ):
            raise CodexError(f"Codex did not apply the TinyRig configuration for {seat.name}")
        self._seat_by_thread[thread["id"]] = seat.name
        return thread

    async def start(self, seat: SeatSpec, tools: list[dict], generation: int) -> str:
        params = self._thread_params(seat)
        params["dynamicTools"] = tools
        if not seat.shell:
            params["environments"] = []
        response = await self._call("thread/start", params)
        thread = self._bind(seat, response)["id"]
        try:
            await self._call("thread/name/set", {"threadId": thread, "name": f"TinyRig {seat.name} #{generation}"})
        except CodexError as exc:
            LOG.warning("Could not name the native thread for %s: %s", seat.name, exc)
        return thread

    async def connection_alive(self) -> bool:
        try:
            await self._call("account/read", {"refreshToken": False})
        except CodexError as exc:
            return exc.code is not None
        return True

    async def thread_status(self, thread: str) -> str:
        try:
            response = await self._call("thread/read", {"threadId": thread, "includeTurns": False})
        except CodexError as exc:
            if thread_missing(exc):
                return "missing"
            if exc.code is not None and "thread not loaded:" in str(exc).casefold():
                return "notLoaded"
            raise
        status = (response.get("thread", {}).get("status") or {}).get("type")
        if not isinstance(status, str):
            raise CodexError("Codex returned no thread status")
        return status

    async def turn_page(self, thread: str, cursor: str | None, limit: int) -> tuple[list[dict], str | None]:
        params: dict[str, Any] = {"threadId": thread, "limit": limit, "sortDirection": "desc", "itemsView": "full"}
        if cursor is not None:
            params["cursor"] = cursor
        try:
            page = await self._call("thread/turns/list", params)
            return page["data"], page.get("nextCursor")
        except CodexError as exc:
            if cursor is not None or (exc.code != -32601 and "not support" not in str(exc).lower()):
                raise
            history = await self._call("thread/read", {"threadId": thread, "includeTurns": True})
            return list(reversed(history["thread"]["turns"][-limit:])), None

    async def read_turns(self, thread: str, cursor: str | None) -> dict:
        turns, older = await self.turn_page(thread, cursor, 8)
        return {"turns": [visible_turn(turn) for turn in turns], "next_cursor": older}

    async def turn_receipt(self, thread: str, turn: str) -> dict | None:
        turns, _ = await self.turn_page(thread, None, 4)
        return next((entry for entry in turns if entry.get("id") == turn
                     and entry.get("status") in TERMINAL_TURN_STATES), None)

    async def resume(self, seat: SeatSpec, thread: str) -> str:
        try:
            response = await self._call("thread/resume", {
                **self._thread_params(seat), "threadId": thread, "excludeTurns": True,
            })
        except CodexError as exc:
            if thread_missing(exc):
                return "missing"
            raise
        if response["thread"]["id"] != thread:
            raise CodexError("Codex resumed a different thread")
        status = self._bind(seat, response, resuming=True)["status"]["type"]
        if status == "systemError":
            turns, _ = await self.turn_page(thread, None, 1)
            if turns and turns[0].get("status") in TERMINAL_TURN_STATES:
                return "idle"
        return status

    async def models(self) -> dict:
        catalogue = {}
        cursor = None
        while True:
            result = await self._call("model/list", {"limit": 100, "cursor": cursor})
            for entry in result["data"]:
                catalogue[entry["model"]] = {
                    "label": entry["displayName"],
                    "efforts": [option["reasoningEffort"] for option in entry["supportedReasoningEfforts"]],
                    "default": entry["isDefault"],
                }
            cursor = result.get("nextCursor")
            if not cursor:
                return catalogue

    async def turn(self, seat: SeatSpec, thread: str, text: str, *, writable: bool = True) -> str:
        if self._seat_by_thread.get(thread) != seat.name:
            raise CodexError("Cannot start a turn for an unbound TinyRig seat")
        params: dict[str, Any] = {
            "threadId": thread,
            "input": [{"type": "text", "text": text, "text_elements": []}],
            "permissions": _profile(seat, writable=writable),
        }
        if not seat.shell:
            params["environments"] = []
        if seat.model:
            params["model"] = seat.model
        if seat.effort:
            params["effort"] = seat.effort
        return (await self._call("turn/start", params))["turn"]["id"]

    async def interrupt(self, thread: str, turn: str) -> None:
        await self._call("turn/interrupt", {"threadId": thread, "turnId": turn})

    async def archive(self, thread: str) -> None:
        await self._call("thread/archive", {"threadId": thread})
        self._seat_by_thread.pop(thread, None)

    async def limits(self) -> dict:
        if self.auth_mode == "apiKey":
            return {}
        return await self._call("account/rateLimits/read", None)

    async def _send(self, message: dict) -> None:
        process = self._process
        if not process or not process.stdin or process.stdin.is_closing():
            raise CodexError("Codex App Server is disconnected")
        try:
            process.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            await process.stdin.drain()
        except ConnectionError as exc:
            raise CodexError("Codex App Server is disconnected") from exc

    async def _call(self, method: str, params: dict | None) -> dict:
        self._next_id += 1
        request_id = self._next_id
        pending = asyncio.get_running_loop().create_future()
        self._pending[request_id] = pending
        try:
            await asyncio.wait_for(
                self._send({"id": request_id, "method": method, "params": params}), RPC_TIMEOUT,
            )
            response = await asyncio.wait_for(pending, RPC_TIMEOUT)
        except TimeoutError as exc:
            raise CodexError(f"Codex App Server timed out in {method}") from exc
        finally:
            self._pending.pop(request_id, None)
        if "error" in response:
            error = response["error"]
            raise CodexError(f"{method}: {error['message']}", code=error.get("code"))
        return response["result"]

    async def _read(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        try:
            while line := await self._process.stdout.readline():
                message = json.loads(line)
                method = message.get("method")
                if method is None:
                    pending = self._pending.get(message.get("id"))
                    if pending is not None and not pending.done():
                        pending.set_result(message)
                elif "id" in message:
                    task = asyncio.create_task(self._handle_request(message))
                    self._tool_tasks.add(task)
                    task.add_done_callback(self._tool_tasks.discard)
                else:
                    self.event(method, message.get("params") or {})
        except (OSError, ValueError) as exc:
            LOG.error("Invalid response from Codex App Server: %s", type(exc).__name__)
        finally:
            for pending in self._pending.values():
                if not pending.done():
                    pending.set_result({"error": {"message": "Codex App Server disconnected"}})
            if not self._closing:
                self.event("runtime/disconnected", {})

    async def _handle_request(self, message: dict) -> None:
        reply = {"id": message["id"]}
        try:
            if message["method"] == "item/tool/call":
                params = message["params"]
                thread = params["threadId"]
                turn = params["turnId"]
                arguments = params.get("arguments")
                if (
                    thread not in self._seat_by_thread
                    or not isinstance(turn, str)
                    or params.get("namespace") is not None
                    or not isinstance(arguments, dict)
                ):
                    raise ValueError("Invalid TinyRig tool request")
                value = await self.tool(thread, params["tool"], arguments, turn)
                reply["result"] = self._tool_result(True, value)
            else:
                reply["error"] = {"code": -32601, "message": "This App Server request is disabled by TinyRig"}
        except (LookupError, OSError, RuntimeError, TypeError, ValueError) as exc:
            reply["result"] = self._tool_result(False, {"error": str(exc)})
        try:
            await asyncio.wait_for(self._send(reply), RPC_TIMEOUT)
        except (CodexError, TimeoutError):
            LOG.warning("Could not return a tool response to Codex App Server")

    @staticmethod
    def _tool_result(success: bool, value: object) -> dict:
        return {
            "success": success,
            "contentItems": [{"type": "inputText", "text": json.dumps(value, ensure_ascii=False)}],
        }
