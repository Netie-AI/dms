# DMS UI: the one Netie look

DMS Studio uses the same look as Netie Crew (crew issue #13). One page for anyone changing `apps/ui`.

## Where it lives

- `apps/ui/src/crew-tokens.css` is the Crew list: grounds, ink, lines, one accent, the ask, bad and good
  states, data colours, glass, shadows, type, shape and motion. Copy changes from Crew; do not add
  values here.
- `apps/ui/src/index.css` maps the Tailwind theme to those tokens and clears Tailwind's own palette,
  sizes, weights and shadows. The `--color-*` names the pages use (`ink`, `ink-muted`, `line`,
  `accent`, `warn`, `danger`, `badge-ok`) point at the tokens.
- Inter is self-hosted from `@fontsource-variable/inter`. The build writes `assets/Inter-OFL.txt`
  beside the font files. No CDN.

## Rules

- Sizes: 12 small, 13 table, 14 body and section, 15 talk, 20 page, 28 one figure. A field is 16 on
  a phone and a phone tab label is 11. Classes: `text-xs`, `text-table`, `text-sm`, `text-base`,
  `text-page`, `text-hero`.
- Weights: 600 for a page title, a big figure or something unread. 500 for names and buttons. 400
  for everything else.
- One green (filled) button on a screen. Flat grounds, thin lines, and a shadow
  (`shadow-[var(--shade-3)]`) only on what floats: a menu, a dialog, a sheet.
- No gradients, no glow, no serif.
- `src/lib/crewLook.test.ts` reads every stylesheet and class string and fails on anything outside
  this list.

## Light and dark

The system picks light or dark. The switch in the top bar goes system, light, dark and stores the
choice in `localStorage["dms-look"]` and `<html data-look>`. Ask and Operate mode do not change
colours.

## The answer page

`src/components/answerKeep.test.tsx` renders every badge, refusal, "not checked" note and source
kind at desk and phone width and compares them with `answerKeep.before.json`, recorded before the
look changed. A restyle may add words. It may not remove or fold away any of them.

## Netie Crew and the app switcher

- The top left holds `<netie-switch here="dms">`: the Netie tile with the other Netie apps behind it. The
  element is Netie Crew's own file, `apps/ui/src/netie-bar/netie-bar.js`. Never edit it here: change it
  in Netie Crew and take it again (`tests/test_app_switcher_01.py` compares the copy).
- The list comes from DMS itself. `GET /v1/suite` reads the file that `DMS_SUITE_FILE` names: the
  `suite.json` that Netie Crew writes on its page "Netie apps". The contract is `docs/SUITE.md` there.
  Unset, there is no route, nothing is loaded, and the tile and "DMS" stand there. The same with fewer
  than two apps in the list. A signed-in viewer gets the apps that were opened to viewers and no others.
- In a container, mount the folder of that file and not the file: a change makes a new file.
  Compose: `DMS_SUITE_DIR` is that folder (same path inside); `DMS_SUITE_FILE` names the file.
  Both unset: no list, compose still starts.
- "Make it a job" on an answer opens `<crew>/app#/jobs?new=<question>&from=dms&ref=<way back>`
  in a new page. Crew's address is the one in the list. Without Crew in the list it is the build setting
  `DMS_CREW_URL`, and without both there is no button.
- The way back is the question, because DMS does not keep an answer: `<DMS>/#ask=<question>&space=<Space id>`
  opens the chat in that Space with the question in the box, and nothing is asked before the person presses
  (`src/lib/askLink.ts`). Any page may link to DMS like this.

## Screenshots

`npx playwright test e2e/crew-look.spec.ts` (with the UI on :3000 and the API stubbed) writes every
page at 390x844 and 1440x900, light and dark, to `apps/ui/test-results/crew-look/`.
