# Create deck engine (CREATE-DECK-ENGINE-01)

DMS Create drafts slides and docs from governed data. With this flag on, a model then designs the
deck or document with the deck engine's skill pack, and DMS and the engine govern the result
before anything ships. The engine is a separate service (C:\Deck-Engine). DMS calls it over HTTP
and never imports it. The engine holds no keys and calls no model.

## What happens on a slides or doc run

1. Draft turn (unchanged Create): the model writes parts with SQL. DMS runs the SQL through the
   grant and SQL gates and the judge traces every figure. Nothing below runs if the draft is not
   shown.
2. Evidence: the shown draft (titles, sentences, result rows, chart rows) becomes engine evidence,
   40 rows and 12 columns per table at most. Secret-shaped tokens are redacted.
3. Engine: `GET /skills` (the director skill pack, versioned) and `POST /compose` (the same evidence
   laid out with no model: the baseline).
4. Design turn: one call through OpenVault with the Create role (`reason` unless
   `DMS_CREATE_OV_ROLE` says otherwise), the customer `ov_` key, and `max_tokens` 8000. DMS names a
   role, never a model or provider. The copy sent to the model has PII cells masked.
5. DMS guard on the returned spec: the kind is the one asked for; every figure in text, KPIs, chart
   values, scatter and bubble points, and table cells is a figure in the evidence or a share,
   difference or ratio the Create judge already accepts (the judge's own helpers); figures glued to
   Chinese text are checked too; no secret-shaped token; no PII; image `src` is dropped.
6. Engine `POST /check`: browser-measured governance. `fails > 0` does not ship.
7. One repair turn gets the reasons (DMS issues or the engine's `repair` lines). If it still fails,
   the engine baseline ships. The view says which, and why (`deck.source`, `deck.replaced_because`).
8. Confirm: `POST /render` with `format: zip` and `strict: true`. Files land in the session folder:
   `slides.pptx` (or `doc.docx`), `.pdf`, `.html`, `slide-NN.png` (or `page-NN.png`), a contact
   sheet, `deck-spec.json` and the engine report.

| Case | What ships |
|------|------------|
| Flag off | Exactly what shipped before: `create_files.render_artifact`. No engine call. |
| Engine unreachable at draft | Built-in renderer. View `deck.status` is `unavailable`. |
| Model spec untraced, unsafe or failing twice | Engine baseline (`deck.source` `engine`). |
| Engine refuses the render at confirm | Built-in renderer. Stored `deck.status` `render_failed`. |
| Draft edited or restored after the design | Built-in renderer for that version (the design was for an older version). |

## Settings

| Variable | Meaning |
|----------|---------|
| `DMS_CREATE_DECK_ENGINE` | Default off. Exact digit 1 only, and only with a URL. A padded 1 stays off. |
| `DECK_ENGINE_URL` | The engine, e.g. `http://127.0.0.1:8790`. |

Swap scenario: any renderer that serves the same four routes (`/skills`, `/compose`, `/check`,
`/render`) replaces the engine by changing `DECK_ENGINE_URL`. Turning the flag off swaps back to the
built-in renderer.

## Run it

In-repo engine (this checkout, no extra keys):

```
python scripts/run_deck_engine.py --port 8790
```

Then `DECK_ENGINE_URL=http://127.0.0.1:8790`. The process serves `GET /skills`, `POST /compose`, `POST /check`, `POST /render`. It copies numbers from evidence and does not call a model.

External Windows engine (optional swap):

```
cd C:\Deck-Engine
.venv\Scripts\python.exe -m deck_engine serve --port 8790
```

Offline check, no key, no OpenVault call. Runs the real Create code in process against the real
engine and a fictional lake; the two model turns are replayed from the script:

```
cd C:\netie-src\dms-deck
$env:PYTHONPATH = "apps\api;packages\core;packages\cortex_client;packages\executor;packages\ledger;packages\ao_vendor;packages\create_docs"
python scripts\create_deck_engine_e2e.py --out out\create-deck-e2e
```

Expected: `designed` ships the model spec (source model, 0 fails); `invented` claims two figures the
data does not have, is sent back once, and the engine baseline ships (source engine).

## Live OpenVault (optional)

Design turns post a role to OpenVault (`reason` unless `DMS_CREATE_OV_ROLE` says otherwise). DMS
names a role, never a model or provider, and holds only the customer `ov_` key from the request.
Keys and the route policy stay in OpenVault. Use the operator's existing policy. Do not pin a
paid hop or import a provider key for this path. Free hops on that role are enough.

DMS: `DMS_CREATE=1`, `DMS_CREATE_DECK_ENGINE=1`, `DECK_ENGINE_URL=http://127.0.0.1:8790`.
Do not set `DMS_CREATE_GENERATOR`. Offline e2e is the default. `--live` calls OpenVault with
`NETIE_OV_KEY` from your shell and never prints it:

```
$env:NETIE_OV_KEY = "<your ov_ customer key>"
python scripts\create_deck_engine_e2e.py --live --out out\create-deck-live
```

DeepSeek: by the 2026-08-22 decision DMS model calls never reach DeepSeek. Do not add it to a role
list that DMS uses.

## Slides from a chat (`DMS_SLIDES`)

`dms_core.slides` uses the same engine and the same judge, and one more route: `POST /preview`, which
returns the check report and a picture of every slide. Order of work: collect (SQL runs again), compose
(no model), preview, then the design turn. Requires `DMS_SLIDES=1`, `DMS_CREATE_DECK_ENGINE=1` and
`DECK_ENGINE_URL`. The in-repo engine (`scripts/run_deck_engine.py`) has no `/preview`.

## Known gaps

- The shared Create judge (`create_generator._NUM`) treats CJK as word characters, so a figure glued
  to Chinese text (`收入9999万元`) is never matched in the draft judge. The deck guard splits digits
  from CJK before checking, so the design turn is covered; the draft judge is not. Fixing the
  shared pattern changes default-path behaviour and belongs in its own change.
- The draft turn sends no `max_tokens` (CREATE-01 design). OpenVault then uses its default of
  4096, which can cut a long slides draft. The design turn sends 8000.
- The built-in renderer draws charts with matplotlib, which has no CJK font here (warnings, boxes
  for Chinese labels). It is only used when the engine is off or fails.
- Docs: the design turn works for `doc` too (engine `report-blue` and `memo` packs); the offline
  harness exercises slides only.
- Decks of four or more slides must vary content layouts (no consecutive repeat, no layout more
  than twice on a deck of twelve or fewer, four distinct layouts once there are five content
  slides). 1-3 slide fixtures skip that gate.
