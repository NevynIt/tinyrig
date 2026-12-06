# Label Line demo

Two Python modules normalize and format one line. The contract lives in `interfaces/label.toml` and the command in `integration/label.py`.

Run the baseline in this directory.

```bash
python3 -B -m integration.label '  Hello World  '
python3 -B -m unittest discover -s tests
```

From the TinyRig checkout, make a disposable copy for a real factory run and validate it with the shipped factory.

```bash
demo=$(mktemp -d)
cp -R examples/two-modules/. "$demo/"
tinyrig validate --factory factory.toml --project "$demo/project.toml"
```

Start TinyRig with those two configuration files. Open Inbox, send an ordinary question if you want to check the connection, then explicitly authorize this objective. [TinyRig quick start](../../README.md)

> Add `--compact` to `python3 -B -m integration.label`. Keep the existing default behaviour. Compact mode collapses runs of whitespace and casefolds the input in the normalizer, then formats it as `label: <text>` in the formatter, with `label: (empty)` for blank content. Coordinate the contract, both module changes, command assembly, independent tests, build verification, and usage notes through the backlog. Report the verified result in Inbox.

The Project Manager should accept the Architect’s contract before assigning the two independent module tasks. Once the modules are accepted, the Integrator can assemble the command. Testing can then exercise the assembled result, Builder verifies the full suite, and Documentation updates the usage notes. The Strategist reports the result.

Verify the accepted outputs in the disposable copy.

```bash
cd "$demo"
python3 -B -m integration.label '  Mixed   Case  '           # [Mixed   Case]
python3 -B -m integration.label --compact '  Mixed   Case  ' # label: mixed case
python3 -B -m integration.label --compact '   '              # label: (empty)
python3 -B -m unittest discover -s tests
```
