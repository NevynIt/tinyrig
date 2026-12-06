# TinyRig

TinyRig runs a small software development team on Codex. The factory defines professions and permissions. The project assigns those professions to named seats. A deterministic Python service keeps the backlog, messages, and seat-to-conversation mappings in SQLite. Codex stores and executes the native conversations.

## Quick start

Use Linux with a working Codex sandbox, Python 3.11 or later, and Codex CLI 0.174.0. That is the tested App Server version. Check the [Codex Linux sandbox requirements](https://learn.chatgpt.com/docs/sandboxing) before running roles with shell access.

From the checkout, install TinyRig and verify the example.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
tinyrig validate --factory factory.toml --project examples/two-modules/project.toml
```

Sign in with the normal Codex client using TinyRig's private Codex home. Use a disposable copy of the demo so the team can edit it.

```bash
state_dir=$(mktemp -d)
demo=$(mktemp -d)
cp -R examples/two-modules/. "$demo/"
export TINYRIG_STATE_DIR="$state_dir"
printf 'TinyRig state directory %s\n' "$state_dir"
CODEX_HOME="$state_dir/codex" codex login --device-auth
read -rsp 'Choose an Inbox password: ' TINYRIG_INBOX_PASSWORD
export TINYRIG_INBOX_PASSWORD
printf '\n'
tinyrig start --factory factory.toml --project "$demo/project.toml"
```

Open [TinyRig Inbox](http://127.0.0.1:8765) as `operator` using the password you set. Send the Strategist a question. Check **Authorize work described in this message** when you want the team to work on an objective. The [Label Line demo](examples/two-modules/README.md) includes an objective that exercises both modules, the public contract, integration, and verification.

In another terminal, set `state_dir` to the printed path. The service runs when the browser is closed.

```bash
tinyrig --state-dir "$state_dir" status
tinyrig --state-dir "$state_dir" inspect formatter
tinyrig --state-dir "$state_dir" task list
tinyrig --state-dir "$state_dir" stop
```

See the [configuration and operations guide](docs/operations.md) for private remote access, systemd deployment, and recovery.

## Verification

```bash
pip install -e '.[test]'
python -m pytest -q
TINYRIG_NATIVE_PROBE=1 python -m pytest -q tests/test_codex.py
(cd examples/two-modules && python3 -B -m unittest discover -s tests)
```

The optional protocol test runs the real App Server against a loopback test provider without a Codex account. It checks the actual instruction payload, native tool selection, named permission profiles, events, and resumption. The authenticated smoke uses the same service engine and a disposable copy of the example. It consumes Codex allowance and temporarily copies an existing native login into a private Codex home.

```bash
python scripts/smoke_codex.py --auth-from "${CODEX_HOME:-$HOME/.codex}/auth.json"
```
