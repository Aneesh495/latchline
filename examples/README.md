# Scenario gallery

The canonical installable examples are in
[`scripts/latchline/examples/`](../scripts/latchline/examples/).
The original `recovered-pair.json` is retained here for the documented
source-checkout commands and is checked against the packaged version.

From the source checkout:

```sh
python3 scripts/scenario.py example
python3 scripts/scenario.py example exhausted-pair > /tmp/exhausted.json
python3 scripts/scenario.py run /tmp/exhausted.json > /tmp/exhausted-receipt.json
python3 scripts/scenario.py inspect /tmp/exhausted.json /tmp/exhausted-receipt.json
```

For source-independent installed usage, replace
`python3 scripts/scenario.py` with `latchline-scenario`.
