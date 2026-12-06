"""Adapter checks and an opt-in native probe against a loopback-only fake provider."""

import asyncio
import json
import os
import shutil
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from tinyrig import codex


def seat(name, **options):
    return SimpleNamespace(**{
        "name": name, "read": (), "write": (), "web_search": False,
        "shell": False, "model": None, "effort": None,
        "prompt": f"TinyRig replacement for {name}.", **options,
    })


def test_generated_codex_profile(tmp_path):
    module = tmp_path / "project" / "module a"
    contract = tmp_path / "project" / "contract"
    implementer = seat("implementer", read=(contract, module), write=(module,), shell=True)
    manager = seat("manager")
    cwd = tmp_path / "seats"
    config = tomllib.loads(codex.render_config(cwd, {s.name: s for s in (implementer, manager)}))
    assert config["default_permissions"] == "tinyrig-deny"
    assert config["project_doc_max_bytes"] == 0
    assert config["agents"]["enabled"] is False
    assert config["skills"] == {"include_instructions": False, "bundled": {"enabled": False}}
    assert all(not enabled for enabled in config["features"].values())
    profiles = config["permissions"]
    assert profiles["tinyrig-write-implementer"] == {
        "filesystem": {
            ":root": "deny", ":minimal": "read", str(cwd / "implementer"): "read",
            str(contract): "read", str(module): "write",
        },
        "network": {"enabled": False},
    }
    assert profiles["tinyrig-read-implementer"] == {
        "filesystem": {
            ":root": "deny", ":minimal": "read", str(cwd / "implementer"): "read",
            str(contract): "read", str(module): "read",
        },
        "network": {"enabled": False},
    }
    assert profiles["tinyrig-read-manager"]["filesystem"] == {
        ":root": "deny", ":minimal": "read", str(cwd / "manager"): "read",
    }


class CaptureProvider(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.captures.append(payload)
        n = len(self.server.captures)
        item = {
            "id": f"msg_{n}", "type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": "pong", "annotations": []}],
        }
        if n in (1, 3):
            item = {
                "id": f"function_{n}", "type": "function_call", "name": "tinyrig_ping",
                "call_id": f"call_{n}", "arguments": '{"value":"probe"}', "status": "completed",
            }
        response = {
            "id": f"resp_{n}", "object": "response", "created_at": 1,
            "status": "completed", "model": payload["model"], "output": [item],
            "usage": {
                "input_tokens": 9, "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": 2, "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 11,
            },
        }
        events = [
            ("response.created", {"response": {**response, "status": "in_progress", "output": []}}),
            ("response.output_item.added", {"output_index": 0, "item": {**item, "status": "in_progress"}}),
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": response}),
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for name, value in events:
            data = json.dumps({"type": name, **value})
            self.wfile.write(f"event: {name}\ndata: {data}\n\n".encode())


@pytest.mark.skipif(
    not os.environ.get("TINYRIG_NATIVE_PROBE") or shutil.which("codex") is None,
    reason="set TINYRIG_NATIVE_PROBE=1 to run the installed Codex against a local test provider",
)
def test_native_prompt_tool_filter_and_resume(tmp_path, monkeypatch):
    provider = ThreadingHTTPServer(("127.0.0.1", 0), CaptureProvider)
    provider.captures = []
    worker = threading.Thread(target=provider.serve_forever, daemon=True)
    worker.start()
    render = codex.render_config

    def isolated_test_config(cwd, seats):
        port = provider.server_address[1]
        provider_config = f'''
[model_providers.probe]
name = "TinyRig protocol capture"
base_url = "http://127.0.0.1:{port}"
wire_api = "responses"
supports_websockets = false
requires_openai_auth = false
request_max_retries = 0
stream_max_retries = 0
'''
        return 'model_provider = "probe"\n' + render(cwd, seats) + provider_config

    monkeypatch.setattr(codex, "render_config", isolated_test_config)
    owned = tmp_path / "owned"
    owned.mkdir()
    manager = seat("manager", model="gpt-5.3-codex", write=(owned,))
    cwd = tmp_path / "seats"
    (cwd / manager.name).mkdir(parents=True)
    (cwd / manager.name / "AGENTS.md").write_text("INHERITED_AGENT_CANARY", encoding="utf-8")
    listeners = {"captured": [], "completed": asyncio.Queue()}

    def event(method, params):
        listeners["captured"].append(method)
        if method == "turn/completed":
            listeners["completed"].put_nowait(params)

    calls = []

    async def tool(thread_id, tool_name, arguments, turn_id):
        calls.append((thread_id, tool_name, arguments, turn_id))
        return {"reply": "pong"}

    async def run():
        runtime = codex.CodexRuntime(tmp_path / "codex", cwd, {manager.name: manager}, event, tool)
        native_tools = [{
            "name": "tinyrig_ping", "description": "Check the TinyRig tool bridge",
            "inputSchema": {"type": "object", "properties": {"value": {"type": "string"}},
                            "required": ["value"], "additionalProperties": False},
        }]
        await runtime.open()
        try:
            thread_id = await runtime.start(manager, native_tools, 1)
            first = await runtime.turn(manager, thread_id, "TinyRig protocol probe", writable=True)
            result = await asyncio.wait_for(listeners["completed"].get(), 8)
            assert result["turn"]["status"] == "completed", result
            second = await runtime.turn(manager, thread_id, "TinyRig read-only turn", writable=False)
            result = await asyncio.wait_for(listeners["completed"].get(), 8)
            assert result["turn"]["status"] == "completed", result
        finally:
            await runtime.close()
        await runtime.open()
        try:
            assert await runtime.resume(manager, thread_id) in {"idle", "notLoaded"}
            await runtime.turn(manager, thread_id, "TinyRig resume probe", writable=False)
            result = await asyncio.wait_for(listeners["completed"].get(), 8)
            assert result["turn"]["status"] == "completed", result
            await runtime.archive(thread_id)
        finally:
            await runtime.close()
        assert calls == [(thread_id, "tinyrig_ping", {"value": "probe"}, turn_id)
                         for turn_id in (first, second)]

    try:
        asyncio.run(run())
    finally:
        provider.shutdown()
        provider.server_close()
        worker.join(timeout=2)
    assert "thread/status/changed" in listeners["captured"]
    assert "thread/tokenUsage/updated" in listeners["captured"]
    assert len(provider.captures) == 5
    permission_instructions = []
    for payload in provider.captures:
        tool_names = {item.get("name", item["type"]) for item in payload["tools"]}
        assert tool_names <= {"tinyrig_ping", "request_user_input"}
        assert "tinyrig_ping" in tool_names
        sources = [item for item in payload["input"] if item.get("role") == "developer"]
        assert sources[0]["content"] == [{"type": "input_text", "text": manager.prompt}]
        assert not payload.get("instructions")
        assert "INHERITED_AGENT_CANARY" not in json.dumps(sources)
        permission_instructions.append([
            part["text"] for item in sources for part in item["content"]
            if "<permissions instructions>" in part.get("text", "")
        ][-1])
    assert all(str(owned) in text for text in permission_instructions[:2])
    assert all(str(owned) not in text for text in permission_instructions[2:])
