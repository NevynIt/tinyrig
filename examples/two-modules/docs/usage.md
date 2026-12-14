# Label Line

From the Label Line directory, pass the text as one quoted argument. The command trims leading and trailing whitespace, preserves whitespace inside the text, and displays the result in brackets.

```bash
python3 -B -m integration.label '  Hello   World  '
# [Hello   World]
```
