# TinyRig: an operator's first run

For the **a36beff** baseline. Start with [your existing project](#bring-an-existing-project) or [a fresh working copy](#start-a-new-project). Then [steer the team](#ask-steer-and-authorize), [manage effort and usage](#manage-effort-and-usage), [review the result](#review-tests-and-docs), or [run a check only you can perform](#run-a-human-operated-check).

## Before you start

In the TinyRig checkout on Linux, run `./scripts/setup`. Use the printed executable path or add its directory to PATH. The release exercised Python 3.11+ and Codex CLI 0.174.0; see [host and sandbox prerequisites](../operations.md#install-and-try-the-example), including distro `bwrap` and working namespaces for native shell seats. If setup fails, fix the reported dependency before configuring a team.

For commands that talk to the service, set `TINYRIG_STATE_DIR` to **the private runtime state directory printed by your instance**, not the project directory. A missing control socket usually means the wrong state directory or a service that isn't running. Keep state, login material, and Inbox credentials out of the repo.

## Bring an existing project

1. Copy the [example project TOML](../../examples/two-modules/project.toml) and adapt it rather than pointing Label Line's grants at your code unchanged. Set `project.repository` to the intended repo (relative paths are resolved from the TOML location). Match the factory name/version, bind the actual directories, give writers disjoint ownership, and put required shared inputs in the appropriate read scopes. Replace the sample's project instructions and module seats with your own checks and responsibilities.
2. Run `tinyrig validate --factory "$FACTORY" --project "$PROJECT"`, with the two variables set to your TOML file paths. Expect JSON naming the intended repository, factory/version, and seats. Fix any reported binding/version error; if the JSON points at the wrong repo, stop before launch. Use `tinyrig inspect SEAT --factory "$FACTORY" --project "$PROJECT"` (replace `SEAT`) to verify resolved permissions and prompt layers.
3. For a persistent team, run `./scripts/service --factory "$FACTORY" --project "$PROJECT" --login --start` from the TinyRig checkout. Choose a nonempty Inbox password at first setup for browser use. Expect a user unit and private state directory; point your CLI at that directory and run `tinyrig status` to confirm the project and seat activity. For startup failures use `systemctl --user status NAME` and `journalctl --user -u NAME` with the printed unit name. For a second instance use a distinct name, loopback port and state directory. See [private hosting and restart](../operations.md#host-the-service-privately).

## Start a new project

For a working example, run `./scripts/demo "$NEW_DIR" --login --start` with `NEW_DIR` set to a fresh destination outside TinyRig. Expect a writable Label Line project and a printed state location. Enter a nonempty password at the prompt for browser use; only then (or with a password already configured in the environment) will the demo print an Inbox address. This is a foreground instance; keep the terminal running. If setup or login fails, address the script's reported error before opening Inbox. Don't reuse state from another project or stop a working instance merely to resolve a port conflict; pass `--inbox-port PORT` with an unused port. If the printed URL refuses connections, check foreground startup errors and `tinyrig status` against the printed state directory; the URL can print before the daemon starts.

For a **blank** project, create your own repository and initial directories, then use the [configuration steps above](#bring-an-existing-project) with only the seats and bindings you need. TinyRig's demo copies an example; it is not a blank-project generator. As a first objective, name one small deliverable, its owner scope and a check the team can run. For Label Line, the [ready-to-authorize compact-mode objective](../../examples/two-modules/README.md) gives you a known result to compare against.

## Ask, steer, and authorize

![Two routes: ask for a reply without approval, or authorize an objective whose tasks proceed through assignment, evidence and a manager decision.](assets/approval-flow.svg)

*Illustrative process diagram by the TinyRig documentation team, not an Inbox screenshot. The routes distinguish discussion from permission to change the project; approval is also distinct from accepting a tested result.*

1. Open the instance's private Inbox (by default on host loopback port 8765) and sign in as `operator` unless configured otherwise. Ask, “What would you verify before changing the command?” Leave **Authorize work described in this message** unchecked and click **Send**. Expect a Strategist reply, not a new approved objective. If there is no Inbox address, check for terminal-only startup. If there's an address but no reply, use **Refresh** and check `tinyrig status` and `tinyrig message list strategist` (substitute your configured Inbox seat).
2. Steer with a decision and its reason: “Keep existing output unchanged; add the new format only behind the flag. Show me the default and the new mode.” If you're still discussing, leave approval unchecked. When ready, send a self-contained scope and its success check with **Authorize work described in this message** checked. Use **Refresh**: history should show **You** / **Approved work O…**, not task acceptance. Inbox does not poll. If Send's outcome is unclear or Inbox says “Message sent. Refresh to see the latest messages,” refresh and check `tinyrig objective list` and `tinyrig message list strategist` on the same instance before resending. Use `tinyrig task list` to see planned work. If approval exists but tasks don't, ask where routing stopped rather than authorizing it again. In terminal-only mode, run `tinyrig objective authorize 'Approved scope and success check'`. Copy the returned ID, then run `tinyrig seat send strategist 'Approved objective O…'`, replacing `O…` and using your configured Inbox seat. Recording the ID does not route it.
3. To explore what happened beyond Inbox, run `tinyrig task show TASK_ID` and `tinyrig task log TASK_ID` using an actual task ID. Compare dependencies, owner, evidence and decision. Closing the browser does not cancel server work. If delivery is failed or uncertain, check prior effects and active work before considering `tinyrig message retry MESSAGE_ID`. Internal peer messages aren't the Inbox transcript. See [assignment and terminal-only approval](../operations.md#assign-and-verify-work).

## Manage effort and usage

| What you want to control | What to do and observe | If it doesn't match |
| --- | --- | --- |
| Reasoning effort for one seat | Set `effort` in that seat's project TOML table within the template's `max_effort`. Validate, restart the instance, and inspect the seat to confirm the effective value. | Fix a rejected value or check that the running service uses the edited files. Effort is not a token cap. |
| New work and account allowance | Run `tinyrig budget status`. With ChatGPT sign-in, read allowance, reset, pace and reserve. API-key sessions use concurrency limits instead of ChatGPT allowance pacing. Use `tinyrig budget pause` to hold discretionary work and `tinyrig budget resume` to release that pause; check status after each. | Pause is not cancellation. If new turns stay held, check reserve, missing allowance data and concurrency before intervening. Even a pacing override cannot bypass the minimum-remaining guard. |
| Context carried by a seat | Read `tinyrig context status`. If continuity would benefit from a fresh thread, request `tinyrig context rotate SEAT` and check `tinyrig context history SEAT` after the eligible boundary. | A request can wait for a safe boundary. Don't confuse context occupancy with spend or assume crossing a threshold automatically rotates the seat. |

For admission guards, stalled checkpoints and native compaction, see the [resource controls](../operations.md#recover-and-manage-resources).

## Review tests and docs

1. Read the actual task submission with `tinyrig task show TASK_ID`. Look for the candidate checked, commands or procedure, results, what was skipped, and the changed docs. Follow the docs from a user's starting point. A submitted result is evidence for review; a finished turn is not acceptance.
2. In your Label Line working copy, follow [the sample’s accepted-output commands](../../examples/two-modules/README.md#label-line-demo): compare default, compact and blank output and run `python3 -B -m unittest discover -s tests`. If an output differs or a command fails, record the command, working directory relative to the project, candidate and mismatch. Send that to the Strategist with the task ID; ask the team to resolve the gap before treating the behavior as verified.
3. To verify **TinyRig itself**, use `./scripts/setup --test` then `./scripts/check` in the TinyRig checkout. A passing deterministic suite is not a live-account or hardware check. See [native and authenticated options](../operations.md#verify) and [previous acceptance evidence](../acceptance.md) for what was actually exercised and which policies have changed.

## Run a human-operated check

**Illustrative hardware example only:** a team's candidate firmware should restore an indicator to its pre-test state after a temporary indicator test. No board, controls, or firmware behavior is verified here. Use the team's board-specific setup, procedures and safety instructions; do not infer a button, pin or command from this example.

1. Ask the Strategist for a task-linked check: exact candidate, supported device and setup, how to set and read the initial state, how to start and exit the test, and expected results. If any of these are missing or the board does not match, report **blocked** rather than guessing.
2. With the approved procedure, set and record a distinctive supported starting state different from the temporary test state (for example, **off** initially and **on** during the test). Observe it before the test, during it, and again after exit. The expected sequence in this example is **off → on → off**. If the device stops responding or can't be safely restored, stop and follow the team's recovery procedure. Record what you could actually see; don't report an unobserved step as a pass.
   ![Expected off, on, off versus observed off, on, on. The discrepancy is at exit.](assets/indicator-check.svg)

   *Illustrative observation diagram by the TinyRig documentation team. It compares readings at the same three points; it doesn't depict a device or specify any controls.*

3. Send a report through Inbox, leaving authorization unchecked for evidence on already authorized work. Include the real task ID, candidate, exact action (or the precise step in the procedure), and a safe artifact reference or a short observation excerpt. For example:

   > TASK_ID, candidate REV, board model/revision, setup and actions per the task's indicator procedure, steps 1–3. Expected off → on → off. Observed off before, on during, on after normal exit. **Fail: state was not restored.** Stopped; used the task procedure’s recovery step R1 and immediately confirmed the indicator was off again. One run; no other board tested.

4. Ask the Strategist to route the observation to the task owner and Project Manager. The owner should tie it to the candidate and check, submit evidence or report the blocker, and request a rerun on a changed candidate if needed. The Project Manager decides whether evidence meets the criterion or work must return for rework. Verify that decision in `tinyrig task show TASK_ID`; if the report is absent from the task evidence or decision, ask for it to be linked before relying on acceptance. A host test cannot stand in for the missing bench observation.
