# Label Line demo

Label Line is TinyRig's sample project. Two Python modules normalize and format one line under a shared [interface contract](interfaces/label.toml). The shipped command trims outer whitespace and displays the text in brackets. [Baseline usage](docs/usage.md)

Run the smoke check and baseline tests from this directory or the demo working copy.

```bash
python3 -B -m integration.label '  Hello World  ' # [Hello World]
python3 -B -m unittest discover -s tests
```

## Compact-mode exercise

If you’re in the shipped example, use the quick start in TinyRig’s main README to launch a writable demo copy. In the demo’s Inbox, send the following scope with **Authorize work described in this message** checked.

> Add `--compact` to `python3 -B -m integration.label`. Keep the existing default behaviour. Compact mode collapses runs of whitespace and casefolds the input in the normalizer, then formats it as `label: <text>` in the formatter, with `label: (empty)` for blank content. Coordinate the contract, both module changes, command assembly, independent tests, build verification, and usage notes. Record owners and evidence in task notes where useful. Report the verified result in Inbox.

Follow the Architect's contract through acceptance, the two independent module assignments, and integration. Then look for test evidence, a full build check, updated usage notes, and the Strategist's report in Inbox.

## Check the result

Run these checks in the demo working copy after the team implements and submits the change. The compact examples show the expected new behavior.

```bash
python3 -B -m integration.label '  Mixed   Case  '           # [Mixed   Case]
python3 -B -m integration.label --compact '  Mixed   Case  ' # label: mixed case
python3 -B -m integration.label --compact '   '              # label: (empty)
python3 -B -m unittest discover -s tests
```
