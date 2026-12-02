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
| `DMS_CREATE_DECK_ENGINE` | Default off. Only the digit 1 turns it on, and only with a URL. |
| `DECK_ENGINE_URL` | The engine, e.g. `http://127.0.0.1:8790`. |

Swap scenario: any renderer that serves the same four routes (`/skills`, `/compose`, `/check`,
`/render`) replaces the engine by changing `DECK_ENGINE_URL`. Turning the flag off swaps back to the
built-in renderer.

## Run it

Engine (its own venv):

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

Relay check, no key: answer the real prompts yourself (or with any model) and replay them through
the real code. `--demo` uses DMS's own demo warehouse (locations, inventory, suppliers, shipments,
alerts, transactions):

```
python scripts\create_deck_engine_e2e.py --demo --turns out\relay\turns --out out\relay\run
```

The run stops at each model turn and writes `turn-N.prompt.md` (exactly what OpenVault would get).
Write the answer to `turn-N.reply.txt` and run the same command again. Turn 1 is the draft (JSON
with SQL), turn 2 the design (an engine spec). A refused draft shows up as a second draft prompt
with the judge's issues in it.

Whole app on a laptop, beside the live stack: run this checkout's API on :8091 with
`DMS_CREATE=1`, `DMS_CREATE_DECK_ENGINE=1`, `DECK_ENGINE_URL`, `DMS_CREATE_WAREHOUSE` (a copy of
the demo warehouse, not the file the live :8090 holds), `DMS_CREATE_GRANTS` and
`DMS_CREATE_STORE`, then the UI with `VITE_API_TARGET=http://127.0.0.1:8091` (Vite takes the next
free port, e.g. :3001). Studio, Create, slides; the DMS key is one of `DMS_API_KEYS`, the
OpenVault key is your `ov_` customer key.

## BYOK: let Claude design the decks

Keys stay in OpenVault. DMS holds only the customer `ov_` key it is given per request.

1. Add your Anthropic key in the OpenVault console (`http://127.0.0.1:3010`, keys). Do not put it
   in a file, an env var for DMS, or a chat.
2. Route policy. Anthropic is not in OpenVault's default role lists. The repo ships
   `C:\netie-src\OpenVault\config\route_policy.claude.json` (founder decision 2026-11-27: Claude is
   the DMS serving path). Start OpenVault with
   `OPENVAULT_ROUTE_POLICY` pointing at that file (or an operator copy). Changing the variable
   needs an OpenVault restart, and a restart re-seals the vault: unseal it again after.
   This puts Claude first in all six roles for every caller of that OpenVault, not only Create.
3. Spend cap. OpenVault refuses a paid hop unless the vault key that would spend, or the caller,
   has a USD cap. The shipped file caps `callers.dms`, but an issued `ov_` key is its own budget
   scope (its key id; `app.py` sets `caller_id = caller.api_key_id`), so that cap does not cover
   Create calls made with a customer key. In an operator copy, add one of:
   `"caps": {"keys": {"<anthropic vault key id>": {"daily_usd": 5}}}` or
   `"caps": {"callers": {"<ov key id>": {"daily_usd": 5}}}`.
   Without it the Claude hop is refused and the role walks on to the free hops, so the deck is
   designed by a free model. The Create log shows the served model; check it.
   Laptop: `C:\netie-run\policy\route_policy.laptop.json` (founder 2026-11-30) marks Claude free,
   so no cap is needed there. On 2026-11-30 the laptop vault held no Anthropic key at all (groq,
   openrouter, google, nvidia, cerebras only), so every "Claude first" role was served by a free
   model. `GET /api/freeroute/status` lists the pooled providers without any key value.
4. DMS: `DMS_CREATE=1`, `DMS_CREATE_DECK_ENGINE=1`, `DECK_ENGINE_URL=http://127.0.0.1:8790`.
5. Live check, in your own shell (the script reads the key from the environment and never prints
   it):

```
$env:NETIE_OV_KEY = "<your ov_ customer key>"
python scripts\create_deck_engine_e2e.py --live --out out\create-deck-live
```

DeepSeek: by the 2026-08-22 decision DMS model calls never reach DeepSeek. Do not add it to a role
list that DMS uses.

## Known gaps

- The shared Create judge (`create_generator._NUM`) treats CJK as word characters, so a figure glued
  to Chinese text (`收入9999万元`) is never matched in the draft judge. The deck guard splits digits
  from CJK before checking, so the design turn is covered. The draft judge fix is its own change
  (CREATE-JUDGE-CJK, branch `claude/create-judge-cjk`).
- The Create screen does not show the deck yet: no `deck.status`, source, score, contact sheet or
  download links, and Confirm gives no visible result. The API returns all of it; the files are in
  the session folder.
- Fixed here, found by the relay run: a query with tied rows (`GROUP BY status ORDER BY n DESC`)
  failed the rerun check about half the time (`rerun_mismatch`), because tied rows come back in
  either order; the rerun now compares rows as a set. A DATE or TIMESTAMP column crashed the draft
  (`date is not JSON serializable`); rows now carry dates as text.
- The draft turn sends no `max_tokens` (CREATE-01 design). OpenVault's Anthropic adapter then
  uses its default of 4096, which can cut a long slides draft. The design turn sends 8000.
- The built-in renderer draws charts with matplotlib, which has no CJK font here (warnings, boxes
  for Chinese labels). It is only used when the engine is off or fails.
- Docs: the design turn works for `doc` too (engine `report-blue` and `memo` packs); the offline
  harness exercises slides only.
