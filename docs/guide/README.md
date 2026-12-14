# Your first TinyRig objective

Start the demo from the [TinyRig quick start](../../README.md#try-it). This guide follows a change to Label Line, the demo project, from the first Inbox question to accepted work. If you already have a repository in mind, [configure it with the shipped factory](../configuration.md#bring-a-project).

## Ask the Strategist

Open the printed Inbox address. Leave **Authorize work described in this message** clear and ask, “What would you verify before changing the Label Line command?” Use the reply to clarify what should change, which behavior to preserve, and how you’ll check the result.

Inbox updates while it’s visible. Use **Refresh** to check immediately. If you’re still waiting, open **Seat activity** using the dots in the header to see active seats and wait counts. From the working copy printed by the demo, `tinyrig status` shows the running team and `tinyrig message list strategist` shows recent messages for that seat.

## Authorize the change

![Discussion goes to the Strategist for a reply. Explicit approval creates an objective that proceeds through assignment, submitted evidence, and a manager decision.](assets/approval-flow.svg)

Send the [compact-mode objective](../../examples/two-modules/README.md#compact-mode-exercise) with **Authorize work described in this message** checked. Look for **You** and **Approved work O…** in the history. The `O…` ID identifies the recorded scope. The Strategist carries that ID to the Project Manager, who creates and assigns the tasks.

If the send outcome is unclear, refresh and check the same scope in Inbox history or `tinyrig objective list` before sending it again. If the approval is present, follow it under **Seat activity → Objectives** or ask the Strategist where it’s waiting. Closing Inbox leaves the service running. [Terminal-only approval and task commands](../operations.md#assign-and-verify-work)

## Review the result

1. Open **Seat activity → Tell me more** or run `tinyrig task list` to follow the work. Once a seat submits evidence, use `tinyrig task show TASK_ID` with the actual ID to see the owner, dependencies, submission, and any Project Manager decision.
2. Read the evidence for the candidate, commands, results, and any checks still pending. In the demo directory, run the [compact-mode checks](../../examples/two-modules/README.md#check-the-result) and look at the updated usage notes. The Project Manager records acceptance or sends the task back for rework.
3. If a check differs from the submission, send the Strategist the task ID, candidate, command or procedure, expected result, and what you observed. Leave the approval box clear when reporting evidence. Use `tinyrig task log TASK_ID` to trace the resulting decision.

## When a check needs you

Ask for the task ID, exact candidate, setup, procedure, and pass condition. For example, a device test might require an indicator to return to its starting state when exiting a test mode. With the team’s device-specific procedure, record the indicator before, during, and after the test. A supported starting state that differs from the temporary state makes a failed restore visible.

![Example indicator check. Expected off, on, off. Observed off, on, on.](assets/indicator-check.svg)

Report which steps you could perform, what you observed, and any recovery you performed. Mark the check blocked if the candidate, device, or procedure is missing. Ask the Strategist to link the report to the task, then check the submission and decision with `tinyrig task show TASK_ID`.

For your next project, [configure a team for your repository](../configuration.md). With a team already running, use the [operator manual](../operations.md) for Inbox controls, persistent hosting, and recovery.
