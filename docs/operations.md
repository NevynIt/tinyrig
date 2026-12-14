# Operate a TinyRig service

For your first run, start with the [demo](../README.md#try-it) and [follow an objective through Inbox](guide/README.md). To bring your own repository, [configure and validate the team](configuration.md#bring-a-project) before starting the service.

- [Host the service privately](#host-the-service-privately) and [select an instance](#select-an-instance).
- [Review work](#assign-and-verify-work), [use Inbox controls](#inbox-controls), and [manage message queues](#seat-priority-and-message-queues).
- [Manage usage and recover sessions](#recover-and-manage-resources).
- [Set up toolchains, devices, or containers](#optional-host-setups) and [verify TinyRig itself](#verify).

## Host prerequisites

Use Linux with Python 3.11 or later and Codex CLI. The release checks exercised Codex CLI 0.174.0. Native shell seats need the distribution's Bubblewrap (`bwrap`) first on Codex's `PATH` and a host or SSH session with working user and network namespaces. [Codex Linux sandbox prerequisites](https://learn.chatgpt.com/docs/sandboxing#prerequisites)

Run `./scripts/setup` from the TinyRig checkout. It installs into an external virtual environment, normally `~/.local/share/tinyrig/venv` or `$XDG_DATA_HOME/tinyrig/venv`. Use the printed CLI path or add the environment's `bin` directory to `PATH`. Set `TINYRIG_VENV` or pass `--venv PATH` consistently to `setup`, `demo`, `service`, and `check` to use a custom path.

For a separate foreground demo, run `./scripts/demo PATH --login --start` with a fresh destination. Omit `--start` to prepare and validate it without launching. For a terminal-only demo, leave the Inbox password blank. If another instance already uses the default port, add `--inbox-port PORT`.

## Host the service privately

From the target project directory, run `/path/to/tinyrig/scripts/service --login --start`. The script prepares a systemd user unit, prints its name and private state directory, and signs Codex in to that instance's home. Use `--login` for first-time sign-in. Set a nonempty Inbox password during the first setup to enable browser access. The script retains existing operator settings on repeat runs. Use `--inbox-port PORT` for a second Inbox and `--name NAME` for a custom unit name.

Use `systemctl --user status NAME` and `journalctl --user -u NAME` if startup fails, and `systemctl --user restart NAME` to reload configuration. Enable systemd user lingering on the development host if work needs to continue after logout. Once the instance has a Codex login, `tinyrig start` can also run it in the foreground. To enable Inbox that way, supply `TINYRIG_INBOX_PASSWORD` in the process environment. [Example systemd unit](../packaging/tinyrig.service)

Keep Inbox on loopback. To reach it remotely, forward the port over SSH or use private Tailscale Serve, for example `tailscale serve --bg http://127.0.0.1:8765`. Sign in as `operator` unless `TINYRIG_INBOX_USERNAME` sets another username in the service environment. [Tailscale Serve documentation](https://tailscale.com/kb/1312/serve)

For API-key mode, prepare the unit first, then run Codex's `login --with-api-key` with `CODEX_HOME` pointing to the instance's `STATE_DIR/codex`. Supply the key through standard input. Start or restart TinyRig after login so it reads the authentication mode from Codex. [Codex authentication](https://learn.chatgpt.com/docs/app-server#authentication-modes)

### Select an instance

Run live commands from the project directory or a subdirectory. TinyRig derives a private state directory from the project configuration path, under `$XDG_STATE_HOME/tinyrig` or `~/.local/state/tinyrig`. `tinyrig validate` reports the configuration and state paths. From elsewhere, or for a custom state directory, use `tinyrig --state-dir PATH COMMAND` or set `TINYRIG_STATE_DIR`. The flag takes precedence. If the control socket is missing, verify the state path and check whether the service is running.

Keep state outside the repository. Stop the service before backing up `project.db` and the private `codex/` home together. The database holds seats, tasks, messages, handovers, and operator settings. The Codex home holds native login and conversation history. The TOML files define the team.

## Assign and verify work

In Inbox, send questions and feedback with the approval box clear. To approve a defined scope, check **Authorize work described in this message**. For terminal-only use, record the scope with `tinyrig objective authorize "Approved scope and success check"`, then route the returned ID with `tinyrig seat send strategist "Approved objective O001"`. Substitute the actual objective ID and configured Inbox seat. For ordinary CLI messages, use `tinyrig seat send SEAT "QUESTION"` and read replies with `tinyrig message list SEAT`.

The Project Manager coordinates assignments and reviews submissions. Use task views to check the recorded acceptance decision after a seat submits evidence.

| Action | Command |
| --- | --- |
| Check the running team or a seat | `tinyrig status`, `tinyrig seat list`, `tinyrig seat status SEAT` |
| Inspect objectives, tasks, and evidence | `tinyrig objective list`, `tinyrig task list`, `tinyrig task show TASK` |
| Read or export task history | `tinyrig task log TASK`, or add `--format csv` |
| Assign or transfer work | `tinyrig task assign TASK SEAT`. Transfer an assigned or stalled task once the old owner is idle |
| Hold a task or lift its hold | `tinyrig task pause TASK --reason "REASON"`, `tinyrig task unpause TASK` |
| Close a failed or superseded task | `tinyrig task close-failed TASK --reason "REASON"`, `tinyrig task obe TASK --reason "REASON"` |
| Authorize one scoped local commit | `tinyrig task authorize-commit TASK` |

A task hold blocks new assignment delivery, task starts, and managed writes, and asks the owner to stop at a safe checkpoint. Commands already in flight can finish. Unpausing preserves the assignment and any separate blocker. Closing a task preserves its history and leaves dependencies on that task unsatisfied.

Commit authorization binds the assignment to the current branch and HEAD. The assigned seat can commit previously tracked regular files within the approved scope during a started task. TinyRig preserves unrelated staging, refuses staging within the scope, and logs the commit. The operator adds new files and pushes accepted changes. If an interrupted commit leaves an index lock, check the task log and Git state before clearing the lock or authorizing another attempt.

Use `tinyrig COMMAND --help` for arguments and options.

## Inbox controls

Open **Seat activity** in the header to see linked tasks, running seats, queued work, budget waits, and stalled tasks.

| Control | What you can do |
| --- | --- |
| **Tell me more** or **Objectives** | Read task wait reasons or inspect approved scope and task counts |
| **Queued messages** | Expand a waiting message to read it and request **Force send** |
| **Tell me more → Deliveries needing attention** | Follow an uncertain delivery or one blocked by Codex to its conversation |
| **Codex sessions** or a seat name | Read a current or archived Codex conversation while the service runs |
| **Standing authorizations** | Read or edit decisions that apply within approved objectives |
| **Models and reasoning → Edit** | Choose a model and reasoning level offered by Codex. The saved override applies on the next turn, keeps the conversation, and survives a restart. **Use factory settings** restores the TOML defaults for the seat |
| **Dictate message** or **Read aloud** | Dictate into the draft on browsers with speech recognition in a secure context. Review the draft before sending. Read a message aloud on browsers with speech synthesis |

Open the allowance ring to adjust the outer pacing dial and the inner reset target. Inbox previews changes and saves them after 10 seconds without another adjustment. **Stop** holds normal admission while active turns finish. **Use now** lets work use the headroom above the target as slots free up. **Set linear pacing** returns the outer dial to its midpoint. For an immediate discretionary hold, use `tinyrig budget pause`.

The next reset appears in the browser's local time. The 24-hour chart shows turns started per minute and allowance remaining in 15-minute buckets. **Linear baseline** shows an even drawdown to zero over the allowance window. **Dial plan** previews the current pacing and reserve settings. Resets and missing samples break the measured allowance line.

The Strategist has a [built-in operator quick reference](../tinyrig/operator-guide.md) and can explain these controls from Inbox.

### Standing authorizations and harness updates

Standing authorizations live in a 2 KiB file in project state. The operator and Strategist can update it. The Strategist checks it before asking for decisions and sends an Inbox note after an update. Use `tinyrig standing show` or `tinyrig standing set "DECISIONS"` from the host. To send a harness update labelled **Maintenance**, use `tinyrig maintenance send "UPDATE"`. `tinyrig maintenance list` shows the archive.

## Seat priority and message queues

The Strategist, Project Manager, and operator can inspect all seat queues. The Project Manager and operator can promote or cancel waiting messages and interrupt a turn to prioritize urgent work. Force send is an operator action.

| Action | Command |
| --- | --- |
| Inspect a seat's active delivery, held messages, and upcoming queue | `tinyrig queue list SEAT`. Use `--limit` and `--offset` to page through waiting messages |
| Promote messages in the listed order | `tinyrig queue reorder 42 17` |
| Force a waiting delivery | `tinyrig queue force 42` |
| Cancel a waiting message and keep the reason in history | `tinyrig queue cancel 42 --reason "Superseded by message 43"` |
| Promote a message and interrupt the recipient's active turn | `tinyrig queue interrupt 42` |

When normal admission is open, eligible operator messages to the Strategist and Strategist messages to the Project Manager come first. Forced messages come next, then manual promotions. If `prefer_warm_seats` is enabled, seats that finished a turn in their current conversation within the last 45 minutes get preference before seat priority is applied. Default seat priorities are 30 for the Inbox seat, 20 for Architect, 10 for the Project Manager, and 0 for other seats. Override them with `priority` in `[seats.NAME]`. Pending messages from the same sender to the same recipient keep their order, and promotion also moves earlier messages on that route forward. The initial Codex session check can briefly reserve a slot while other slots take work.

**Force send** can bypass TinyRig's budget hold for one message. The recipient still needs a free turn under the configured concurrency ceiling, any earlier queued message from the same sender goes first, and Codex can reject the turn at its account limit. Check the Inbox queue for the force-send receipt.

When budget admits new discretionary turns, `queue interrupt` can interrupt the recipient. If the recipient is idle and all turn slots are in use, use `tinyrig queue interrupt 42 --seat SEAT` to name an active seat. TinyRig keeps the interrupted delivery receipt and schedules the promoted message through the normal queue and budget rules.

## Recover and manage resources

### Allowance and pacing

`tinyrig budget status` explains the current admission decision. With ChatGPT sign-in and the budget enabled, the reset target is the percentage to keep in the longest allowance window. The configuration supplies the initial target. Change it in Inbox or with `tinyrig budget target PERCENT`. When allowance figures are available and pacing is active, TinyRig holds ordinary deliveries if **Plan** is at or below **Used**. A positive reset target also requires fresh allowance figures. The dynamic cap is one turn plus another for each two percentage points of available headroom, up to the configured cap. Status reports these as `max_concurrent` and `configured_max_concurrent`. Running turns finish when the cap falls.

Use `tinyrig budget pause` to hold discretionary work in either authentication mode. Some traffic, including operator messages and task results, can still proceed when admission is otherwise open. `tinyrig budget resume --override` uses available headroom without the pacing curve. The operator's reset target and provider account limits still apply with ChatGPT sign-in. Run `tinyrig budget resume` to restore default linear pacing. API-key sessions skip ChatGPT allowance pacing and use the configured concurrency cap. Legacy TOML `minimum_remaining` and `tolerance` are ignored.

### Sessions and delivery

- **Check a waiting or failed delivery.** Read `tinyrig message list SEAT` and `tinyrig context session SEAT`. Add `--generation NUMBER` for an earlier conversation. If a completion notification is missing, TinyRig checks the saved native turn. Unknown outcomes stay uncertain. Check for prior effects before using `tinyrig message retry ID` on a failed or uncertain regular message. Provider-blocked deliveries stay in history. TinyRig notifies the sender and can start a fresh conversation for later work.
- **Recover a seat.** TinyRig checks or reloads saved threads when work is eligible. A confirmed missing thread gets a new generation. A thread still running holds delivery to that seat. If the model is at capacity, TinyRig waits 30 seconds before checking the seat again and keeps the original delivery receipt. Other seats can continue. If App Server stops responding, TinyRig reconnects and uses the saved threads. Use `tinyrig seat stop SEAT` or `tinyrig seat resume SEAT` to control a seat directly.
- **Refresh instructions.** Restart at a quiet boundary after changing the TOML. Check the running layers with `tinyrig prompt SEAT`. To load a saved conversation immediately, use `tinyrig seat resume SEAT` and check for `thread_binding` set to `bound`. Resume activates the seat and keeps its thread and generation.
- **Inspect context or request a fresh thread.** Run `tinyrig context status` for occupancy. Codex handles native compaction within the same thread. With API-key login, TinyRig sets Codex's auto-compaction trigger to 180,000 tokens. Use `tinyrig context rotate SEAT` to request a fresh thread at a safe assignment boundary, or add `--checkpoint` at an agreed stalled checkpoint. The successor receives a short handover and the seat keeps its messages. `tinyrig context history SEAT` shows generations and handovers. Legacy `[context]` thresholds are ignored. Reissue a rotation if an upgrade marked it as a legacy pending request. [Codex compaction setting](https://learn.chatgpt.com/docs/config-file/config-reference#model_auto_compact_token_limit)
- **Check dormant tasks.** `tinyrig watchdog status` shows the interval and last reminder. Outstanding tasks can prompt the Project Manager to check a dormant owner. A team with nothing actionable stays idle.

For native terminal history, stop the service and use an empty directory outside your checkouts under the service account. Set `STATE_DIR` and `THREAD_ID` for the instance and run `CODEX_HOME="$STATE_DIR/codex" codex resume "$THREAD_ID" --cd "$PWD" -a never`. Inspect the history without submitting a turn, close the client, then restart the service. This was exercised with the native terminal client. Direct desktop attachment remains unverified. [Codex remote connections](https://learn.chatgpt.com/docs/remote-connections)

## Optional host setups

### Set up shared development tools

Every native shell seat gets a private writable `$TMPDIR` and read access to `$TINYRIG_TOOLCHAINS`. To let the team provision tools, add an Environment seat to your project:

```toml
[seats.environment]
template = "environment"
network_domains = ["example.org"]
```

Replace `example.org` with the exact hosts that supply the approved packages, including redirect destinations. TinyRig uses Codex's native network proxy for these hosts. The Environment seat can use the host's existing shell commands to install and verify versioned toolchains in `$TINYRIG_TOOLCHAINS` during an assigned task. Other shell seats can run those tools by path. Keep system-wide installation and machine administration with the operator.

### Give Hardware Testing access to the bench

Hardware Testing has native shell tools plus host bench tools by default. Use the shell for project-local checks. Register commands that need physical device access in a private `bench.toml` in the state directory shown by `tinyrig validate`. Save it as the service operator with mode `0600`. Define the commands for the hardware connected to that host.

```toml
[commands.swd-preflight]
description = "Discover the connected target over SWD without programming it"
argv = ["/usr/bin/openocd", "-c", "gdb_port disabled", "-c", "tcl_port disabled", "-c", "telnet_port disabled", "-f", "interface/cmsis-dap.cfg", "-f", "target/rp2040.cfg", "-c", "init", "-c", "targets", "-c", "shutdown"]
timeout = 20
```

The seat discovers registered commands and invokes them by name on a started task it owns. The service runs the fixed argument list from the state directory using its existing device permissions. Use an absolute executable outside the repository. Each run returns the exit status and up to 32 KiB of output, and adds a receipt to the task history. Add `task = "T004"` to bind a command to a particular task. For reset, programming and recovery, use trusted commands or scripts outside the project that check the fixture and target before acting. Choose a stable artifact path for a programming command and keep scripts and debugger configurations out of seat-writable directories. Keep the fixture's allowed operations and evidence in the bench instructions.

When a command takes an input file, put `{shared_file}` where its file path belongs in `argv`. The seat passes a path such as `builder/candidate.elf` relative to the project share in the `shared_file` field. TinyRig opens that file and supplies a Linux file-descriptor path to the command. The file stays in the producer's shared folder. For example, a command to count bytes uses `argv = ["/usr/bin/wc", "-c", "{shared_file}"]`.

Set `review = []` on a bench command to expose its exact argument list through the bench inspection tool. Add trusted absolute script or configuration paths to that list if the seat needs to read them as well. Choose review content that the seat can see.

Declare named physical USB ports in the same file. Hardware Testing can see the current USB identity and serial endpoint at each configured port. Set `baud` where the seat should be able to receive serial output.

```toml
[usb.target]
path = "3-1.2"
baud = 115200
```

The `path` is the Linux USB topology name in `/sys/bus/usb/devices`, which stays the same when the device reconnects to that port. The service account needs permission to open the corresponding tty. Hardware Testing can capture separately or pass the named port to a registered command that should run while serial is being captured. TinyRig timestamps command output and serial events in Unix seconds and records reconnects. A device without a tty can still appear in the port inventory.

Set `assert_dtr = true` for a device that waits for the serial host. TinyRig requests DTR each time it opens the port and records successful assertion or an open error.

Restart to load the registry. Rotate an existing Hardware Testing conversation once when adding the bench capability to a deployed factory, so Codex receives the new tools. Check the command list with `tinyrig inspect hardware_testing` while the service is running.

### Run the whole factory in a container

On Linux with rootless Podman, run `tinyrig container prepare` from your project. TinyRig builds a project image with Python, Git, Codex, and Bubblewrap. To initialize a fresh instance with an existing Codex login, add `--auth-file PATH/TO/auth.json`. A prepared state directory can keep its own login across container restarts.

Run prepare from an existing checkout, or start with `tinyrig container prepare --clone REPO DIRECTORY` and run the remaining commands from that directory. The cloned repo needs the TinyRig project and factory files. For an existing TinyRig project without Git, use `tinyrig container prepare --init-git` to initialize a `main` branch, then make the first commit with Git. The checkout and its Git metadata stay on the host and are mounted together. Use a standalone clone when a linked worktree keeps its Git metadata outside the project folder.

The prepare command prints the path to the private `container.toml`. Add packages under `packages` and rerun prepare to install them in the image. Select any USB devices needed by the factory by physical port and allowed IDs. Set `serial = true` for a port that should also expose its current serial interface.

For ALSA MIDI, add `alsa-utils` to `packages` and set `midi_sequencer = true` at the top of `container.toml`. Give the service account read and write access to `/dev/snd/seq`. This exposes the host's ALSA MIDI ports to the container. A bench command can run `aconnect -l` to list ports or call another installed MIDI tool for the assigned test.

```toml
packages = ["openocd", "usbutils"]

[usb.target]
path = "3-1"
ids = ["2e8a:0003"]
serial = true

[usb.probe]
path = "3-2"
ids = ["2e8a:000c"]
```

Run `tinyrig container start` in the same folder. Regular TinyRig commands still work there. Set `TINYRIG_INBOX_PASSWORD` before starting to publish Inbox on host loopback. `tinyrig stop` stops the container and preserves the workspace and state. With static USB mapping, restart the container after a board changes USB modes.

The project and private state are the host directories mounted in the container. TinyRig still gives each Codex seat its configured file and network permissions. The Git status tool shows seats the branch, revision, and changes within their allowed directories. Seats with commit authority can use the existing scoped commit workflow, and the operator can push from the host checkout with their usual Git credentials. USB commands in `bench.toml` run inside the container against the devices you selected. The Linux service account needs permission to open those devices. If access is granted through a supplementary group, set `keep_groups = true` and use the `crun` runtime, for example `runtime = "/usr/bin/crun"` in `container.toml`.

The Hardware Testing template's `bench_shell` capability lets the assignee run local USB commands in an active bench task. The device shell sees the mapped container devices, scratch and shared files, and runs without network access. The service account needs read/write access to the selected device nodes.

For a device that changes USB mode, enable hotplug for the factory. On the host, run `sudo python3 scripts/tinyrig-usb-hotplug install NAME /path/to/container.toml ACCOUNT` using the unprivileged factory account as `ACCOUNT`. Add the printed `usb_hotplug` setting and restart the factory once. The root-owned udev rules keep that factory's selected USB and serial nodes current as devices reconnect. Standard USB tools use `/dev/bus/usb`, and the selected serial endpoints appear under `/dev/bench-serial`. Rerun setup after changing the selected ports or IDs.

Set `sound = true` on a hotplug USB port to expose its ALSA controls, RawMIDI, and PCM playback and capture under `/dev/snd`. Install `alsa-utils` through the factory package list to use `amidi -l`, `aplay -l`, and `arecord -l`. Select the test device explicitly for playback or capture. The `midi_sequencer` setting separately enables the host ALSA sequencer. An operator can use `ids = ["*"]` on a dedicated test port whose firmware changes its USB ID. Other ports keep their own rules.

Set `trace = true` on a hotplug USB port and add `tcpdump` to the factory packages for capture evidence. The setup script enables Linux usbmon. Hardware Testing can set `trace_port` to that port's configured name when invoking the device shell. TinyRig starts a capture before the bench command, filters by the current USB device address, saves the PCAP, and returns capture statistics with its path. If the device re-enumerates during capture, start a new capture on its new address.

Run `tinyrig container start --manage-packages` under a host user service to let Environment manage system packages. A started Environment assignment can replace the managed list of Debian package names. TinyRig builds from the prepared base using its existing package sources, holds new turns while active work finishes, and restarts the factory with the same project and state. Environment receives the result and can read installed Debian versions in its package status tool before verifying the tools. The operator's base packages stay in `container.toml`.

## Verify

From the TinyRig checkout, run `./scripts/setup --test` once and then `./scripts/check`. This runs the deterministic TinyRig suite and Label Line baseline tests. On a host with distro `bwrap`, add `--native` to exercise the actual App Server and native shell boundaries with a local test provider.

For an authenticated smoke, add `--live-auth PATH/TO/auth.json --minimum-remaining 52` to the check command. It runs in a disposable repository and temporarily copies the native login into a private Codex home. Use the [Label Line objective](../examples/two-modules/README.md#compact-mode-exercise) for a longer native run. On embedded projects, record host test results and observations from real hardware.

[Historical release acceptance and trials](acceptance.md)
