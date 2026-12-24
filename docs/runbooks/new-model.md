# When a new model comes out, or an old one is retired

One rule: no install moves to another model until the gate says ADOPT.

## Set the pin once

`DMS_MODEL_PIN_FILE=/etc/dms/model_pin.json` holding
`{"model": "<exact model id>", "last_good": ""}`. Use an exact id, not an alias
such as `claude`.

With a pin set:

| What happens | What the customer sees |
|---|---|
| The pinned model answers | normal answer |
| Its name is gone (404 or 410) and `last_good` is set | answer, with `model_fallback` in the answer's notes |
| Its name is gone and there is no `last_good` | "no longer available", no figure |
| Another model answers, or the reply names no model | "a different AI model answered", no figure |
| The pin file cannot be read | "cannot be read", no figure |

## Move to a new model

1. Start a test DMS API that serves the new model, **without** `DMS_MODEL_PIN_FILE`.
2. Run the pack on the old model (the baseline), then on the new one:

   ```
   python scripts/verify/model_gate.py run --api-base URL --model OLD --bird-dir DIR --out base
   python scripts/verify/model_gate.py run --api-base URL --model NEW --bird-dir DIR --out cand
   ```

3. Decide:

   ```
   python scripts/verify/model_gate.py adopt --baseline base/result.json \
       --candidate cand/result.json --pin-file model_pin.json --by "your name"
   ```

4. ADOPT writes the pin; the old model becomes `last_good`. KEEP writes nothing
   and prints why. Copy the pin file to the install and restart the API.

## What makes it say KEEP

- wrong answers went up at all;
- right answers fell by more than 5% of the pack;
- model errors (bad format, refused call, gone) rose by more than 2;
- more than 10% of questions got no answer;
- any answer came from a model other than the one named, or none named its model;
- the two runs did not ask the same pack.

KEEP is not a reason to edit the pack or the limits. Read `newly_wrong`, fix the
harness or prompt in a ticket, and run the gate again.

## Limits to know

- Run the baseline twice and compare the two first. If the gate says KEEP for the
  same model, the pack is noisy at that size and the verdict needs a second run.
  Measured 2026-12-24, the same model twice over the 60 questions: ADOPT, right
  29 and 27, wrong 4 and 4, 8 outcomes changed. A timeout is `no_answer`; run
  `run` again with the same `--out` to ask only those.
- The pin checks the name the reply carries. It cannot check that the server told
  the truth about which model ran.
- With OpenVault, DMS sends no model name. Routing must be changed in OpenVault;
  the pin only refuses what does not match.
- Cortex's own model calls (`/v1/insights`) do not go through this pin.
