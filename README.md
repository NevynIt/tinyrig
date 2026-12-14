# TinyRig

TinyRig runs a persistent software development team on Codex. A **factory** defines reusable roles and permissions. A **project** binds those roles to named **seats** with responsibilities in one repository. Two seats using the same role can own different directories and keep their own Codex conversations.

Talk to your project's Inbox contact through the private browser Inbox or the terminal. After you authorize an objective, that seat can coordinate the work directly or hand it to a separate task coordinator. Task notes record ownership, decisions, and progress. TinyRig keeps objectives, notes, and messages in SQLite and can resume the seats’ Codex conversations after a restart.

## Try it

Use Linux, Python 3.11 or later, and a working Codex CLI and sandbox. The release checks exercised Codex CLI 0.174.0. See the [host and sandbox prerequisites](docs/operations.md#host-prerequisites).

From the TinyRig checkout, install the CLI and start the Label Line demo.

```bash
./scripts/setup
./scripts/demo --login --start
```

Use the executable path printed by setup or add its directory to `PATH`. During demo startup, complete Codex sign-in and choose a nonempty Inbox password. Keep the terminal open, then sign in at the printed loopback address as `operator` using that password.

For a smaller team, the [architecture-planning example](examples/architecture-planning/README.md) shows an Architect who handles the Inbox, coordinates work, and writes the design.

## Guides and reference

1. [Your first TinyRig objective](docs/guide/README.md) walks through asking a question, authorizing a sample change, and checking the result.
2. [Configure your own project](docs/configuration.md) explains how to reuse the factory, bind seats to your repository, and inspect their permissions.
3. [Operate a TinyRig service](docs/operations.md) covers private hosting, queue and usage controls, recovery, and optional container and hardware setups.
