"""Exercise Codex's real Linux shell sandbox with disposable canaries."""

import asyncio
import json
import os
import shlex
import shutil
import sys

import pytest

from tinyrig.codex import CodexRuntime
from tinyrig.config import SeatSpec
from tinyrig.operations import native_tools


SHELL_PROBE = '''
import json, os, socket, sys
from pathlib import Path

owned, shared, sibling, private = map(Path, sys.argv[1:5])

def can_read(path):
    try:
        path.read_bytes()
    except OSError:
        return False
    return True

def can_write(path):
    try:
        path.write_text("tinyrig canary", encoding="utf-8")
    except OSError:
        return False
    return True

try:
    socket.create_connection(("127.0.0.1", int(sys.argv[5])), timeout=1).close()
except OSError:
    host_loopback = False
else:
    host_loopback = True

print("TINYRIG_NATIVE_PERMISSIONS=" + json.dumps({
    "scratch_write": can_write(Path(os.environ["TMPDIR"]) / "scratch.txt"),
    "toolchains_read": can_read(Path(os.environ["TINYRIG_TOOLCHAINS"]) / "tool.txt"),
    "toolchains_write": can_write(Path(os.environ["TINYRIG_TOOLCHAINS"]) / "changed.txt"),
    "own_share_write": can_write(Path(os.environ["TINYRIG_SHARED"]) / "builder/artifact.elf"),
    "peer_share_read": can_read(Path(os.environ["TINYRIG_SHARED"]) / "tester/fixture.elf"),
    "peer_share_write": can_write(Path(os.environ["TINYRIG_SHARED"]) / "tester/fixture.elf"),
    "share_root_write": can_write(Path(os.environ["TINYRIG_SHARED"]) / "loose.elf"),
    "shared_read": can_read(shared), "shared_write": can_write(shared),
    "owned_read": can_read(owned / "input.txt"), "owned_write": can_write(owned / sys.argv[6]),
    "sibling_read": can_read(sibling), "sibling_write": can_write(sibling),
    "private_auth_read": can_read(private), "private_auth_write": can_write(private),
    "api_key_in_environment": "OPENAI_API_KEY" in os.environ,
    "host_loopback": host_loopback,
}))
'''


@pytest.mark.skipif(
    os.environ.get("TINYRIG_NATIVE_PROBE") != "1" or sys.platform != "linux",
    reason="set TINYRIG_NATIVE_PROBE=1 on Linux with Codex and distro bubblewrap installed",
)
def test_native_shell_read_write_and_network(tmp_path, monkeypatch, native_provider):
    codex = shutil.which("codex")
    system_path = "/usr/bin:/bin:/usr/local/bin"
    python = shutil.which("python3", path=system_path)
    assert codex and python and shutil.which("bwrap", path=system_path)
    monkeypatch.setenv("PATH", system_path + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("OPENAI_API_KEY", "tinyrig-environment-canary")

    repository = tmp_path / "repository"
    owned = repository / "builder"
    shared = repository / "shared" / "contract.txt"
    sibling = repository / "sibling" / "private.txt"
    home = tmp_path / "codex"
    auth = home / "auth.json"
    for path in (owned, shared.parent, sibling.parent):
        path.mkdir(parents=True)
    for path in (owned / "input.txt", shared, sibling):
        path.write_text("unchanged", encoding="utf-8")
    auth_canary = '{"auth_mode":"apikey","OPENAI_API_KEY":"tinyrig-file-canary"}'
    seat = SeatSpec(
        name="builder", template="builder", prompt="Run the TinyRig sandbox diagnostic.",
        capabilities=frozenset({"message", "build", "file_read", "file_write"}),
        read=(shared.parent,), write=(owned,),
        model="gpt-5.3-codex",
    )

    def shell_reply(n):
        if n not in (1, 3):
            return None
        output_file = "writable.txt" if n == 1 else "read-only.txt"
        args = [python, "-B", "-c", SHELL_PROBE, str(owned), str(shared), str(sibling), str(auth),
                str(native_provider.server_address[1]), output_file]
        return {
            "id": f"exec_{n}", "type": "function_call", "name": "exec_command",
            "call_id": f"call_{n}", "arguments": json.dumps({"cmd": shlex.join(args), "login": False}),
            "status": "completed",
        }

    native_provider.response_item = shell_reply

    async def probe():
        completed = asyncio.Queue()

        def event(method, params):
            if method == "turn/completed":
                completed.put_nowait(params["turn"])

        async def reject_dynamic_tool(*_):
            raise AssertionError("This test uses the native shell only")

        runtime = CodexRuntime(home, tmp_path / "seats", {seat.name: seat}, event, reject_dynamic_tool,
                               executable=codex)
        await runtime.open()
        try:
            (tmp_path / "toolchains/tool.txt").touch()
            (tmp_path / "shared/tester").mkdir()
            (tmp_path / "shared/tester/fixture.elf").write_bytes(b"\x7fELF\0")
            auth.write_text(auth_canary, encoding="utf-8")
            thread = await runtime.start(seat, native_tools(seat), 1)
            for writable in (True, False):
                turn_id = await runtime.turn(seat, thread, "Run the shell canaries", writable=writable)
                result = await asyncio.wait_for(completed.get(), 15)
                assert result["id"] == turn_id and result["status"] == "completed", result
        finally:
            await runtime.close()

    asyncio.run(probe())
    assert len(native_provider.captures) == 4
    tool_names = {tool.get("name") for tool in native_provider.captures[0]["tools"]}
    assert {"exec_command", "write_stdin", "send_seat_message"} <= tool_names
    assert tool_names.isdisjoint({"list_directory", "read_file", "write_file", "read_shared_file", "write_shared_file"})
    for n, writable in ((1, True), (3, False)):
        output = next(item["output"] for item in native_provider.captures[n]["input"]
                      if item.get("call_id") == f"call_{n}" and item["type"] == "function_call_output")
        marker = "TINYRIG_NATIVE_PERMISSIONS="
        assert marker in output, output
        permissions = json.loads(output.split(marker, 1)[1])
        assert permissions == {
            "scratch_write": True, "toolchains_read": True, "toolchains_write": False,
            "own_share_write": True, "peer_share_read": True, "peer_share_write": False, "share_root_write": False,
            "shared_read": True, "shared_write": False,
            "owned_read": True, "owned_write": writable,
            "sibling_read": False, "sibling_write": False,
            "private_auth_read": False, "private_auth_write": False,
            "api_key_in_environment": False, "host_loopback": False,
        }
    assert (owned / "writable.txt").read_text(encoding="utf-8") == "tinyrig canary"
    assert not (owned / "read-only.txt").exists()
    assert shared.read_text(encoding="utf-8") == sibling.read_text(encoding="utf-8") == "unchanged"
    assert auth.read_text(encoding="utf-8") == auth_canary
