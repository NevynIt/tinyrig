# TinyRig

TinyRig runs a small software development team on Codex. Define professions and permissions in a factory, bind them to named seats in a project, and work with the team through an authenticated Inbox or the terminal. The service keeps tasks and messages in SQLite and resumes the native Codex conversations across restarts.

## Try it

On Linux with Python 3.11+, Codex CLI 0.174.0, and a working [Codex sandbox](https://learn.chatgpt.com/docs/sandboxing), run from this checkout.

```bash
./scripts/setup
./scripts/demo --login --start
```

Open the loopback Inbox address printed by the script. Sign in as `operator` with the Inbox password you chose. Send a question to the Strategist or explicitly authorize an objective from the [Label Line walkthrough](examples/two-modules/README.md).

Once `tinyrig` is on your PATH, run `tinyrig status` from the demo directory or any of its subdirectories. Switch to another configured project and the same command opens that project's instance.

The [operator manual](docs/operations.md) covers your own project, script options, seat prompts, approvals, persistent hosting, recovery, and verification.

The [visual guide](docs/guide/README.md) walks through setup, steering the team, reviewing evidence, and running a check that needs a person.
