# Configuration and operations

## Architecture

An authenticated loopback Inbox and an owner-only Unix socket call the same TinyRig operations. The async service serializes changes to one SQLite database. It wakes a declared seat when there is admissible work. The native Codex App Server runs on private stdio, executes one turn per seat at a time, and reports completion and usage.

| Source | Owns |
| --- | --- |
| `factory.toml` | Professions, base instructions, selected procedures, capability ceilings, and default policies |
| `project.toml` | Project constraints, directory layout, seat instances, and permitted overrides |
| `project.db` | Approved objectives, tasks, messages, runtime state, context generations, and operator settings |
| Private native Codex home | Native login, generated configuration, and conversation history |

## Configuration reference

Both TOML files use `schema_version = 1`. Copy the shipped [factory](../factory.toml) and [example project](../examples/two-modules/project.toml).

| Table | Fields |
| --- | --- |
| Factory `[factory]` | `name`, `version` |
| Factory `[common]` and `[fragments]` | Shared `culture` and `protocol`, plus named instruction strings |
| Factory `[skills.NAME]` | `description`, `instructions` |
| Factory `[templates.NAME]` | `base_prompt`, optional `parameters`, `fragments`, `skills`, `capabilities`, `read`, `write`, `web_search`, `model`, `models` (allowed overrides), `effort`, `max_effort` |
| Project `[project]` | `name`, pinned `factory` and `factory_version`, `repository` relative to the project file or absolute, `instructions`, optional `inbox_seat` and `manager_seat` |
| Project `[paths]` | Named repository-relative directories |
| Project `[seats.NAME]` | `template`, its required parameter values, optional `instructions` and narrower grants, skills, capabilities, model, or effort |
| Both `[watchdog]` | `enabled`, `interval_minutes` |
| Both `[context]` | `warning_threshold`, `rotation_threshold`, `checkpoint_threshold` as fractions |
| Both `[budget]` | `enabled`, `pacing = "linear"`, `remaining_at_reset`, `tolerance` as percentages, `max_concurrent`, `auto_redeem_reset = false` |
| Both `[tasks]` | `max_active_per_seat`, `require_acceptance = true` |

Use `${name}` to substitute a path binding or required seat parameter in templates and instructions. Create owned directories before validation. Writable directories must belong to one seat. The Project Manager is the sole seat with task-management authority. The operator can perform all administrative operations. Capabilities are `message`, `task_read`, `task_manage`, `task_report`, `file_read`, `file_write`, `build`, and `web_search`.

Run `tinyrig validate` after edits, then restart the service. Inherited Codex tools, project instructions, hooks, and plugin integrations are disabled. `inspect` shows effective seat settings and allowed tools. Role tools stored in an existing native generation update after `tinyrig context rotate SEAT`. The service checks current capability permissions on every tool call, including calls from an older generation's tool list.

The scoped UTF-8 file tools enforce seat ownership and started-task scope. A shell-capable role uses the native named sandbox with network off. Its writable profile is selected only when an authorized assignment covers its full writable scope. For a narrower assignment, use the scoped text tool for edits and the read-only shell for checks. Assign Builder the whole configured output directory when it needs to generate artifacts. The Researcher may use hosted search. Publishing Git changes is an operator action.

## Persistent service and private Inbox

Use a dedicated non-root Linux account with a supported Codex sandbox. Give the service a private state directory outside the product repository. Start and stop it through systemd.

1. Install TinyRig into `~/.local/share/tinyrig/venv`. Install or locate `codex` on the service PATH. Set an absolute `--codex` executable in the unit if needed.
2. Place the TOML files under `~/.config/tinyrig/`. Set the project's `repository` to the product checkout. Run `CODEX_HOME="$HOME/.local/state/tinyrig/codex" codex login --device-auth`.
3. Put `TINYRIG_INBOX_PASSWORD=…` in `~/.config/tinyrig/service.env` and restrict the file to mode `0600`. The password enables the Inbox on port 8765. Omit it for a terminal-only service.
4. Copy [tinyrig.service](../packaging/tinyrig.service) to `~/.config/systemd/user/`. Run `systemctl --user daemon-reload` and `systemctl --user enable --now tinyrig`. Enable systemd user lingering on the development host to keep the service running after logout. Check logs with `journalctl --user -u tinyrig`.

For private access from a Tailscale computer or phone, run `tailscale serve --bg http://127.0.0.1:8765` on the host. Open its private HTTPS URL and sign in as `operator`. An SSH tunnel also works. [Tailscale Serve documentation](https://tailscale.com/kb/1312/serve)

## Operating and recovering

The terminal uses the private state directory and accepts `--state-dir` or `TINYRIG_STATE_DIR`. The default is `$XDG_STATE_HOME/tinyrig`, or `~/.local/state/tinyrig` when `XDG_STATE_HOME` is unset. Run `tinyrig COMMAND --help` for command arguments. For terminal-only approvals, run `tinyrig objective authorize "Approved scope"` and send the returned objective ID to the Strategist with `tinyrig seat send strategist "Approved objective O001"`.

| Operation | Behaviour |
| --- | --- |
| `seat start/stop/resume SEAT` | Create the first native session, stop delivery, or resume the same ID |
| `message list SEAT` | Inspect recent routing receipts, including failed or uncertain turns |
| `message retry ID` | Explicitly retry after checking the effects of the prior delivery |
| `watchdog status` | Show the default 30-minute timer and its last Project Manager reminder |
| `budget status` | Inspect reset windows, pacing, reserve, and hard limits |
| `budget pause`, `budget resume`, `budget resume --override` | Pause work, restore normal pacing, or deliberately admit discretionary work with unknown or ahead-of-pace telemetry. A known provider limit still blocks admission |
| `context status/history/rotate` | Inspect usage, generations, and safe rotation. Use `rotate SEAT --checkpoint` for an explicitly agreed stalled assignment |

A running turn can outlive a closed browser. After a server crash, TinyRig resumes existing thread IDs. Deliveries without a known completion are marked uncertain. Task completion still requires verification and acceptance. Keep the private state directory and native Codex home together in backups.

For native terminal history, first stop TinyRig, then use `CODEX_HOME=STATE_DIR/codex codex resume THREAD_ID` over SSH under the service account. Inspect the history without submitting a turn, close the native client, then restart TinyRig. TinyRig keeps its App Server private because native clients with direct control can start turns outside its routing and permission checks. Desktop attachment to the exact managed threads has not been validated. [Codex remote connections](https://learn.chatgpt.com/docs/remote-connections)

## Release limits

- A Linux host must support Codex's sandbox to run Builder and other native shell checks. The development host rejected user/network namespace creation, and native shell execution failed closed there. Scoped file operations use their own checked path and task permissions.
- Task priorities are for Project Manager scheduling. TinyRig admits queued work using reported allowance windows, a concurrency cap, and essential-message priority. Shared account activity can change those windows at any time.
- TinyRig retains ambiguous deliveries for explicit review. Restart or rotation can require operator intervention when the native runtime stops during a turn.
