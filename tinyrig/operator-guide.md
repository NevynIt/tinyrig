# TinyRig operator quick reference

## Ask, approve, and follow work

Leave the approval checkbox (**Authorize work described in this message**) clear for questions, feedback, and evidence on existing work. To approve a defined scope, check the box and send. Look for **You** and **Approved work O…** in history. If the send outcome is unclear, use **Refresh** and check for the same scope before resending. Your Inbox contact handles the objective directly if it also coordinates tasks, or passes it to the separate coordinator. The team can keep advisory task notes.

For a human-operated check, get the task ID, exact candidate, procedure, and pass condition. Report what you observed and which steps you could perform. Closing Inbox leaves the service running.

## Inbox controls

- **Seat activity** shows running seats and waits. Choose **Tell me more** for task and delivery details, **Objectives** for scope and progress, or **Codex sessions** to read current and archived conversations.
- **Queued messages** shows waiting deliveries. Expand one to read it. A seat can receive several messages in one turn. **Force send** can bypass TinyRig's budget hold for one message once its recipient has a slot and any earlier messages from the same sender have gone first. Read the receipt on the queue page.
- **Standing authorizations** holds decisions that apply within approved objectives. The Inbox contact checks it before asking for decisions and sends a note after updating it.
- **Models and reasoning → Edit** applies changes within one provider on the next turn. Switching between cloud and local inference hands the seat over to a fresh session. **Use factory settings** restores the configured defaults.
- **Allowance** opens the pacing and reset-target dials. Changes preview first and save after 10 seconds without another adjustment. **Stop** holds new cloud turns while active turns finish. Local seats have their own slots. **Use now** opens available headroom above the target. **Set linear pacing** returns the outer dial to its midpoint.

## Command line

Run commands in the project directory or a subdirectory. `tinyrig validate` shows the selected configuration and state. For a service with a custom state directory, pass `tinyrig --state-dir PATH COMMAND` or set `TINYRIG_STATE_DIR`.

- `tinyrig status` and `tinyrig seat list` show the running team. `tinyrig inspect SEAT` and `tinyrig prompt SEAT` show resolved grants and instructions.
- `tinyrig seat send SEAT "QUESTION"` sends a message. `tinyrig message list SEAT` shows recent messages for the seat. To approve work in the terminal, run `tinyrig objective authorize "SCOPE AND SUCCESS CHECK"`, then send the returned ID to the configured Inbox seat.
- `tinyrig objective list`, `tinyrig task list`, `tinyrig task show TASK`, and `tinyrig task log TASK` show approved scope and advisory task notes. Send changes in ownership or next steps to the relevant seat by message.
- `tinyrig queue list SEAT` shows the active delivery and queue. The Inbox contact and task coordinator can read seat queues. The coordinator and operator can promote or cancel waiting messages and interrupt a turn.
- `tinyrig budget status` explains cloud admission. `tinyrig budget pause` holds new cloud turns and `tinyrig budget resume` restores normal pacing. `tinyrig budget target PERCENT` sets the reset reserve. `tinyrig budget resume --override` bypasses the pacing curve while the reset target and provider account limits still apply with ChatGPT sign-in. Use `tinyrig seat stop SEAT` to stop an individual local or cloud seat.
- `tinyrig COMMAND --help` shows options for a command.
