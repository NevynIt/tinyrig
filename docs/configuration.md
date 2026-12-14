# Configure a TinyRig project

The [shipped factory](../factory.toml) defines professions, prompts, skills, and the maximum permissions each role can receive. The [Label Line project](../examples/two-modules/project.toml) shows how a project chooses its seats, binds them to real directories, and adds local instructions. For instance, `formatter` and `normalizer` both use the `implementer` template, with a different `module_path` for each one.

## Bring a project

1. Copy the factory and example project TOML into your repository. Keep them together at the root, in `rig/`, or in `.tinyrig/`. `project.repository` is relative to `project.toml` unless you give an absolute path. Use `repository = ".."` when the TOML files are one directory below the repository root.
2. Keep the project's `factory` and `factory_version` aligned with `[factory].name` and `[factory].version`. Set the project name and instructions, declare a distinct Inbox seat and Project Manager, and choose the other seats you need. The Inbox seat needs `message`. The Project Manager is the only seat that can hold `task_manage`.
3. Create and bind the actual directories. Give each writing seat its own directory tree, and include shared inputs in its read grants. Replace the example's module assignments and verification commands with your own.
4. From the project directory, run `tinyrig validate`. Check the reported repository, factory version, seats, and private state path. Use `tinyrig inspect SEAT` on the seats that will write files or run commands. Then [start a persistent service](operations.md#host-the-service-privately).

TinyRig searches upward from the current directory and stops at the nearest Git root. At each level it tries `project.toml`, `rig/project.toml`, and `.tinyrig/project.toml` in that order. The default factory is next to the project file. For files elsewhere, use `--project PATH` and `--factory PATH` with `validate`, `inspect`, `prompt`, or `start`. See [how live commands select a service](operations.md#select-an-instance).

## Configuration fields

| File and table | What it controls |
| --- | --- |
| Both files, top level | `schema_version = 1` |
| Factory `[factory]`, `[common]`, `[fragments]` | Factory identity and version, shared culture and protocol, reusable instruction text |
| Factory `[skills.NAME]` | A `description` and `instructions` that a seat can load on demand |
| Factory `[templates.NAME]` | `base_prompt`, `parameters`, `fragments`, `skills`, `capabilities`, `read`, `write`, `web_search`, `model`, `models`, `effort`, `max_effort` |
| Project `[project]` | `name`, `factory`, `factory_version`, `repository`, `instructions`, `inbox_seat`, `manager_seat` |
| Project `[paths]` | Named repository-relative directories |
| Project `[seats.NAME]` | `template`, required template parameters, `instructions`, `skills`, `capabilities`, `read`, `write`, `web_search`, `model`, `effort`, `network_domains`, `priority` (−100 to 100), `local` |
| Project `[local_inference]` | Loopback `url`, `max_concurrent`, `context_tokens`, optional `models` and `unix_socket`. See [local inference setup](operations.md#local-inference-seats) |
| Both `[watchdog]` | `interval_minutes` (defaults to 30) |
| Both `[budget]` | `enabled`, `pacing` (`"linear"`), `remaining_at_reset`, `max_concurrent`, `prefer_warm_seats`, `auto_redeem_reset` (`false`) |

Project policy values take precedence over factory values. Use `${name}` in templates for a `[paths]` binding or a required seat parameter. Seat grants for skills, capabilities, paths, and hosted search can narrow the template. TOML model overrides follow the template's `models` allowlist or configured `model`, and `effort` is limited by `max_effort`. Use Inbox to view or change a seat's effective model, provider, and effort. Older `[tasks]` settings and `[watchdog].enabled` are accepted for compatibility and ignored. [Inbox model settings](operations.md#inbox-controls)

The capabilities are `message`, `task_read`, `task_manage`, `task_report`, `file_read`, `file_write`, `build`, `web_search`, `git_commit`, `bench`, `bench_shell`, and `environment_setup`. `build` enables the native shell. Repository-wide `read = ["."]` is available through the text tools on seats without a native shell, as in the stock Architect template. Text tools exclude protected paths, the active configuration files, and symlinks.

### Optional seats

The stock factory covers planning and coordination through Strategist and Project Manager, contracts through Architect, research and documentation, and implementation, integration, testing, and builds. Add specialized seats as your project needs them.

| Template | Add it when you need | Bindings |
| --- | --- | --- |
| `ux` | Usability review across software and physical controls | `ux_path` |
| `reviewer` | An independent review of a scoped claim or change | Standard interface, module, integration, documentation, and test paths |
| `hardware_evidence` | Review of operator-run bench checks | `evidence_path` |
| `hardware_testing` | Tests on real devices | `bench_path`, `evidence_path`, and `build` |
| `environment` | Shared development tools | `documentation` and exact download hosts in `network_domains` |

The [host setup reference](operations.md#optional-host-setups) covers toolchains, bench access, and containers.

## Inspect seat instructions and access

`tinyrig inspect SEAT` shows the resolved prompt, the tools the current configuration grants, and permissions such as native shell execution and hosted search. Its model and effort fields come from TOML. `tinyrig prompt SEAT` prints the instruction layers and their sources. Omit the seat to see every seat, use `--format raw` with one seat for the exact base instructions, or use `--format json` for text and provenance. Before startup, these commands read the discovered files. Pass file arguments to inspect a particular saved configuration even when the service is running.

TinyRig assembles the role's base prompt, factory culture and protocol, selected fragments, project and seat instructions, then its own identity, permissions, working style, and routing instructions. The built-in instructions ask seats to research unfamiliar work through their available tools or a teammate and use the findings to choose a small test. Skills load on demand. Messages, task details, and handovers arrive at runtime. Keep role judgment in the template, repository facts in the project, and the behavior and evidence for a particular change in its task.

TinyRig enforces the seat's file grants through its text tools and Codex sandbox profiles. Ordinary turns can use the seat's configured writable roots. Session handovers use a read-only profile. Task notes record operational decisions and leave the underlying access grants in place. Shell network access is off by default. An Environment seat can use configured download hosts, and a Researcher can have a separate hosted search grant.

Use the state directory's `shared/SEAT` folders to hand off artifacts. Each seat manages its own folder and can read the others' files. Shell seats see these at `$TINYRIG_SHARED/SEAT` and have a private `$TMPDIR` for scratch work. Send the artifact path and the result it supports in the handoff.

Validate edited TOML and restart the service. Saved conversations load updated instructions when resumed. Rotate a seat if it needs a new native tool catalogue. TinyRig enforces current permissions on calls from older conversations, too. [Refresh and rotate Codex sessions](operations.md#recover-and-manage-resources)
