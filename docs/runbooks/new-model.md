# When a new model comes out, or an old one is retired

One rule: no install moves to another model until the gate says ADOPT.

## Set the pin once

`DMS_MODEL_PIN_FILE=/etc/dms/model_pin.json` holding
`{"model": "<exact model id>", "last_good": ""}`. Ids are matched exactly. If a
server reports the same model under another name, list it:
`"aliases": {"<id>": ["<the other exact name>"]}`.

With a pin set:

| What happens | What the customer sees |
|---|---|
| The pinned model answers | normal answer |
| Its name is gone (404 or 410) and `last_good` is set | chat answers carry `model_fallback` in their notes; Studio, forecast and other model features refuse |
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

- fewer than 40 questions were answered by a model;
- the baseline is not the model in the pin file;
- either run answered (right or wrong) fewer than 10 questions;
- both files are the same run, or the two runs did not ask the same pack;
- in either run, a question a model saw does not name that exact model;
- in either run, more than 10% of questions got no answer (in the baseline,
  model errors count too);
- right answers fell by more than 5% of the pack;
- model errors (bad format, pin refusal) rose by more than 2;
- **any** question is newly wrong. Fixed ones do not pay for it.

Only the last one can be overridden, by a person:
`adopt ... --by "name" --accept-wrong "why"`. The reason and the question ids go
into the pin file's history.

A question the server refused without calling a model (`model_calls` 0) needs
no model name and does not count as evidence. A timeout is `no_answer`; run
`run` again with the same `--out` to ask only those.

KEEP is not a reason to edit the pack or the limits. Read `newly_wrong`, fix the
harness or prompt in a ticket, and run the gate again.

## Limits to know

- **A proxy that echoes the requested name cannot be detected.** The pin and the
  gate check the name the reply carries, not which model ran.
- The same model is not wrong on exactly the same questions every run, so two
  runs of one model can list a newly wrong question. Measured 2026-12-24, one
  Sonnet twice over the 60: right 29 and 27, wrong 4 and 4, 8 outcomes changed.
  Those two files were made before the rules above and are not a pass under them.
- With OpenVault, DMS sends no model name. Routing must be changed in OpenVault;
  the pin only refuses what does not match.
- Cortex's own model calls (`/v1/insights`) do not go through this pin.
