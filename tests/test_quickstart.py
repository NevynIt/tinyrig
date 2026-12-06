import json
import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def executable(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env python3\n" + source)
    path.chmod(0o755)


def test_setup_reuses_a_venv_and_rejects_an_occupied_directory(tmp_path):
    environment = tmp_path / "TinyRig environment"
    pip_calls = tmp_path / "pip.jsonl"
    executable(environment / "bin/python", r"""
import json, os, sys
with open(os.environ["QUICKSTART_CALLS"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
""")
    (environment / "pyvenv.cfg").touch()
    run_env = os.environ | {"TINYRIG_VENV": str(environment), "QUICKSTART_CALLS": str(pip_calls)}
    for args in ([], ["--test"]):
        subprocess.run([SCRIPTS / "setup", *args], env=run_env, cwd=tmp_path, check=True)
    calls = [json.loads(line) for line in pip_calls.read_text().splitlines()]
    assert calls == [
        ["-m", "pip", "--disable-pip-version-check", "install", str(ROOT)],
        ["-m", "pip", "--disable-pip-version-check", "install", f"{ROOT}[test]"],
    ]

    occupied = tmp_path / "occupied"
    occupied.mkdir()
    keep = occupied / "keep"
    keep.write_text("operator file")
    result = subprocess.run(
        [SCRIPTS / "setup", "--venv", occupied], env=run_env, text=True, capture_output=True,
    )
    assert result.returncode == 1
    assert "not a virtual environment" in result.stderr
    assert keep.read_text() == "operator file"


def test_demo_preserves_work_and_requires_explicit_login_and_start(tmp_path):
    environment = tmp_path / "venv"
    destination = tmp_path / "A demo"
    destination.mkdir()
    state = tmp_path / "state"
    calls = tmp_path / "calls.jsonl"
    run_env = os.environ | {"TINYRIG_VENV": str(environment), "QUICKSTART_CALLS": str(calls)}
    run_env.pop("TINYRIG_INBOX_PASSWORD", None)
    executable(environment / "bin/tinyrig", r"""
import json, os, sys
with open(os.environ["QUICKSTART_CALLS"], "a") as log:
    log.write(json.dumps(["tinyrig", *sys.argv[1:]]) + "\n")
""")
    codex = tmp_path / "codex"
    executable(codex, r"""
import json, os, sys
from pathlib import Path
assert "TINYRIG_INBOX_PASSWORD" not in os.environ
home = Path(os.environ["CODEX_HOME"])
with open(os.environ["QUICKSTART_CALLS"], "a") as log:
    log.write(json.dumps(["codex", str(home), *sys.argv[1:]]) + "\n")
marker = home / "signed-in"
if sys.argv[2] == "status":
    sys.exit(0 if marker.exists() else 1)
assert sys.argv[2] == "--device-auth"
marker.touch()
""")

    command = [SCRIPTS / "demo", destination, "--state-dir", state, "--codex", codex]
    configs = ["--factory", str(destination / "factory.toml"), "--project", str(destination / "project.toml")]
    subprocess.run(command, env=run_env, cwd=tmp_path, check=True)
    assert (destination / "project.toml").is_file()
    assert (destination / "factory.toml").read_bytes() == (ROOT / "factory.toml").read_bytes()
    assert not state.exists()

    doc = destination / "docs/usage.md"
    doc.write_text("operator edits")
    subprocess.run(command + ["--login", "--start"], env=run_env | {"TINYRIG_INBOX_PASSWORD": "fake-secret"},
                   cwd=tmp_path, check=True)
    assert doc.read_text() == "operator edits"
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert [json.loads(line) for line in calls.read_text().splitlines()] == [
        ["tinyrig", "validate", *configs],
        ["tinyrig", "validate", *configs],
        ["codex", str(state / "codex"), "login", "status"],
        ["codex", str(state / "codex"), "login", "--device-auth"],
        ["tinyrig", "start", *configs, "--state-dir", str(state), "--codex", str(codex), "--inbox-port", "8765"],
    ]

    occupied = tmp_path / "existing"
    occupied.mkdir()
    (occupied / "keep.md").write_text("leave intact")
    result = subprocess.run(
        [SCRIPTS / "demo", occupied, "--state-dir", state],
        text=True, env=run_env, capture_output=True,
    )
    assert result.returncode == 1
    assert "already contains work" in result.stderr
    assert list(occupied.iterdir()) == [occupied / "keep.md"]
