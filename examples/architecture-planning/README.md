# Architecture planning with three seats

The Architect handles the Inbox, coordinates tasks, and writes the design and
plan. The Reviewer owns independent findings. The Researcher uses hosted web
search and writes research notes. All three can read the team's documents.

| Seat | Writable directories |
| --- | --- |
| Architect | `design/`, `plans/` |
| Reviewer | `reviews/` |
| Researcher | `research/` |

From the TinyRig checkout, validate the example and inspect the combined prompt.

```bash
tinyrig validate --project examples/architecture-planning/project.toml
tinyrig prompt architect --project examples/architecture-planning/project.toml
```

In a running copy, you can ask the Architect what it would verify about offline
storage with the Inbox approval box clear. To approve a first slice, check the
box and ask for a design and a verification plan for saving and reopening a
short note offline. The Architect can write both documents, ask the Researcher
a focused question, or request an independent review when useful. A question can
stay in the conversation. The Architect can use a task note for its own work or
a delegated outcome.

Both assignments point to `architect` in `project.toml`. For a one-seat copy,
remove the Reviewer and Researcher entries from that file and keep both
assignments. The Architect keeps its own grants. The example grants document
tools and hosted search for the Researcher, with no build, bench, environment,
or Git-commit capabilities. For a larger team, see the
[two-module demo](../two-modules/README.md).
