"""Adapter checks and an opt-in native probe against a loopback-only fake provider."""

import asyncio
import json
import os
import shutil
import tomllib
from base64 import b64decode, urlsafe_b64encode
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from tinyrig import codex
from tinyrig.config import LocalInference, WORKING_STYLE


def seat(name, **options):
    return SimpleNamespace(**{
        "name": name, "read": (), "write": (), "web_search": False, "text_only_root": None,
        "capabilities": frozenset(), "network_domains": (),
        "shell": False, "model": None, "effort": None, "local": False, "image_generation": False,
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
            str(cwd / "implementer/scratch"): "write", str(cwd.parent / "toolchains"): "read",
            str(cwd.parent / "shared"): "read", str(cwd.parent / "shared/implementer"): "write",
            str(contract): "read", str(module): "write",
        },
        "network": {"enabled": False},
    }
    assert profiles["tinyrig-read-implementer"] == {
        "filesystem": {
            ":root": "deny", ":minimal": "read", str(cwd / "implementer"): "read",
            str(cwd / "implementer/scratch"): "write", str(cwd.parent / "toolchains"): "read",
            str(cwd.parent / "shared"): "read", str(cwd.parent / "shared/implementer"): "write",
            str(contract): "read", str(module): "read",
        },
        "network": {"enabled": False},
    }
    assert profiles["tinyrig-read-manager"]["filesystem"] == {
        ":root": "deny", ":minimal": "read", str(cwd / "manager"): "read",
    }


def test_image_generation_uses_the_cloud_chatgpt_thread_override(tmp_path):
    artist = seat("artist", image_generation=True)
    local = seat("local", local=True, image_generation=True)
    reviewer = seat("reviewer")
    seats = {spec.name: spec for spec in (artist, local, reviewer)}
    inference = LocalInference("http://127.0.0.1:39188/v1", 4, 32768)
    runtime = codex.CodexRuntime(tmp_path / "codex", tmp_path / "seats", seats, None, None,
                                 local_inference=inference)
    assert not runtime._thread_params(artist)["config"]["features"]["image_generation"]
    runtime.auth_mode = "apiKey"
    assert not runtime._thread_params(artist)["config"]["features"]["image_generation"]
    runtime.auth_mode = "chatgpt"
    assert runtime._thread_params(artist)["config"]["features"]["image_generation"]
    assert not runtime._thread_params(local)["config"]["features"]["image_generation"]
    assert not runtime._thread_params(reviewer)["config"]["features"]["image_generation"]
    assert not tomllib.loads(codex.render_config(runtime.cwd, seats, inference))["features"]["image_generation"]


@pytest.mark.skipif(
    not os.environ.get("TINYRIG_NATIVE_PROBE") or shutil.which("codex") is None,
    reason="set TINYRIG_NATIVE_PROBE=1 to run the installed Codex against a local test provider",
)
def test_native_codex_generates_for_opted_in_seat_with_chatgpt_auth(tmp_path, native_provider, monkeypatch):
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aLfsAAAAASUVORK5CYII="
    native_provider.image_response = {"created": 1, "data": [{"b64_json": png}]}
    native_provider.requires_openai_auth = True

    def reply(index):
        if index == 1:
            return {"id": "fc_1", "type": "function_call", "name": "imagegen", "namespace": "image_gen",
                    "call_id": "call_png", "arguments": '{"prompt":"A blue square"}', "status": "completed"}
        return None

    native_provider.response_item = reply
    claims = {"email": "probe@example.test", "exp": int(datetime.now(UTC).timestamp()) + 3600,
              "https://api.openai.com/auth": {"chatgpt_plan_type": "pro"}}
    token = "eyJhbGciOiJub25lIn0." + urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".test"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("CODEX_REFRESH_TOKEN_URL_OVERRIDE",
                       f"http://127.0.0.1:{native_provider.server_address[1]}/oauth/token")
    artist = seat("artist", model="gpt-5.3-codex", image_generation=True)
    reviewer = seat("reviewer", model="gpt-5.3-codex")
    seats = {spec.name: spec for spec in (artist, reviewer)}

    async def verify():
        completed = asyncio.Queue()

        def event(method, args):
            if method == "turn/completed":
                completed.put_nowait(args["turn"])

        runtime = codex.CodexRuntime(tmp_path / "codex", tmp_path / "seats", seats, event, None)
        runtime.home.mkdir(mode=0o700)
        (runtime.home / "auth.json").write_text(json.dumps({
            "auth_mode": "chatgpt", "last_refresh": datetime.now(UTC).isoformat(),
            "tokens": {"id_token": token, "access_token": token, "refresh_token": "unused"},
        }))
        await runtime.open()
        try:
            assert runtime.auth_mode == "chatgpt"
            thread = await runtime.start(artist, [], 1)
            await runtime.turn(artist, thread, "Generate the test PNG.")
            result = await asyncio.wait_for(completed.get(), 8)
            assert result["status"] == "completed", result
            assert (runtime.home / "generated_images" / thread / "call_png.png").read_bytes() == b64decode(png)
            await runtime.close()
            await runtime.open()
            assert await runtime.resume(artist, thread) in {"idle", "notLoaded"}
            await runtime.turn(artist, thread, "Continue the same conversation.")
            assert (await asyncio.wait_for(completed.get(), 8))["status"] == "completed"
            thread = await runtime.start(reviewer, [], 1)
            await runtime.turn(reviewer, thread, "Describe a square.")
            assert (await asyncio.wait_for(completed.get(), 8))["status"] == "completed"
        finally:
            await runtime.close()

    asyncio.run(verify())
    assert len(native_provider.image_requests) == 1
    request, auth = native_provider.image_requests[0]
    assert request["prompt"] == "A blue square" and auth == f"Bearer {token}"
    assert len(native_provider.captures) == 4
    for index, request in enumerate(native_provider.captures):
        assert any(tool.get("name") == "image_gen" for tool in request["tools"]) == (index < 3)


def test_environment_profile_limits_network_and_toolchain_writes(tmp_path):
    environment = seat("environment", shell=True, capabilities={"environment_setup"},
                       network_domains=("sdk.example.org",))
    builder = seat("builder", shell=True)
    cwd = tmp_path / "seats"
    config = tomllib.loads(codex.render_config(cwd, {"environment": environment, "builder": builder}))
    assert config["features"]["network_proxy"]
    profiles = config["permissions"]
    shared = str(cwd.parent / "toolchains")
    assert profiles["tinyrig-write-environment"]["filesystem"][shared] == "write"
    assert profiles["tinyrig-read-environment"]["filesystem"][shared] == "read"
    assert profiles["tinyrig-write-builder"]["filesystem"][shared] == "read"
    assert profiles["tinyrig-write-environment"]["network"] == {
        "enabled": True, "domains": {"sdk.example.org": "allow"},
    }
    assert profiles["tinyrig-write-builder"]["network"] == {"enabled": False}


@pytest.mark.parametrize("auth_mode", [None, "chatgpt", "apiKey"])
def test_compaction_override_is_scoped_to_api_key_threads(tmp_path, auth_mode):
    manager = seat("manager")
    runtime = codex.CodexRuntime(tmp_path / "codex", tmp_path / "seats", {"manager": manager}, None, None)
    runtime.auth_mode = auth_mode
    config = runtime._thread_params(manager)["config"]
    if auth_mode == "apiKey":
        assert config["model_auto_compact_token_limit"] == 180_000
    else:
        assert "model_auto_compact_token_limit" not in config


def test_local_runtime_keeps_provider_and_context_on_start_and_resume(tmp_path):
    local = seat("review", model="qwen4-local", local=True)
    spec = LocalInference("http://127.0.0.1:39188/v1", 4, 32768)
    runtime = codex.CodexRuntime(tmp_path / "codex", tmp_path / "seats", {"review": local},
                                 None, None, local_inference=spec)
    settings = tomllib.loads(codex.render_config(runtime.cwd, runtime.seats, spec))
    assert settings["model_providers"]["tinyrig-local"]["requires_openai_auth"] is False
    assert settings["model_providers"]["tinyrig-local"]["wire_api"] == "responses"
    params = runtime._thread_params(local)
    assert params["modelProvider"] == "tinyrig-local"
    assert params["config"]["model_auto_compact_token_limit"] == 24576
    with pytest.raises(codex.CodexError, match="intended provider"):
        runtime._bind(local, {"thread": {"modelProvider": "openai"}})


def test_warm_resume_requires_the_same_seat_and_a_terminal_receipt(tmp_path):
    async def verify():
        builder = seat("builder")
        runtime = codex.CodexRuntime(tmp_path / "codex", tmp_path / "seats", {"builder": builder}, None, None)
        response = {
            "thread": {"id": "builder-thread", "status": {"type": "systemError"}},
            "activePermissionProfile": {"id": "tinyrig-write-builder", "extends": None},
            "approvalPolicy": "never",
            "instructionSources": [],
            "cwd": str(runtime.cwd / "builder"),
        }
        receipt = {"id": "previous", "status": "inProgress"}
        calls = []

        async def rpc(method, args):
            calls.append((method, args))
            if method == "thread/resume":
                return response
            if method == "thread/turns/list":
                return {"data": [receipt]}
            return {"turn": {"id": "read-only-turn"}}

        runtime._call = rpc
        with pytest.raises(codex.CodexError, match="did not apply"):
            await runtime.resume(builder, "builder-thread")
        runtime._seat_by_thread["builder-thread"] = "builder"
        assert await runtime.resume(builder, "builder-thread") == "systemError"
        receipt["status"] = "failed"
        assert await runtime.resume(builder, "builder-thread") == "idle"
        builder.model = "selected-model"
        builder.effort = "medium"
        assert await runtime.turn(builder, "builder-thread", "Read only.", writable=False) == "read-only-turn"
        assert calls[-1][1]["permissions"] == "tinyrig-read-builder"
        assert calls[-1][1]["model"] == "selected-model"
        assert calls[-1][1]["effort"] == "medium"
        response["activePermissionProfile"]["id"] = "tinyrig-write-other"
        with pytest.raises(codex.CodexError, match="did not apply"):
            await runtime.resume(builder, "builder-thread")

    asyncio.run(verify())


@pytest.mark.skipif(
    not os.environ.get("TINYRIG_NATIVE_PROBE") or shutil.which("codex") is None,
    reason="set TINYRIG_NATIVE_PROBE=1 to run the installed Codex against a local test provider",
)
def test_native_prompt_tool_filter_and_resume(tmp_path, native_provider, monkeypatch):
    def ping_reply(n):
        if n in (1, 3):
            return {
                "id": f"function_{n}", "type": "function_call", "name": "tinyrig_ping",
                "call_id": f"call_{n}", "arguments": '{"value":"probe"}', "status": "completed",
            }
        return None

    native_provider.response_item = ping_reply
    native_provider.requires_openai_auth = True
    owned = tmp_path / "owned"
    owned.mkdir()
    manager = seat("manager", model="gpt-5.3-codex", write=(owned,))
    cwd = tmp_path / "seats"
    (cwd / manager.name).mkdir(parents=True)
    (cwd / manager.name / "AGENTS.md").write_text("INHERITED_AGENT_CANARY", encoding="utf-8")
    original_prompt = manager.prompt
    new_guidance = "\n\n" + WORKING_STYLE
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
        runtime.home.mkdir(mode=0o700)
        (runtime.home / "auth.json").write_text(
            '{"auth_mode":"apikey","OPENAI_API_KEY":"tinyrig-local-test-key"}', encoding="utf-8",
        )
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        native_tools = [{
            "name": "tinyrig_ping", "description": "Check the TinyRig tool bridge",
            "inputSchema": {"type": "object", "properties": {"value": {"type": "string"}},
                            "required": ["value"], "additionalProperties": False},
        }]
        await runtime.open()
        try:
            assert runtime.auth_mode == "apiKey"
            assert await runtime.limits() == {}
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
            assert await runtime.connection_alive()
            unknown = "00000000-0000-4000-8000-000000000000"
            assert await runtime.thread_status(unknown) in {"notLoaded", "missing"}
            assert await runtime.resume(manager, unknown) == "missing"
            assert await runtime.thread_status(thread_id) in {"idle", "notLoaded"}
            assert (await runtime.turn_receipt(thread_id, first))["status"] == "completed"
            manager.prompt += new_guidance
            assert await runtime.resume(manager, thread_id) in {"idle", "notLoaded"}
            await runtime.turn(manager, thread_id, "TinyRig resume probe", writable=False)
            result = await asyncio.wait_for(listeners["completed"].get(), 8)
            assert result["turn"]["status"] == "completed", result
            view = await runtime.read_turns(thread_id, None)
            assert all(turn["status"] == "completed" for turn in view["turns"])
            assert any(entry["text"] == "TinyRig resume probe" for turn in view["turns"] for entry in turn["entries"])
            await runtime.archive(thread_id)
            archive = await runtime.read_turns(thread_id, None)
            assert archive["turns"] == view["turns"]
        finally:
            await runtime.close()
        assert calls == [(thread_id, "tinyrig_ping", {"value": "probe"}, turn_id)
                         for turn_id in (first, second)]

    asyncio.run(run())
    assert "thread/status/changed" in listeners["captured"]
    assert "thread/tokenUsage/updated" in listeners["captured"]
    assert len(native_provider.captures) == 5
    permission_instructions = []
    for index, payload in enumerate(native_provider.captures):
        tool_names = {item.get("name", item["type"]) for item in payload["tools"]}
        assert tool_names <= {"tinyrig_ping", "request_user_input"}
        assert "tinyrig_ping" in tool_names
        sources = [item for item in payload["input"] if item.get("role") == "developer"]
        expected_prompt = manager.prompt if index == 4 else original_prompt
        assert sources[0]["content"] == [{"type": "input_text", "text": expected_prompt}]
        assert not payload.get("instructions")
        assert "INHERITED_AGENT_CANARY" not in json.dumps(sources)
        permission_instructions.append([
            part["text"] for item in sources for part in item["content"]
            if "<permissions instructions>" in part.get("text", "")
        ][-1])
    assert all(str(owned) in text for text in permission_instructions[:2])
    assert all(str(owned) not in text for text in permission_instructions[2:])
