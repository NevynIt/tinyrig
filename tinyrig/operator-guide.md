# TinyRig quick reference

## Inbox

Send questions and feedback with the approval checkbox clear. To approve a defined piece of work, write or confirm its scope, check **Authorize work described in this message**, and send. TinyRig records the objective and handles the ID. The Strategist routes the scope to the Project Manager, who assigns it and accepts results against the task criteria.

The dots across the header show active seats. Click the dots or the line for seat names, linked tasks, queued work, budget waits, and stalled tasks. The allowance ring opens two dials. **Stop** on the outer dial holds new cloud turns. Local seats use separate slots. **Use now** uses headroom above the reset target and remains subject to account limits and the configured floor. The inner dial sets how much to keep at reset. Messages and activity update while Inbox is visible. **Refresh** checks immediately. If it is unclear whether an approval went through, check the history for the same scope before resending. Closing Inbox leaves the service running.

Open **Queued messages** in the activity menu to see who sent what. Expand a message to read it. When a turn slot opens, your messages to the Strategist go first, followed by the Strategist’s messages to the Project Manager. **Force send** gets one message past the pacing hold, in the sender’s normal delivery order. The page shows the result, including a provider rejection if the account is at its limit.

Open **Standing authorizations** in the activity menu to view or edit the short list of decisions that apply within approved objectives. The Strategist summarizes your standing decisions there, tells you what changed, and checks the file before asking you to decide.

For a human-operated check, get the exact candidate, procedure and pass condition. Report what actually happened and give the task ID if you have it. Leave approval unchecked when supplying evidence for existing work.

## Command line

Run commands in a project directory or a subdirectory. TinyRig finds the nearest project configuration and uses its private state. `tinyrig validate` shows the config, repository and state it selected. Use `tinyrig --state-dir PATH COMMAND` for a service started with a custom state path. An exported `TINYRIG_STATE_DIR` also overrides folder selection.

- `tinyrig status` shows the running team. `tinyrig seat list` shows seat states and any known task linked to each running turn.
- `tinyrig task list`, `tinyrig task show T001`, and `tinyrig task log T001` show advisory task notes, evidence and decisions. Use the actual task ID. A note records the team’s decisions. Messages are how they coordinate them.
- `tinyrig prompt strategist` and `tinyrig inspect strategist` show the prompt layers and grants. Substitute the configured seat name.
- In Inbox, open **Models and reasoning** from the activity menu. See all seats and their current settings together. Use **Edit** beside a seat to choose a model and reasoning level offered by Codex. Saving affects the next turn and keeps the conversation. **Use factory settings** restores the configured defaults.
- In terminal-only use, `tinyrig seat send strategist "QUESTION"` sends a message and `tinyrig message list strategist` shows replies. To authorize work there, use `tinyrig objective authorize "SCOPE"` and send the returned objective ID to the Strategist. The Inbox checkbox performs both steps when using the browser.
- `tinyrig queue list SEAT` shows the active delivery and incoming queue. The Strategist and Project Manager can also inspect queues from their seats. The PM can promote or cancel waiting messages and interrupt an active turn for an urgent delivery. Messages keep their order from each sender to each recipient.
- `tinyrig budget status` shows the current allowance, reset and pacing decision. The operator can use `tinyrig budget pause` or `tinyrig budget resume` to hold or resume discretionary cloud work. `tinyrig budget target PERCENT` sets the desired percentage left at reset. `tinyrig budget resume --override` bypasses pacing for the cloud queue until normal pacing is restored with `tinyrig budget resume`. The provider limit and your current reset target still apply with ChatGPT sign-in.
- Use `tinyrig COMMAND --help` for command options.
