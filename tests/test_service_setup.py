import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def service_setup(tmp_path):
    bin_dir = tmp_path / "venv with spaces/bin"
    bin_dir.mkdir(parents=True)
    calls = tmp_path / "calls.jsonl"
    repo = tmp_path / "project"
    repo.mkdir()
    factory = repo / "factory $.toml"
    project = repo / "project %.toml"
    factory.touch()
    project.touch()
    config = tmp_path / "config % with spaces"
    state = tmp_path / "state"
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "TINYRIG_VENV": str(bin_dir.parent),
        "XDG_CONFIG_HOME": str(config),
        "SERVICE_TEST_CALLS": str(calls),
        "SERVICE_TEST_REPOSITORY": str(repo),
    }

    stub = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
tool = Path(sys.argv[0]).name
assert "TINYRIG_INBOX_PASSWORD" not in os.environ
with open(os.environ["SERVICE_TEST_CALLS"], "a") as calls:
    calls.write(json.dumps([tool, *sys.argv[1:]]) + "\n")
if tool == "tinyrig":
    print(json.dumps({
        "repository": os.environ["SERVICE_TEST_REPOSITORY"],
        "factory_path": sys.argv[sys.argv.index("--factory") + 1],
        "project_path": sys.argv[sys.argv.index("--project") + 1],
    }))
elif tool == "codex":
    marker = Path(os.environ["CODEX_HOME"]) / "signed-in"
    if sys.argv[2] == "status":
        sys.exit(0 if marker.exists() else 1)
    assert sys.argv[2] == "--device-auth"
    marker.touch()
"""
    for tool in ("tinyrig", "tinyrigd", "codex", "systemctl"):
        executable = bin_dir / tool
        executable.write_text(stub)
        executable.chmod(0o755)
    command = [
        ROOT / "scripts/service", "--factory", factory, "--project", project,
        "--name", "tinyrig-test", "--state-dir", state, "--inbox-port", "8766",
    ]
    unit_file = config / "systemd/user/tinyrig-test.service"
    env_file = config / "tinyrig/services/tinyrig-test.env"
    return command, env, unit_file, env_file, state, calls


def test_service_setup_is_private_idempotent_and_start_is_explicit(service_setup):
    command, env, unit_file, env_file, state, calls = service_setup
    result = subprocess.run(
        command, env=env | {"TINYRIG_INBOX_PASSWORD": 'fake "$HOME"\\secret%'},
        check=True, capture_output=True, text=True,
    )
    assert "secret" not in result.stdout
    unit = unit_file.read_text()
    settings = env_file.read_text()
    assert 'venv with spaces/bin/tinyrigd"' in unit
    assert '"--inbox-port" "8766"' in unit
    assert "project %%.toml" in unit
    assert "EnvironmentFile=" in unit and "config %% with spaces" in unit
    assert "secret" not in unit
    assert 'TINYRIG_INBOX_PASSWORD="fake \\"$HOME\\"\\\\secret%"' in settings
    assert stat.S_IMODE(unit_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert not state.exists()
    assert [json.loads(line)[0] for line in calls.read_text().splitlines()] == ["tinyrig"]

    subprocess.run(command + ["--login", "--start"], env=env | {"TINYRIG_INBOX_PASSWORD": "replacement"},
                   check=True)
    assert unit_file.read_text() == unit
    assert env_file.read_text() == settings
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert (state / "codex/signed-in").is_file()
    assert [json.loads(line) for line in calls.read_text().splitlines()][-4:] == [
        ["codex", "login", "status"],
        ["codex", "login", "--device-auth"],
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "tinyrig-test.service"],
    ]


@pytest.mark.parametrize("existing", ["unit", "env"])
def test_service_setup_preserves_unrelated_files(service_setup, existing):
    command, env, unit_file, env_file, _state, _calls = service_setup
    protected, other = (unit_file, env_file) if existing == "unit" else (env_file, unit_file)
    protected.parent.mkdir(parents=True)
    protected.write_text("operator-owned content")
    protected.chmod(0o600)
    result = subprocess.run(command + ["--start"], env=env, capture_output=True, text=True)
    assert result.returncode == 1
    assert "already exists" in result.stderr
    assert protected.read_text() == "operator-owned content"
    assert not other.exists()
