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
| `scripts/service --login --start` | Configure a persistent user service for the project in your current folder. Run the script by its path from that folder |

Use `--venv PATH` or `TINYRIG_VENV` to select the same custom environment across scripts. The default executable directory is `~/.local/share/tinyrig/venv/bin` unless `XDG_DATA_HOME` is set. Add it to your terminal PATH or use the printed executable path.

The foreground demo prints its Inbox address and state directory. Use `operator` (or set `TINYRIG_INBOX_USERNAME` in the service environment) and the password supplied at startup. An empty password starts a terminal-only instance. The [Label Line walkthrough](../examples/two-modules/README.md) includes an objective to authorize and the outputs to verify. Inbox displays new messages automatically while the page is visible. Closing the page leaves the team running. Use the persistent user service for work that should continue after the terminal closes.

## Bring a project

1. Copy the [example project](../examples/two-modules/project.toml) into the project root and put the [factory](../factory.toml) beside it. You can also keep both files in `rig/` or `.tinyrig/`. Set `repository = ".."` in those subdirectories to point back to the project root.
2. Match the factory name and version in both files.
3. Create and bind the actual directories. Give each writing seat disjoint ownership. Put known shared inputs and their exact paths within the intended seats' read scopes.
4. From the project folder run `tinyrig validate`. Start through `scripts/service --login --start` for a persistent service, or use `tinyrig start` in the foreground once the instance has a native Codex login.
5. Check role prompts and permissions with `tinyrig inspect SEAT`. Configure models and narrower seat grants in TOML. Validate and restart after changes. Rotate a seat to update the native tool catalogue on an existing conversation.

TinyRig searches upward from your current directory and stops at the nearest Git root. At each level it checks for `project.toml` at that level, then in `rig/` and `.tinyrig/`. It reads `factory.toml` beside the project file. Use `--project PATH` and `--factory PATH` with validation, startup or inspection when you keep the files elsewhere.

| Configuration | Contents |
| --- | --- |
| Both `schema_version` | Set to `1` |
| Factory `[factory]`, `[common]`, `[fragments]` | Identity and version, shared culture and protocol, named instruction text |
| Factory `[skills.NAME]` | Description and on-demand instructions |
| Factory `[templates.NAME]` | Base prompt, parameters, fragments, skills, capabilities, read/write roots, model and allowed overrides, effort and maximum effort, hosted search |
| Project `[project]` | Name, pinned factory name/version, repository path, project instructions, Inbox seat, Project Manager seat |
| Project `[paths]`, `[seats.NAME]` | Named repository-relative directories. Each seat selects its template, supplies its required parameters, and may narrow grants and add its own instructions |
| Both `[watchdog]` | `interval_minutes`. The required watchdog defaults to 30 minutes |
| Both `[budget]` | `enabled`, `pacing`, `remaining_at_reset`, `max_concurrent`, `auto_redeem_reset` |

Use `${name}` in templates for a path binding or required seat parameter. Capabilities are `message`, `task_read`, `task_manage`, `task_report`, `file_read`, `file_write`, `build`, `web_search`, `git_commit`, `bench`, and `environment_setup`. Keep `require_acceptance = true` and `auto_redeem_reset = false`.

The stock Architect can browse and read project files wherever they are kept, including firmware and hardware docs. `read = ["."]` grants this coverage through the text tools on seats without a native shell. Protected paths, the active factory and project files, and symlinks are excluded. The Architect writes within the configured interface directory. Projects can narrow the read grant in the seat definition.

The stock factory provides Strategist, Project Manager, Architect, Researcher, Documentation, Implementer, Testing, Builder and Integrator. A project can also declare these optional seats.

| Template | Judgment | Project binding |
| --- | --- | --- |
| `ux` | Usability and recovery across software and physical controls | `ux_path` for UX work |
| `reviewer` | Independent judgment on a scoped claim or change | The standard interface, module, integration, documentation and test paths |
| `hardware_evidence` | What operator-run bench checks actually establish | `evidence_path` for bench records |
| `hardware_testing` | Run and verify tests on real devices | `bench_path` for procedures and test scripts, `evidence_path` for output, and `build` for candidate artifacts |
| `environment` | Prepare shared user-space tools and verify them for consumers | `documentation` for setup requirements and `network_domains` for download hosts |

Use separate writable directories for seats that own different work. Documentation can request a concept illustration from an operator with image tools and verify the returned asset before publishing it.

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

The bench seat discovers registered commands and invokes them by name. Review the registry when upgrading a command that used a legacy task restriction. The service uses the fixed argument list and its existing device permissions. Each run returns the exit status and up to 32 KiB of output, and adds a receipt to the task history. Add `task = "T004"` to bind a command to a particular task. For reset, programming and recovery, use trusted commands or scripts outside the project that check the fixture and target before acting. Choose a stable artifact path for a programming command and keep scripts and debugger configurations out of seat-writable directories. Keep the fixture's allowed operations and evidence in the bench instructions.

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

The Hardware Testing template's `bench_shell` capability lets the seat run local USB commands against the configured devices. The device shell sees the mapped container devices, scratch and shared files, and runs without network access. The service account needs read/write access to the selected device nodes.

For a device that changes USB mode, enable hotplug for the factory. On the host, run `sudo python3 scripts/tinyrig-usb-hotplug install NAME /path/to/container.toml ACCOUNT` using the unprivileged factory account as `ACCOUNT`. Add the printed `usb_hotplug` setting and restart the factory once. The root-owned udev rules keep that factory's selected USB and serial nodes current as devices reconnect. Standard USB tools use `/dev/bus/usb`, and the selected serial endpoints appear under `/dev/bench-serial`. Rerun setup after changing the selected ports or IDs.

Set `sound = true` on a hotplug USB port to expose its ALSA controls, RawMIDI, and PCM playback and capture under `/dev/snd`. Install `alsa-utils` through the factory package list to use `amidi -l`, `aplay -l`, and `arecord -l`. Select the test device explicitly for playback or capture. The `midi_sequencer` setting separately enables the host ALSA sequencer. An operator can use `ids = ["*"]` on a dedicated test port whose firmware changes its USB ID. Other ports keep their own rules.

Set `trace = true` on a hotplug USB port and add `tcpdump` to the factory packages for capture evidence. The setup script enables Linux usbmon. Hardware Testing can set `trace_port` to that port's configured name when invoking the device shell. TinyRig starts a capture before the bench command, filters by the current USB device address, saves the PCAP, and returns capture statistics with its path. If the device re-enumerates during capture, start a new capture on its new address.

Run `tinyrig container start --manage-packages` under a host user service to let Environment manage system packages. The Environment seat can replace the managed list of Debian package names. TinyRig builds from the prepared base using its existing package sources, holds new turns while active work finishes, and restarts the factory with the same project and state. Environment receives the result and can read installed Debian versions in its package status tool before verifying the tools. The operator's base packages stay in `container.toml`.

### Inspect every prompt layer

`tinyrig inspect SEAT` returns the assembled replacement base prompt and each ordered layer with its source. Add `--factory PATH --project PATH` to compile the same information offline. Role prompt, factory culture and protocol, selected fragments, project instructions, seat instructions, logical identity and file boundaries, and TinyRig's routing protocol are shown separately. Selected skills have their own instructions and load on demand. The native tool list, sandbox, model and effort are independent controls. Incoming messages, approved task details, and a structured handover, when applicable, are added at runtime.

`tinyrig prompt SEAT` shows the replacement instructions in reading order with each source labelled. Omit the seat to see all seats. Use `--format raw` with one seat for the exact text sent as Codex's base instructions, or `--format json` for the text and provenance together. In a configured folder, `prompt` and `inspect` can read the local files before the service starts. Pass `--factory PATH --project PATH` to explicitly inspect a saved configuration. Codex applies its own runtime context and platform instructions separately.

In `tinyrig inspect SEAT`, `tools` lists the TinyRig operations registered with Codex. The `permissions` section shows whether the seat also has native shell execution or hosted search. `prompt` displays TinyRig's instructions and their sources. Codex supplies the tool schemas and sandbox context at runtime.

Use the template's `base_prompt` to describe the judgment the profession owns. Keep project facts and local responsibilities in `project.toml`. Put the particular behavior, commands, and evidence needed for acceptance in the assignment or its check script. When a handoff crosses a seat boundary, put the result and the reason it matters in the message itself.

Every seat has a folder at `shared/SEAT` in the project state directory outside Git. Seats can read one another’s shared files and manage their own folders. Use `$TINYRIG_SHARED/SEAT` from the shell or the shared file tools from any seat. Put the file there, send its path with the handoff, and clean it up when the team no longer needs it. Keep unfinished work in private scratch. The team handles routine tool use and file transfers. The operator handles scope approvals, decisions, and actions that require their physical or administrative access.

The same factory can serve a different project by changing the bindings and specialization in its project TOML. Edited configurations apply on restart. The server checks current permissions for every operation, including calls from an older generation's tool catalogue.

### Seat priority and message queues

When a turn slot opens, eligible messages for the Strategist go first by default, then Architect and Project Manager. Other seats use arrival order. Override a seat’s default with `priority` in its `[seats.NAME]` table. The defaults are 30, 20, 10 and 0 respectively.

Enable `prefer_warm_seats = true` in the project’s `[budget]` to prefer ordinary work for seats that completed a turn in the past 45 minutes on their current conversation. Operator routes, force sends and PM promotions still go first. The same pacing and concurrency limits apply.

The Strategist and Project Manager can inspect any seat’s incoming queue and active delivery. The Project Manager and operator can promote or cancel waiting messages. When eligible, operator messages to the Strategist go first, followed by Strategist messages to the Project Manager. Force sends come next, then promoted messages and the default seat priorities. Force send can still deliver through a pacing hold. The Inbox queue and scheduler use the same order. Each sender-to-recipient sequence keeps its arrival order. The first Codex session check can briefly save a slot for a higher-priority message. Active turns continue and any spare slots can still take work. Cancelling leaves the original message and reason in history.

The PM can promote an urgent message and interrupt the recipient’s active turn. If that recipient is idle and the factory has filled its turn slots, the PM can name which active seat to interrupt. TinyRig keeps the interrupted delivery receipt for review. The queued work follows the normal priority order and pacing, and the seat stays available. A role’s existing Codex conversation receives new tools when the operator rotates it into a fresh session.

Open **Queued messages** in the Inbox activity menu to see the sender, recipient and preview of each waiting message. Expand a message to read it. **Force send** lets the operator request a single delivery through a TinyRig budget hold. Messages from the same sender to the same seat keep their order, and a busy seat can take the message after its current turn. Codex still enforces its account limits. The queue page shows the force-send receipt after the request.

| Action | Command |
| --- | --- |
| Inspect an incoming queue | `tinyrig queue list SEAT` |
| Move messages forward | `tinyrig queue reorder 42 17` |
| Force a waiting delivery | `tinyrig queue force 42` |
| Cancel a waiting message | `tinyrig queue cancel 42 --reason "Superseded by message 43"` |
| Promote a message and interrupt a turn | `tinyrig queue interrupt 42` or `tinyrig queue interrupt 42 --seat BUILDER` |

When a seat gets a turn, TinyRig delivers the waiting messages for that seat together in priority order, with each sender and message ID intact. Messages that arrive during the turn wait for its next turn. Operator force-sends and session handovers each use their own turn. Queue inspection shows each active message and its delivery receipt.

### Local inference seats

Use a loopback Responses API server for local seats. Set its endpoint, slot count and context per slot in the project configuration.

```toml
[local_inference]
url = "http://127.0.0.1:39188/v1"
max_concurrent = 4
context_tokens = 32768

[seats.log_triage]
template = "local_evidence"
local = true
```

Set the model ID on the template to match the server alias. The endpoint must be visible from the factory process. Run llama.cpp with at least as many slots as TinyRig can admit. Extra slots can hold idle KV caches. For six 131,072-token slots and four active TinyRig turns, use `--parallel 6 --ctx-size 786432 --cont-batching --cache-prompt` on the server and set `max_concurrent = 4` and `context_tokens = 131072` in TinyRig. For Qwen4, start llama.cpp with `--reasoning on` so the model can honor the seat’s configured reasoning effort. Keep evidence seats' file grants narrow. Local seats have their own turn slots and keep running with the cloud allowance paused. To pause a local seat, use its seat controls. In Inbox, open **Models and reasoning** to choose a cloud or configured local model for any seat. An existing seat switches providers after its current turn through a handoff to a fresh native session. Both parts of the handoff use their respective provider’s turn limits. Saved conversations stay in history. To offer an alias and its supported reasoning levels, add `models = { qwen4-local = ["low", "high", "xhigh"] }` to `[local_inference]`.

For a containerized factory, set `unix_socket = true` in `[local_inference]` and have the host model server listen on `local-inference.sock` in the project state directory. TinyRig forwards its loopback endpoint to the socket through the existing state mount. Use a private socket owned by the factory user. Start the model server before sending local work.

### Standing authorizations and harness updates

Open **Standing authorizations** in the Inbox activity menu to view or edit decisions that apply across tasks. The file is capped at 2 KiB and lives in project state outside Git. Use `tinyrig standing show` or `tinyrig standing set "…"` from the host. The Strategist maintains the list in its own words and sends an Inbox note after each update. It checks the current file before bringing you a decision. A standing authorization applies within approved objectives.

The team handles harness limitations through its own coordination. The Strategist brings operator decisions to Inbox. From the host, use `tinyrig maintenance send "…"` to send a harness update labelled **Maintenance**. The operator’s messages appear as **You**. Older reports are available with `tinyrig maintenance list`.

## Coordinate and verify work

Send a question through Inbox for discussion. Check **Authorize work described in this message** when the wording is ready to turn into a project objective. The service records the approval, and the Strategist routes the objective to the Project Manager. The PM and seats decide who owns each outcome and what evidence settles it. They coordinate through messages.

Task notes store a title, optional objective, owner, status, next step and evidence. The PM can create and edit notes and move ownership. Seats can edit the notes they own. Record review outcomes and use `failed` or `obsolete` to take an old note out of the active view while keeping its evidence. For an agreed pause, record it in the note and message the owner so they can stop at an appropriate point. To stop all delivery to a seat, use the seat control. Task notes leave the queue, file access and service operations independent.

The dots across the Inbox header show active seats. Click the dots or the line to see names, linked tasks, queued work, budget waits, and stalled tasks. Click the allowance ring to open both dials. The outer dial adjusts pacing. Select the top dot to return pacing to linear. **Stop** holds new cloud turns while active turns finish. **Use now** opens the available headroom above the reset target as soon as the scheduler has a free slot. The inner dial sets the percentage to keep at reset, measured backward from the end of the range. Account limits apply in every position. The history chart previews the dial plan as you adjust it. Both dials save together after 10 seconds without changes. Keep the Inbox page open until they save.

Below the dials, the next allowance reset is shown in your browser’s local time. The chart shows the last 24 hours in 15-minute buckets, with turns started per minute and the percentage left in the same allowance window as the dial. Resets and missing allowance samples break the allowance line. History begins when the updated service starts collecting it.

Inbox follows your device’s light or dark appearance. Use the moon or sun in the header to change it. Your browser remembers the choice.

Open the activity details and select **Tell me more** to see which tasks have a running turn, task holds, and why messages are waiting. Select **Objectives** for the approved scope and task counts. **Deliveries needing attention** links uncertain and blocked messages to the relevant conversation generation. Open **Codex sessions** or click a seat name to read its current or archived session. The session view shows conversation messages and tool status and leaves the seat running through TinyRig.

You can ask the Strategist how to use Inbox or the CLI. Its [built-in quick reference](../tinyrig/operator-guide.md) is available even when the project repository contains only project-specific documentation.

| Action | Command |
| --- | --- |
| Show seats and current activity | `tinyrig status` |
| Record a CLI approval | `tinyrig objective authorize "Approved scope"`, then send its ID with `tinyrig seat send strategist "Approved objective O001"` |
| Inspect note, owner and evidence | `tinyrig task list` and `tinyrig task show T001` |
| Update a note | `tinyrig task update T001 --status failed --reason "Fixture returned a negative result"` |
| Export recorded task events | `tinyrig task log` or `tinyrig task log T001 --format csv` |
| Grant a local integration commit | `tinyrig git authorize integrator integration/` |
| Read a seat’s Codex session | `tinyrig context session SEAT` or `tinyrig context session SEAT --generation NUMBER` |
| Check delivery and retry | `tinyrig message list SEAT` and `tinyrig message retry ID` after reviewing the prior attempt |
| Pause or resume delivery to a seat | `tinyrig seat stop SEAT` or `tinyrig seat resume SEAT` |

Run live commands from the project folder or any of its subdirectories. TinyRig keeps one default private state directory per project configuration path under `$XDG_STATE_HOME/tinyrig`, or `~/.local/state/tinyrig` when unset. `tinyrig validate` prints the selected configuration and state paths. To talk to a service from elsewhere, or to use an existing service started with a custom or older state path, pass `tinyrig --state-dir PATH` or set `TINYRIG_STATE_DIR`. The command-line flag takes precedence. Commands emit JSON. Use `tinyrig COMMAND --help` for inputs.

The deployment layer owns Git, bench and container operations. A Git grant binds tracked paths within one seat’s writable scope to the current branch and HEAD. It can be used once. The operator adds new files and pushes accepted changes. Bench access follows the host’s configuration and the seat’s capability. The launcher owns image builds and restarts after active work finishes.

Repository writes follow the seat’s configured writable paths. Native shell access uses Codex sandbox profiles. Configure network domains for Environment when package downloads need them. A separate hosted search grant can apply to the Researcher.

## Host the service privately

`scripts/service` prepares a per-project user unit and retains existing operator settings. It prints the state directory and unit name. Give each browser Inbox its own port with `--inbox-port PORT`. Use `--name NAME` for a custom unit name and `--login` for first-time native login. `--start` enables and starts the named unit. Use `systemctl --user status NAME` or `journalctl --user -u NAME` to diagnose startup. Enable systemd user lingering on the development host if the service should stay up after logout. A [plain unit example](../packaging/tinyrig.service) is also available.

Keep the Inbox on loopback. For access from a phone or another computer on your private network, forward the port through SSH or run `tailscale serve --bg http://127.0.0.1:8765` on the host. Open its private HTTPS URL and sign in as `operator`. [Tailscale Serve documentation](https://tailscale.com/kb/1312/serve)

Use a private state directory outside the project repository. Back up the project database and native Codex home together. The database holds seats, tasks, messages, handovers, and settings. The native home holds login and conversation history. The TOML files remain authoritative for definitions.

For API-key mode, use Codex's `login --with-api-key` with `CODEX_HOME` pointing to the instance's `STATE_DIR/codex`. Prepare the instance with the service script first. Supply the key through standard input and start or restart the service after login. TinyRig reads the authentication mode from Codex at startup. [Codex authentication](https://learn.chatgpt.com/docs/app-server#authentication-modes)

## Recover and manage resources

- **Watchdog.** `tinyrig watchdog status` shows the interval and last reminder. Every interval, TinyRig queues at most one simple reminder for the Project Manager. It includes the current standing authorizations on delivery. The PM decides whether any work needs attention.
- **Budget.** `tinyrig budget status` reports allowance, window reset, pace, and the target set in Inbox or with `tinyrig budget target PERCENT`. For ChatGPT sign-in, that target holds new turns at the reserve in the longest allowance window. The optional `remaining_at_reset` setting supplies the initial target before the operator sets one. Older `minimum_remaining` and `tolerance` settings are ignored. `budget resume --override` bypasses pacing while preserving the operator's target and provider account limits. Every queued message and explicit handoff uses the same pacing decision. Queues resume as soon as the curve allows another turn. `ready_at` is an estimate based on available telemetry. API-key sessions use the configured concurrency cap. `budget pause` holds new turns in either mode.
  When the dial’s Plan is at or below Used, no new turns start. When admission is open, TinyRig allows one turn plus another for each two percentage points available under the pacing curve, reset reserve, and provider windows, up to the configured cap. Running turns finish if the cap falls. Budget status shows the current cap as `max_concurrent` and the ceiling as `configured_max_concurrent`.
- **Context.** Seats keep the same native thread through assignments and compaction. With ChatGPT sign-in, Codex chooses when to compact. With API-key login, TinyRig sets Codex's native auto-compaction trigger to 180,000 tokens on start and resume. This is a compaction trigger. An individual request can exceed it. `tinyrig context status` shows occupancy for visibility. Legacy `[context]` thresholds are accepted and ignored. [Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference#model_auto_compact_token_limit)
- **Refresh seat instructions.** After changing the base prompt layers, restart TinyRig at a quiet boundary. TinyRig passes the current prompt to Codex when it resumes each saved thread. Use `tinyrig prompt SEAT` to see the running service’s resolved layers. Use `tinyrig seat resume SEAT` to load a saved conversation immediately, and check that `thread_binding` says `bound`. Resume activates the seat. The existing thread and generation stay in place.
- **Fresh thread.** Use `tinyrig context rotate SEAT` for a deliberate reset at the next turn boundary. The outgoing seat writes a short handover for the successor. Queued messages stay with the seat. A one-time project handoff note is separate from this session action. `context history SEAT` shows generations and the handover. On upgrade, pending rotations from the old policy that could have been automatic are marked failed. Reissue a request you still want.
- **Recovery.** TinyRig owns the App Server connection and each seat's thread binding. When an eligible message needs a session, TinyRig checks the existing thread and reloads it if needed. A confirmed missing thread gets a new generation. A thread still running a turn holds delivery to that seat. Checks are paced and run separately so other seats can keep working. If App Server itself stops answering, TinyRig reconnects to a new process and uses the same saved threads.
  If Codex reports that a model is at capacity, TinyRig waits 30 seconds before checking that seat again. Other seats can keep working. TinyRig keeps the failed delivery and continues its queue in the original conversation after Codex confirms the previous turn has ended.
- **Turn outcomes.** A completed, failed, or interrupted turn updates the delivery receipt. When the completion notification is missing, TinyRig checks the saved native turn for a terminal receipt. A delivery whose outcome remains unknown stays uncertain. The seat can take other work once Codex reports it is ready. A provider block applies to the original delivery and may require a fresh Codex session. TinyRig keeps the failed receipt and tells its sending seat. Peer questions, notes, and new submissions use normal delivery. The operator and Project Manager coordinate work through messages and notes. Delivery follows seat availability and account pacing.
- **Native history.** Stop the service. In an empty directory outside your checkouts, run `CODEX_HOME=STATE_DIR/codex codex resume THREAD_ID --cd "$PWD" -a never` over SSH under the service account. Inspect the history without submitting a turn, close the client, then restart TinyRig. This workflow was verified with the native terminal client. Direct desktop attachment to the private managed App Server remains unverified. [Codex remote connections](https://learn.chatgpt.com/docs/remote-connections)

## Verify

Use `./scripts/setup --test` once. `./scripts/check` runs the deterministic suite and example tests. From a host with distro `bwrap`, `./scripts/check --native` also drives the actual App Server, checks the model request and named profiles, and tests native shell file and network boundaries with a local test provider.

For an authenticated smoke, add `--live-auth PATH/TO/auth.json --minimum-remaining 52` to the check command. It uses a disposable repo and copies the native login temporarily into a private Codex home. Use the Label Line objective for a longer native acceptance run. Check host and bench firmware results separately on embedded projects.

[Acceptance evidence](acceptance.md)
