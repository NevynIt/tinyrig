# TinyRig operator manual

## Install and try the example

Run these scripts from a TinyRig checkout on Linux. Use Python 3.11 or later and Codex CLI 0.174.0, the version exercised by the release tests. On Linux, ensure the distro version of `bwrap` is first on the path used by Codex. Use a host or SSH session with working user and network namespaces for native shell roles. [Codex Linux sandbox prerequisites](https://learn.chatgpt.com/docs/sandboxing#prerequisites)

| Command | Use |
| --- | --- |
| `./scripts/setup` | Install or update this checkout in a dedicated external virtual environment |
| `./scripts/setup --test` | Include automated test dependencies |
| `./scripts/demo` | Copy and validate the sample in your private data directory |
| `./scripts/demo --login --start` | Sign in to the sample's native Codex home and start it in the foreground |
| `./scripts/demo PATH --start` | Use a separate demo checkout with its own runtime state |
| `./scripts/service --factory PATH --project PATH --login --start` | Configure a persistent user service for an existing project |

Use `--venv PATH` or `TINYRIG_VENV` to select the same custom environment across scripts. The default executable directory is `~/.local/share/tinyrig/venv/bin` unless `XDG_DATA_HOME` is set. Add it to your terminal PATH or use the printed executable path.

The foreground demo prints its Inbox address and state directory. Use `operator` (or set `TINYRIG_INBOX_USERNAME` in the service environment) and the password supplied at startup. An empty password starts a terminal-only instance. The [Label Line walkthrough](../examples/two-modules/README.md) includes an objective to authorize and the outputs to verify. Closing or refreshing Inbox has no effect on server work. Use the persistent user service for work that should continue after the terminal closes.

## Bring a project

1. Copy the [example project](../examples/two-modules/project.toml) into your project or operator configuration directory.
2. Select a [factory](../factory.toml). The names and versions in the project must match it.
3. Create and bind the actual directories. Give each writing seat disjoint ownership. Put known shared inputs and their exact paths within the intended seats' read scopes.
4. Run `tinyrig validate --factory PATH --project PATH`. Start through `scripts/service` or `tinyrig start` with the same options.
5. Check role prompts and permissions with `tinyrig --state-dir PATH inspect SEAT`. Configure models and narrower seat grants in TOML. Validate and restart after changes. Rotate a seat to update the native tool catalogue on an existing conversation.

| Configuration | Contents |
| --- | --- |
| Both `schema_version` | Set to `1` |
| Factory `[factory]`, `[common]`, `[fragments]` | Identity and version, shared culture and protocol, named instruction text |
| Factory `[skills.NAME]` | Description and on-demand instructions |
| Factory `[templates.NAME]` | Base prompt, parameters, fragments, skills, capabilities, read/write roots, model and allowed overrides, effort and maximum effort, hosted search |
| Project `[project]` | Name, pinned factory name/version, repository path, project instructions, Inbox seat, Project Manager seat |
| Project `[paths]`, `[seats.NAME]` | Named repository-relative directories. Each seat selects its template, supplies its required parameters, and may narrow grants and add its own instructions |
| Both `[watchdog]` | `enabled`, `interval_minutes`. The default interval is 30 minutes |
| Both `[budget]` | `enabled`, `pacing`, `remaining_at_reset`, `tolerance`, `max_concurrent`, `minimum_remaining`, `auto_redeem_reset` |
| Both `[tasks]` | `max_active_per_seat`, `require_acceptance` |

Use `${name}` in templates for a path binding or required seat parameter. Capabilities are `message`, `task_read`, `task_manage`, `task_report`, `file_read`, `file_write`, `build`, `web_search`, and `git_commit`. Keep `require_acceptance = true` and `auto_redeem_reset = false`.

The stock factory provides Strategist, Project Manager, Architect, Researcher, Documentation, Implementer, Testing, Builder and Integrator. A project can also declare these optional seats.

| Template | Judgment | Project binding |
| --- | --- | --- |
| `ux` | Usability and recovery across software and physical controls | `ux_path` for UX work |
| `reviewer` | Independent judgment on a scoped claim or change | The standard interface, module, integration, documentation and test paths |
| `hardware_evidence` | What operator-run bench checks actually establish | `evidence_path` for bench records |

Use separate writable directories for seats that own different work. Documentation can request a concept illustration from an operator with image tools and verify the returned asset before publishing it.

### Inspect every prompt layer

`tinyrig inspect SEAT` returns the assembled replacement base prompt and each ordered layer with its source. Add `--factory PATH --project PATH` to compile the same information offline. Role prompt, factory culture and protocol, selected fragments, project instructions, seat instructions, logical identity and file boundaries, and TinyRig's routing protocol are shown separately. Selected skills have their own instructions and load on demand. The native tool list, sandbox, model and effort are independent controls. Incoming messages, approved task details, and a structured handover, when applicable, are added at runtime.

`tinyrig prompt SEAT` shows the replacement instructions in reading order with each source labelled. Omit the seat to see all seats. Use `--format raw` with one seat for the exact text sent as Codex's base instructions, or `--format json` for the text and provenance together. Add `--factory PATH --project PATH` for offline use. Codex applies its own runtime context and platform instructions separately.

In `tinyrig inspect SEAT`, `tools` lists the TinyRig operations registered with Codex. The `permissions` section shows whether the seat also has native shell execution or hosted search. `prompt` displays TinyRig's instructions and their sources. Codex supplies the tool schemas and sandbox context at runtime.

Use the template's `base_prompt` to describe the judgment the profession owns. Keep project facts and local responsibilities in `project.toml`. Put the particular behavior, commands, and evidence needed for acceptance in the assignment or its check script. When a handoff crosses a seat boundary, put the result and the reason it matters in the message itself.

The same factory can serve a different project by changing the bindings and specialization in its project TOML. Edited configurations apply on restart. The server checks current permissions for every operation, including calls from an older generation's tool catalogue.

## Assign and verify work

Send a question through Inbox for discussion. Check **Authorize work described in this message** when the wording is ready to turn into a project objective. The service records the approval, and the Strategist routes the objective ID to the Project Manager. The Project Manager breaks it into dependent tasks, assigns each owner, and accepts verified submissions. A finished Codex turn does not complete its task.

| Action | Command |
| --- | --- |
| Show seats and current activity | `tinyrig status` |
| Record a CLI approval | `tinyrig objective authorize "Approved scope"`, then send its ID with `tinyrig seat send strategist "Approved objective O001"` |
| Inspect dependency, owner and evidence | `tinyrig task list` and `tinyrig task show T001` |
| Export recorded task events | `tinyrig task log` or `tinyrig task log T001 --format csv` |
| Grant a local integration commit | `tinyrig task authorize-commit T001` |
| Check delivery and retry | `tinyrig message list SEAT` and `tinyrig message retry ID` after reviewing the prior attempt |
| Pause or resume delivery to a seat | `tinyrig seat stop SEAT` or `tinyrig seat resume SEAT` |

Set `TINYRIG_STATE_DIR` or pass `--state-dir PATH` before any command that talks to a running instance. Without a script-specific path the default is `$XDG_STATE_HOME/tinyrig`, or `~/.local/state/tinyrig` when unset. Commands emit JSON. Use `tinyrig COMMAND --help` for inputs.

Local commit authorization binds one scoped, assigned task to the current branch and HEAD. The assigned seat can commit previously tracked regular files under that scope while the task is started. TinyRig keeps unrelated staging, refuses staging inside the approved scope, and records the commit in task history. The operator adds new files and pushes accepted changes. If an interrupted commit leaves an index lock, check the logged commit and inspect Git state before clearing the lock or granting another attempt.

Scoped text writes require a started assignment and remain within its write scope. The native shell uses a named Codex sandbox with network off. Its writable profile is selected when an authorized assignment covers its whole writable scope. For a narrower assignment, use the scoped text tool for edits and the read-only shell for verification. A separate hosted search grant can apply to the Researcher.

## Host the service privately

`scripts/service` prepares a user unit and retains existing operator settings. It prints the state directory and unit name. Add `--name NAME` and `--inbox-port PORT` for a second instance, and `--login` for first-time native login. `--start` enables and starts the named unit. Use `systemctl --user status NAME` or `journalctl --user -u NAME` to diagnose startup. Enable systemd user lingering on the development host if the service should stay up after logout. A [plain unit example](../packaging/tinyrig.service) is also available.

Keep the Inbox on loopback. For access from a phone or another computer on your private network, forward the port through SSH or run `tailscale serve --bg http://127.0.0.1:8765` on the host. Open its private HTTPS URL and sign in as `operator`. [Tailscale Serve documentation](https://tailscale.com/kb/1312/serve)

Use a private state directory outside the project repository. Back up the project database and native Codex home together. The database holds seats, tasks, messages, handovers, and settings. The native home holds login and conversation history. The TOML files remain authoritative for definitions.

For API-key mode, use Codex's `login --with-api-key` with `CODEX_HOME` pointing to the instance's `STATE_DIR/codex`. Prepare the instance with the service script first. Supply the key through standard input and start or restart the service after login. TinyRig reads the authentication mode from Codex at startup. [Codex authentication](https://learn.chatgpt.com/docs/app-server#authentication-modes)

## Recover and manage resources

- **Watchdog.** `tinyrig watchdog status` shows the interval and last reminder. Outstanding tasks can prompt the Project Manager to check a dormant owner. A quiet team with nothing actionable stays idle.
- **Budget.** `tinyrig budget status` reports allowance, window reset, pace, and reserve for ChatGPT sign-in. API-key sessions use the configured concurrency cap and skip ChatGPT allowance pacing. `budget pause` holds discretionary work in either mode. With ChatGPT sign-in, `budget resume` restores pacing and `budget resume --override` bypasses it. A positive `minimum_remaining` holds all new turns at or below its percentage in any current window and when fresh allowance data is unavailable. Use zero for ordinary API-key operation. The guard applies during an override. Give it headroom for unfinished turns and other apps sharing the account.
- **Context.** Seats keep the same native thread through assignments and compaction. With ChatGPT sign-in, Codex chooses when to compact. With API-key login, TinyRig sets Codex's native auto-compaction trigger to 180,000 tokens on start and resume. This is a compaction trigger. An individual request can exceed it. `tinyrig context status` shows occupancy for visibility. Legacy `[context]` thresholds are accepted and ignored. [Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference#model_auto_compact_token_limit)
- **Fresh thread.** Use `tinyrig context rotate SEAT` for a deliberate reset at the next safe assignment boundary. At an agreed stalled checkpoint use `--checkpoint`. The new thread receives a short handover and messages stay with the seat. `context history SEAT` shows generations and the handover. On upgrade, pending rotations from the old policy that could have been automatic are marked failed. Reissue a request you still want.
- **Restart.** The server resumes the same native thread IDs. Deliveries without known completion become uncertain. Review effects before retrying. An active native turn blocks retry until it can safely resume. Work never becomes accepted solely because a turn disappeared.
- **Native history.** Stop the service. In an empty directory outside your checkouts, run `CODEX_HOME=STATE_DIR/codex codex resume THREAD_ID --cd "$PWD" -a never` over SSH under the service account. Inspect the history without submitting a turn, close the client, then restart TinyRig. This workflow was verified with the native terminal client. Direct desktop attachment to the private managed App Server remains unverified. [Codex remote connections](https://learn.chatgpt.com/docs/remote-connections)

## Verify

Use `./scripts/setup --test` once. `./scripts/check` runs the deterministic suite and example tests. From a host with distro `bwrap`, `./scripts/check --native` also drives the actual App Server, checks the model request and named profiles, and tests native shell file and network boundaries with a local test provider.

For an authenticated smoke, add `--live-auth PATH/TO/auth.json --minimum-remaining 52` to the check command. It uses a disposable repo and copies the native login temporarily into a private Codex home. Use the Label Line objective for a longer native acceptance run. Check host and bench firmware results separately on embedded projects.

[Acceptance evidence](acceptance.md)
