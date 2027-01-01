# CHANGELOG

Append-only. Never edited, only added to. Newest first.

## 2027-01-01 - SQL Server CI retries the Microsoft ODBC package download

- **Fixed.** The `sqlserver` job retries the Microsoft package key and `msodbcsql18` install when the package host returns 429. The job still fails if the driver is missing after those retries.

## 2027-01-01 - Playbook agent: figure-checked text, honest model stamp, no regex rewrite

- **Fixed.** With `DMS_PLAYBOOK_AGENT=1`, a plain-text reply is served only when every figure is in the executed rows. A harness crash returns `ask_failed` and does not say the data cannot answer. A `TypeError` does not retry the model without tools. `served_model` is stored per request. The CLI shim labels a reply with the model the CLI named, or with the backend that ran, and does not fail over when a model is pinned. The DuckDB prefix-regex rewrite is removed; the prompt says `~` is a full-string match. A failed Space catalog load is a visible error. The review no longer warns that a filter dropped half the rows. The figure check reads unmasked rows; the envelope still masks personal values. Flag off is unchanged. Live eval not remeasured. Not PASS.

## 2027-01-01 - Playbook agent: pinned-model recovery, answer grain, column masking

- **Fixed.** With `DMS_PLAYBOOK_AGENT=1`, one failed or empty model call retries once and keeps earlier executed rows. Model calls use their own timeout, default 120 seconds, inside the request deadline. A timeout is `model_timeout` and an exhausted turn budget is `turns_exhausted`. The SQL tool result carries one review, and a simple query may answer in the same turn. The final result is the rows and columns asked for; `return_answer` may serve a retained earlier result. Shape, ranking, and year checks return to the model as repairable tool errors. Masking classifies each source column once. A question that names two currencies is blocked only when the SQL combines or converts amounts. A transient source disconnect retries once. The CLI shim accepts ordinary final text, logs empty and unparseable replies separately, retries once on the same backend, and does not fail over when the model is pinned. Flag off is unchanged. Live eval not remeasured. Not PASS.

## 2027-01-01 - Playbook agent: DuckDB prefix match, review budget, provider status

- **Fixed.** With `DMS_PLAYBOOK_AGENT=1`, DuckDB SQL whose `~` or `REGEXP_FULL_MATCH` pattern starts with `^` and does not end with `$` is rewritten with sqlglot to `regexp_matches` before it runs, so a prefix pattern keeps a suffixed value. The review turn after checked rows does not spend the work-turn budget. A fallback answer states the returned values. Provider and usage-limit failures return `provider_failed` or `usage_limited`. The envelope stamps `served_model`. A proposed complement rule that drops a document exception is flagged for a steward and is not rewritten. Flag off is unchanged. Live sales not remeasured. Not PASS.

## 2026-12-27 - SQL Server in the API image (`pyodbc` + `msodbcsql18`)

- **Added.** The API Dockerfile installs Microsoft's Linux ODBC Driver 18 (`msodbcsql18`, `ACCEPT_EULA=Y`, founder 2026-12-27) and `unixodbc`, and pip-installs `pyodbc`. The Microsoft apt repo is added from `packages-microsoft-prod.deb` so Debian 13 (`python:3.11-slim`) gets the 2025 signing key. `dms-executor` declares `pyodbc` the same way it already declares `PyMySQL`, so live DMS and the guest trial can connect to external SQL Server next to MySQL and PostgreSQL without an optional extra.
- **Fixed.** Live SQL Server TLS follows the connect-page `settings.tls` values (`verified` / `encrypted` / `off`), matching the daily-copy path.

## 2026-12-27 - SLIDES-STUDIO-01 and NEXT-STEPS-01: from an answer to finished slides (`DMS_SLIDES`, off)

- **Added, off.** `POST /v1/slides` runs the SQL of the chat's answers again and streams a finished deck from the deck engine, with no model, in seconds. A model turn may then improve the layout or make a change the person typed. PowerPoint and PDF. Exact digit 1, and the deck engine on.
- **Judge.** Rows from the browser are not taken. A sentence is kept only when its figures trace to the rows. A design that shows any other figure is refused, and the deck on the screen stays.
- **Added.** Under an answer: Create slides, Word report, hand over to Crew (where `env.js` names `DMS_CREW_URL`), and follow-up questions made from the answer's own rows. A new chat offers questions that the Space's tables can answer. A + menu beside the question box.
- **Changed.** At every width a finished answer is shown from its top. The question box grows with the text.
- **Fixed.** SQL run again by DMS (Adjust preview, decks, workflows) came back with every cell of an uploaded file masked, because the lineage did not find `bronze.<table>`. Personal columns and pay stay masked.
- **Fixed.** The deck check read the engine's `result_id` ("part-1") as a claimed figure, so a correct design could be refused.

## 2026-12-26 - Star-union scanner: TRIM(FROM), BY NAME space, dollar quotes

- **Fixed.** ``TRIM(FROM ident)`` is a function argument, not a FROM-first arm. ``UNION ALL BY NAME`` keeps a space before the next token. ``$$...$$`` / ``$tag$...$tag$`` strings are not rewritten.

## 2026-12-26 - Unparseable DuckDB star unions match by name

- **Fixed.** ``FROM t WHERE ... UNION ALL FROM u``, ``FROM t USING SAMPLE ...``, and ``TABLE /*x*/ t`` (or ``--`` comments) now match by name (1,120). Comments between ``TABLE`` and the ident are skipped. An unparseable DuckDB ``UNION`` is rewritten to ``BY NAME``, never run positionally.

## 2026-12-26 - Star-union rewrite covers FROM-first, COLUMNS(...), and TABLE arms

- **Fixed.** Fast skip is only ``UNION``. ``FROM t UNION ALL FROM t``, ``COLUMNS(c -> true)``, ``COLUMNS([...])``, and ``TABLE t UNION ALL TABLE t`` now match by name (1,120). ``TABLE ident`` arms become ``SELECT * FROM ident`` before parse.

## 2026-12-26 - Star-union rewrite covers quoted stars, COLUMNS(*), and WITH RECURSIVE stacks

- **Fixed.** Fast skip is ``UNION`` plus ``*``, then the AST decides. ``"a".*``, ``COLUMNS(*)``, and a star stack inside ``WITH RECURSIVE`` whose right arm does not read that CTE now match by name (1,120). A true recursive CTE union stays positional.

## 2026-12-26 - Star-union rewrite covers SELECT a.* and remaining execute paths

- **Fixed.** The fast skip matches ``SELECT *``, ``SELECT*``, and ``alias.*``, not only the spaced form. ``execute_space_sql`` and ``demo_warehouse.execute_sql`` apply the same ``UNION ALL BY NAME`` rewrite.

## 2026-12-26 - UNION ALL of SELECT * matches columns by name

- **Fixed.** Two monthly files with the same names in a different order no longer mix columns under ``UNION ALL SELECT *``. Ingest groups by the name set and projects by name. Execute rewrites a star union to ``UNION ALL BY NAME`` (DuckDB). Explicit-column unions stay positional. Same-order stacks still total correctly. A swapped-header pair that used to serve 460 now serves 1,120.

## 2026-12-25 - No second reviewer, and a version tested by a simulated team

- **Changed.** No merge waits for a second reviewer or a second model (DR-0013). CI on the exact head decides.
- **Fixed.** The CLI shim no longer resumes a session, so one request cannot see another's text.
- **Fixed.** Busy asks wait in a fair line, and sign-ins survive a restart.
- **Before an upgrade:** run `netie.py open-spaces` once, or older Spaces stay hidden.

## 2026-12-24 - SPACE-ACCESS-02: Create, signing and steward work for signed-in people (dms#268)

- **Fixed, with `DMS_SSO=1`.** Create accepts the signed-in session; it asked for a DMS key that sign-in then refused. Drafts, documents, decks, apps and signed files record their Space and maker, and members of the Space reach them. Feedback rows and the runs feed no longer show another Space's questions.
- **Migration `0020_sign_space`.** Two text columns on `dms.sign_documents`.
- **Changed.** With `DMS_CREATE_STORE` set, document and deck runs are kept there and outlive a restart.
- **Fixed, with `DMS_SSO=1`.** An ask no longer tells the model or the person the names of tables this Space does not hold; the lake keeps every Space's uploads in one file. A table of another Space reads as one that does not exist. Sign-in off is unchanged.

## 2026-12-24 - Release 2026-12-24: a total never leaves cells out in silence, and a deployable install

- **#947** A total over text cells is whole, or it is not served, and the person reads which cells could not be read. `DMS_PARSE_COVERAGE=0` turns it off; compose now defaults it to 1.
- **#980** A refusal says its reason in plain words by default. `DMS_PLAIN_REASONS=0` turns it off.
- **#1088** The model states whether its result answers the question. A no is never shown as a figure.
- **Fixed.** Right answers that were withheld: a limit the person typed, two named years written as one range, a month written as 1997-12.
- **Install.** One command for a team server, backup and restore, sign-in required under compose, a model pin (`DMS_MODEL_PIN_FILE`, unset). Result files are deleted after 30 days; `DMS_RESULT_RETENTION_DAYS=0` keeps them.

## 2026-12-24 - #1090: privacy judged by the data an answer returns (`DMS_PII_BY_DATA`, off)

- **What.** Exact digit 1 turns it on; the owner has not decided. On, the question's words no longer refuse an answer that ran SQL. Every output is traced to its stored columns; a personal one is withheld in the rows, text, chart, download and drill-through, and the answer names it. A statement that picks, compares or splits rows by a personal column is refused.
- **Grant.** `DMS_PII_COLUMN_GRANTS` = `{"<person id>": ["table.column"]}` lets one person see one column. With SSO off every asker is the same person. Pay keeps its own rule.
- **Ceiling.** A person's name in a column whose name and values do not look personal (`buyer`) is shown until a steward approves a `pii` mark on it.

## 2026-12-24 - SPACE-ACCESS-01: a signed-in person reaches only their own Spaces (dms#268, dms#287)

- **Changed, with `DMS_SSO=1`.** Every route checks membership (`dms.space_members`, by sign-in email). A route with no stated rule is closed to people. Nobody is a member of an existing Space after an upgrade: an admin adds people with `POST /v1/space-members`. Login off is unchanged.
- **Added.** `/v1/space-members`, and a test that walks the route table and fails on a route with no rule.
- **Fixed.** Compose passes `DMS_CONNECT_AUTH`, `DMS_HARNESS_SEC`, `DMS_PLAIN_REASONS`, `DMS_PARSE_COVERAGE`, `DMS_SOURCES_PAGE` and the data-file settings (dms#904).

## 2026-12-24 - Studio reads finished: rail, sizes, wording, no 404 probes (#841, #842, #843, #844)

- **#841** The collapsed rail shows an icon and a name for each page. The phone tabs use the same icons.
- **#842** Text is at least 12px at every width, answer text and buttons 14px or more. Controls are at least 32px high on a desktop, 44px on a phone or tablet. A visible focus ring, and white text no longer sits on the bright green fill in Operate mode.
- **#843** No "mock" wording. Create app, doc and slides open a side panel that says what it makes and what to do next; it sits below the demo banner and never covers it. Doc and slides now save from a button in the panel, not on the menu click. ACL, DATABASE_URL, "envelope" and Space ids are plain words now, or gone. The Library folder names still come from the API.
- **#844** `GET /v1/features` also reports `feedback`, `skills`, `skill_runner` and `estate_catalog`. Studio asks for those routes only when they are on. `GET /v1/auth/me` is still asked on each load and answers 404 while sign-in is off: that is the sign-in check and was left alone.
- **Answer layout on a desktop.** The answer comes first, then one row: Download Excel, Chart, View SQL, Share answer and More, which opens every other tool in place. A refusal or an ask-back shows only the tools that work without a result, as a phone already did. Loss: the Excel, Word and slides copy of a refusal has no button now.
- **Tables and bar charts.** Numbers line up on the right, and one column shows one number of decimals (184,320.50, 142,880.00). Display only: exports and stored values are unchanged.
- **Fixed.** The Sources pane showed each source's share (1 divided by the number of sources) as an amount in RM. It now shows the row count only.
- **Fixed.** The upload receipt and Runs say what was found in a file in sentences. A loaded file is never told to load again, and the storage note that could name another Space is not shown.

## 2026-12-23 - HARNESS-BUDGET-01: model calls work inside a daily limit with DMS_HARNESS_SEC=1

- **Fixed.** OpenVault serves no tenant budget route, so the flag refused every Cortex generate call, and the main model path (`post_chat`) was not checked at all. Now every model call DMS sends is checked. When OpenVault answers 404, DMS counts calls per tenant per UTC day (`DMS_BUDGET_CALLS_PER_DAY`, default 200) in `model_calls.sqlite` beside the warehouse file. Any other OpenVault failure still refuses. A founder decision (F23) still stands on whether OpenVault should own this.
- **Added.** `netie.py` starts Studio, prints the address to open, and has `doctor`. It mints the DMS service bearer at install.
- **Fixed.** The Compose appliance points at OpenVault on 5080, a port Cortex accepts.

## 2026-12-23 - HARNESS-SHAPE-01 and the accuracy branch, BIRD Mini-Dev first 100

- **What.** main plus #1030 (with #1013/#1029), #1032, #1031, #1027, #1026 and #1028. A result whose shape would be refused goes back to the model once. A 5xx or empty model reply is tried once more.
- **Measured** (NAS, cold, learned memory off, one run, concurrency 3, `DMS_PLAIN_VALUE_LINK=1`, other new flags off, code `af21aae`): 57 correct, 8 wrong, 35 abstained of 100, p50 20.3 s, served `claude-sonnet-5-6` (97; 3 had no model reply). The 17 Dec run was 33 / 35 / 32, p50 36.0 s.
- **After the measure.** `list` alone no longer counts as a several-rows ask (CI: a right QUALIFY answer was refused). #1030's `which <plural>` several-rows rule was dropped, a one-record relaxation of E10 was removed too (it served a wrong filtered list), and #1030's name exemption no longer covers places (location, site, store, depot, plant, office), which stay under the steward tag. These change the ask path; the numbers above were measured before them.
- **Not attributable to code alone.** The shim changed too (dms#1060, model pinned); the 17 Dec model was not recorded. n=100, one run. Not PASS.

## 2026-12-23 - answers over what a steward confirmed, and DMS's own objects

- **#284, #520** `DMS_ONTO_ASK` (off, exact digit 1). A question in a Space that is not a demo Space is planned by the model over the confirmed things, links and measures of that Space only. DMS checks the plan against the question's own words, writes the SQL from the confirmed definitions, and passes it through the one join gate and the plain path's checks. The answer names what it used. What is not confirmed is `no_confirmed_ontology`, `no_declared_measure`, `no_declared_link` or `no_declared_object`, with an offer to propose it. No other lane runs for that Space. With `DMS_ONTO_ASK_REST=1` confirmed definitions answer first and a question past them goes to the old lanes; the answer then says that no confirmed definition stood behind it. Seen with a live model on the demo company: five questions with a known answer were 5 right without the lane, and 1 right, 4 refused, 0 wrong with it, over what the model proposed and one press confirmed. Scripted pack of 62 questions over three made-up companies, not a live score: before right=23 wrong=27 not answered=12, after right=45 wrong=0 not answered=17 (17 of 17 are meant to be refused). 207 careless plans: wrong=0. No live model was run.
- **#283** `/v1/ontology/review` and the Ontology page: every proposal in plain words with what was measured on the data now and one example; confirm, rename or refuse each. A link to rows that do not exist cannot be confirmed. A figure listed again on many dates is pointed out and can be counted on the latest date.
- **#280, #285, #286** `DMS_ONTO_ACTIONS` (off, exact digit 1; DR-0008 is still proposed). Create, change, link and unlink DMS's own objects: before and after, rules as data, one registered function, one transaction, one audit row, one Cortex ledger entry, one approval, one undo. Migration `0019_onto_things`. A customer's system is only read.
- The join gate and the total guard take two new arguments that only this lane passes (`DATE_TRUNC` read like `CAST`; a place read twice as origin and destination). Without them both answer as before. An adversary round by another family is still to do.

## 2026-12-22 - pilot scorecard (crew #4)

- `DMS_FDE_KIT=1 python scripts/fde/kit.py scorecard --dms URL --space ID --questions q.csv` asks each customer question through `POST /v1/chat/ask` and writes one xlsx (Counts sheet first; then question, answer, SQL, outcome, returned rows). It grades with `eval_pack.grade_envelope`, the K5 grader, and writes through the stdlib `dms_core.xlsx_ooxml` writer. A refusal is right only on a `should_refuse` row. A question with no known answer is "needs a person". There are no percentages under 300 graded questions. A progress file means a rerun never asks a stored question again. How-to: `docs/fde/SCORECARD.md`.

## 2026-12-17 - HARNESS-PRECISION-01 fewer false refusals, exact projections

- **Why.** NAS 17 Dec BIRD Mini-Dev first 100 cold (learned memory off) was 33/100: 26 extra/missing columns, 9 list-vs-total cardinality, 12 name/address PII abstains on public granted data, 7 grouped/ranked demotes, 4 mask_token_leak, 4 first-hop prose, 4 scalar. `week_ending` was tagged DOB.
- **What.** Prompt/tool pack VERSION 8 asks for exactly the named columns in order, aggregate only, no helper id/name unless asked. One post-SQL projection trim when the question names N items and SQL returns more, or SELECT *, or a single-total ask with extra columns; rows stay full. `question_requests_pii` abstains only on hard kinds (email, NRIC, phone, account, DOB, passport). `_TYPED_DATE_COL` treats `_ending` as a period date. E12 `_PER_GROUP_ASK` includes list, plural which, for every. Recover from executed rows on `mask_token_leak` when unmask is granted. One E4 recover hop from rows. Facility, warehouse, branch, and company names are not personal; a hospital-shaped warehouse label stays visible. A first hop with no SQL gets one `run_sql` nudge instead of giving up. Thin empty/no-SQL refusals do not ask the person to name tables. An aggregate over a join whose dimension keys are not unique is `fanout_refused`: one rewrite to pre-aggregate or DISTINCT the dimension, then abstain; a 2x doubled sum is never served green. Invented figures, unverified joins, and grants stay closed. Year-pad on a 2026 ask is not this change.
- **Tests.** `tests/test_harness_precision_01.py`. Prompt pack version 8. No BIRD remeasure here.

## 2026-12-17 - E2E-LAND-01 review: schema subject, locative fallback

- A subject that names a numeric column is a metric; a dimension/category column or cell value is an entity. No noun list. Fallback when the subject is not in the row schema: locative ``is PRED in YEAR`` is a period, except reporting verbs, degree adjectives with a determiner, ``X of Y`` where X is not total/sum/revenue, and a non-bare follow-on. ``The warehouse is busy in 2023`` and ``Demand is high in 2023`` stay periods. ``Orders of magnitude are reported in 2023`` and ``Store is reported in 2023, largest 12.50`` stay measures. ``The total of units is reported in 2023`` stays a total-head period.

## 2026-12-17 - E2E-LAND-01 review: metric subjects default to measure

- ``is PRED in YEAR`` is a measure unless the subject head is an entity/activity (store, market, company, business, sales, orders, customers) or total/sum/revenue. ``The value is reported in 2023`` and ``average of totals is`` stay measures. ``X is YEAR`` cannot tell value from store, so the closed list is the entity side.

## 2026-12-17 - E2E-LAND-01 review: quantity head noun vs entity period

- The noun next to the copula is the subject head, so ``this number`` / ``total number`` / ``Numbers are`` are measures and ``the store is busy in YEAR`` is a period. A comma-set-off predicate on a quantity NP (``The count, reported in 2023``) is a measure. Quantity vs entity is a closed head-noun list.

## 2026-12-17 - E2E-LAND-01 review: quantity subjects are measures

- ``the {noun} is PRED in YEAR`` is a measure unless ``{noun}`` is total/sum/revenue. ``Number of orders is reported in 2023`` is a measure. ``The total is reported in 2023`` and ``Sales are high in 2023`` stay periods.

## 2026-12-17 - E2E-LAND-01 review: count heads, for-locative, fraction tokens

- A count/units subject plus `in YEAR` stays a measure (`The count is reported in 2023`). A total-head predicate plus a follow-on (`..., largest 12.50`) stays a measure; a bare `The total is reported in 2023.` stays a period. A copula complement number plus `for YEAR` is a period. Fractions (`½`) peel as numeric modifiers.

## 2026-12-17 - E2E-LAND-01 review: numeric modifiers vs locative predicates

- Numbers and number-like tokens (`2`, `2x`, `12.50`) between an amount linker and FY/Q/H/year are modifiers, so the year is the value. `in`/`during`/`within` after a predicate (`highest`, `reported`) stays a locative period; a number that is the copula complement (`is 20.50 in 2023`) stays a period.

## 2026-12-17 - E2E-LAND-01 review: linker-prefix modifiers, bare total, 4-digit amount

- A copula/comparison linker with only modifiers between it and a period mark is a measure (`exactly FY 2023`). Sentence-initial `2023 total.` is a measure. A 4-digit amount such as 1000 is not a prior year bound.

## 2026-12-17 - E2E-LAND-01 review: keep symbol linkers while stripping wrap

- A trailing `=` / `:` / hyphen amount linker is not stripped with the separator run after it (`Total =; FY 2023`). A hyphen after a digit stays a range mark (`2022-2023`).

## 2026-12-17 - E2E-LAND-01 review: non-word wrap, in-year total

- Any run of non-letters/non-digits between an amount linker and a period mark is transparent (semicolon, dash, slash, curly quotes). A following `total`/`is` keeps `revenue`/`sum` in YEAR a period. `&` and `/` year ranges stay period.

## 2026-12-17 - E2E-LAND-01 review: wrap-transparent linker, year ranges

- Commas, parens and quotes around a period mark do not hide an amount linker. A year range (`2022 and 2023`, `2022-2023`) is a period. `Revenue for YEAR` stays a period; `sum`/`revenue` in YEAR without copula stays unbacked.

## 2026-12-17 - E2E-LAND-01 review: just-below, set-at, through/across

- `just below` and `is set at` are amount complements. `sum`/`revenue` in YEAR is a period only with copula/colon after the year. `through`/`across`/`until`/`by` and `Sold in YEAR` are periods.

## 2026-12-17 - E2E-LAND-01 review: just-above, total-in comma, self-join

- Amount-link continues across a newline (`is\\nFY 2023`). `just above` is a measure comparator. `The total in 2023` is a period only with copula/colon after the year. `Units sold in` and `between YEAR and YEAR` are periods. Self-join of one physical table is still unverified_join.

## 2026-12-17 - E2E-LAND-01 review: amount complement vs time preposition

- A date-cell year is a measure when it is the value of an amount expression (`=`, amounts to, stands at, is roughly, totalled). It is a period after a time preposition (in/throughout/within/early/from-to) or as a noun modifier. Wrapped `_2023_` / `'2023'` stay period. Default unbacked.

## 2026-12-17 - E2E-LAND-01 review: structural period vs measure year

- A date-cell year backs a token only as a period reference that is not a measure frame (copula, colon, just over, up to, over, sold). Newlines are sentence breaks again. Default unbacked. `from`/`Q1 of`/`2023's total`/paren `in (2023)`/word-form `in two thousand twenty-three` stay served. `( order_date )` is a year filter.

## 2026-12-17 - E2E-LAND-01 review: months-after-year, count-in, date_created_utc

- "<year> months/years/quarters" is a period only with total/sum after the noun, or Qn/Hn after the year. Count/units/items "in <year>" stay unbacked even with another figure, unless "is <row-count>". "The 2023 total", "Orders for 2023.", markdown/newline "in 2023", glued FY2023 stay served. `date_created_utc` and `(order_date)` are year filters.

## 2026-12-17 - E2E-LAND-01 review: colon-total years, is-in, glued FY2023

- A date-cell year after a total/count/sum label ("The total: 2023 months", "Sum: 2023 months") stays unbacked even when the suffix is a period noun. Copula "is/was in" and "is for year" are measure slots, same as "is for". Glued `FY2023` is a period construct like `FY 2023`.

## 2026-12-17 - E2E-LAND-01 review: copula measure years, H1/in-2023 period, date affixes

- A date-cell year in a copula measure slot ("is 2023 months", "is for 2023", "comes in 2023") stays unbacked even when another figure is in the same comma/and/newline span. Sentence-initial "<year> <noun>" is a period only when an aggregate (total/sum) follows the noun, so "2023 orders total 20.50." stays served and "2023 units were sold" does not. "in 2023" / Qn / Hn / FY are period without needing a second figure. Word-form years must spell the full year ("two thousand five"), not a bare small number ("twenty five" for 2005). Date heads may be followed by utc/at/on affixes (`order_date_utc`, `created_at_utc`); `day_count` / `createdBy` stay non-dates.

## 2026-12-17 - E2E-LAND-01 review: same-sentence period years

- A date-cell year backs a token only in clearly period phrasing in the same sentence, and only when that sentence also states a different row-backed measure. Word-form years stay unbacked even if a digit year elsewhere is a period. Date idents are the whole name or the last token (`order_date`, `last_updated`); prefix tokens (`day_count`, `time_zone`) are not. Double-quoted `"order_date"` counts.

## 2026-12-17 - E2E-LAND-01 review: period allowlist and date-ident tokens

- A date-cell year backs a token only in an explicit period construct: preceded by in|during|since|as of|as at|FY|fiscal|year|Q1-Q4, or "for <year>" when another figure is row-backed, or "<year> <period noun>" (year/quarter/month/H1/H2). Measure slots stay unbacked, including word-form years. `created`/`updated` are date idents only with a following at/on/date/time/ts or ident ending At/On; `datetime` is a date token. Compact YYYYMM in IN() and quoted `[order_date]` / `` `order_date` `` still count.

## 2026-12-17 - E2E-LAND-01 review: period-label years and ident tokens

- A date-cell year in a measure slot ("The total is 2023. The largest line is 12.50.") stays unbacked even when another figure is row-backed. It may still label a period ("in 2023", "2023 orders"). Compact YYYYMM on candidate/validate/mandate/runtime is not a year filter; whole tokens only (`order_date`, `yyyymm`, DATE literals still count).

## 2026-12-17 - E2E-LAND-01: land #1013 on main with three gate fixes

- **Why.** PR #1013 (HTTP API e2e proof) sat behind main. Reviewers flagged three green-wrong gates: a year taken from a date cell backing a measure figure, YYYYMM/YYYYMMDD in sku/id counting as a year filter, and a strict unverified join passing because `plausible_links` was non-empty and `_evaluate_join_and_union` returned no error from fewer than two physical tables.
- **What.** Merge origin/main `49243f3a` into a new land branch (keep both sides' intent on the ten conflicts). A date-cell year may label a period next to a backed measure but does not back "The total is 2023." Compact YYYYMM/YYYYMMDD on a non-date column is not a year predicate; a bare YYYY still is. Unverified inferred links stay an abstain / ask-back. No grant check loosened.
- **Tests.** `tests/test_e2e_proof_fixes.py`: date-cell year vs measure, sku/id YYYYMM pad, unverified join with stubbed few-physical-tables eval.

## 2026-12-14 - merge batch: complete results, plain reasons, parse coverage, off-topic ask-back, calibration

- **#1005** (`1fae0b1b`) Every executed result is stored whole; no LIMIT is injected. The model sees a labelled preview, never a cut result presented as the whole. Open: the whole result is held in memory before it is stored, and stored results have no retention or clean-up yet (founder decision for the 100 MB to 1 TB range).
- **#983** (`51af940d`) OFFTOPIC-ASKBACK-01. A question that is not about the Space data asks back with grounded suggestions, behind `DMS_ASKBACK_OFFTOPIC` (off by default). Refs #975: the issue stays open until the flag is on by default.
- **#1018** (`86ba76de`) Tests only. 17 envelope tests on DuckDB and SQLite pin #950 and #940 on the no-LIMIT design: a figure is served only if it is in the complete result. The superseded #946 was closed.
- **#989** (`cf216a69`) PLAIN-REASONS-01. Each refusal reason code maps to one plain sentence and one next step, behind `DMS_PLAIN_REASONS`. It rewords an outcome already decided and changes no badge, figure or row. Refs #980: naming the filter that matched nothing after a 0-row query is not done.
- **#1017** (`aeba78fc`) PARSE-COVERAGE-01. An aggregate over a `TRY_CAST` that parsed no selected row is not served as a figure (reason `no_parseable_value`). Refs #947.
- **#1002** (`24b0cace`) DMS-CALIB-01. Eval isolation (`DMS_EVAL_MODE`), confidence labels and a calibration curve. Open: which graded pack produces the calibration file, and whether `DMS_ANSWER_BAR` turns on.

## 2026-12-14 - merge batch: jobs, streaming ingest, tool wire, lease close, figure check, scale gate

- **#1008** (`487e9a32`) DMS-JOBS-01. Big queries run as async jobs with progress, cancel and spill to disk.
- **#1006** (`4d7cded6`) DMS-INGEST-01. Folder and zip ingest stream to Parquet with a manifest and per-file receipts. Peak RSS is read from `VmHWM`, not the parent's `ru_maxrss`.
- **#1014** (`212f2f38`) PLAIN-TOOLS-WIRE-01. The plain path speaks the OpenAI tool wire. Refs #978: the issue stays open until the live run on the cloud VM is recorded.
- **#1003** (`851201f1`) The plain path closes its Db handle for every dialect. DuckDB was leaking one serving lease per ask.
- **#1004** (`68542c79`) Closes #996. A figure check that cannot run serves no model text: the answer shows the executed rows behind "I could not check the figures", and the cause is logged.
- **#1015** (`2f69d96f`) The scale nightly gate runs the smoke in a fresh process and reads its own `VmHWM`. It had scored the pytest shard's peak (1.22 GiB on #1005). The 1 GiB cap is unchanged.
- Removed the merge-conflict markers #1012 left around its own entry below. Its text is unchanged.

## 2026-12-13 - HTTP API e2e proof runner, MY pharma demo, hop-path bugfixes

- **Why.** The NAS (Claude Code CLI shim on :8091) was offline. A Cloud Agent VM had to prove DMS through `/v1/chat/ask` only, with a real model hop or a labelled deterministic backend, on four datasets including a Malaysian pharmacy demo.
- **What.** `scripts/e2e_api_proof.sh` boots a loopback Cortex stub, the OpenAI-compatible CLI shim, and DMS (`DMS_LLM_DIRECT=1`, `DMS_LEARNED_MEMORY=0`) and runs `scripts/verify/e2e_api_proof.py`. Malaysian pharma fixture + generator (`tests/fixtures/malaysian_pharma.py`, `scripts/demo/gen_malaysian_pharma.py`) with 8 demo questions and ground truth. F32 ignores CTE aliases; ISO date cells back year tokens; people-map lineage is not a PII direct abstain; YYYYMM counts as the asked year; grouped bronze `_src` checks filter by `_source_file`; per-leg model timeout is `model_call_s()`.
- **Tests.** `tests/test_e2e_proof_fixes.py`, `tests/test_malaysian_pharma_fixture.py`. Live HTTP: Acme 11/11, Straits 10/10 (Farah reconcile 3/3), Pharma 8/8, BIRD Mini-Dev 20 cold 10 correct / 4 wrong / 6 abstained, 0 placeholders. Not PASS.

## 2026-12-12 - bulk row-log spans, streaming uploads, non-blocking staged ingest

- **Why.** NAS ingest ran at ~100 s/MB (29 files / 15 MB took 1,576 s; 3 files / 2.2 MB took 240 s) because `_write_land_row_log` inserted one record per row via DuckDB `executemany`, while Studio routes read whole uploads into memory (blocking 1 GB+ files under the 3 GiB container limit) and `batch_ingest` swallowed mid-batch `IngestWaitTimeout` as per-file `ingest_error`.
- **What.** `bronze._land_row_ranges` stores contiguous row-fate spans via bulk `read_csv`, with `bronze._land_row_log` preserved as a `generate_series` view (migrating existing base tables in a transaction). `/v1/studio/ingest` and `/ingest-batch` stream 1 MiB chunks to disk, close `UploadFile` spools immediately, scan bounded prefixes in `guard_upload_path`, and run `batch_ingest` via `run_in_threadpool`. CSV and `.xlsx` triage/trim stream rows without full grids in RAM; CSVs >= 1 MiB stage off-lake with single-pass `DECIMAL(38,s)` casting, `(rowid + 1)` `_src` lineage, and sliced publish so concurrent readers stay non-blocking while `IngestWaitTimeout` propagates to HTTP 409.
- **Tests.** `tests/test_ingest_scale_01.py` and `scripts/verify/ingest_scale_bench.py`: 100 MiB (25 files) in 20.84 s (4.80 MiB/s, 176.5 MiB RSS) and 1 GiB CSV in 60.01 s (17.07 MiB/s, 1,053.1 MiB RSS) vs 0.062 MiB/s legacy.

## 2026-12-12 - deterministic table summary, grouped money, name-column charts (#1007)

- **Why.** NAS of `c42904f7` was 5/5 and 7.6-9.7s, but the first top-5 after container start was still `Here are the query results.`, money was `110277.305`, chart x used CustomerID, and `act_as_user` asked Northwind questions in Warehouse Ops / `bronze`.
- **What.** A placeholder or empty compose fails and repairs. `{f1}` and row-backed digits render as grouped money (`110,277.31`); the figure check matches numerically, including a check that splits on commas. Chart x prefers a name column over an id. `act_as_user` questions fit the Space; the uploaded table is the real name, never bronze.
- **Tests.** Placeholder then summary; grouped money vs split check; CompanyName over CustomerID; Warehouse Ops stock questions, Northwind pack, `_public_table("bronze.stock")=="stock"`.

## 2026-12-12 - table summary, Warehouse Ops smoke, chart hint (#1007)

- **Why.** NAS retest of `72f491e6` served 5/5 direct questions, but table answers were still `Here are the query results.`, `act_as_user` asked Finance, and chart asks returned `chart: null`.
- **What.** A quantity already in the rows may be written as digits (not only `{f1}`). Recover keeps that sentence. `act_as_user` picks Warehouse Ops / Northwind and asks about the uploaded table. The plain path attaches a Netie/VIZ-01 `{type, x, y}` spec (plus `kind` for SimpleChart). No #998 renderer. Invented figures still drop. Full rows still return.
- **Tests.** Ranked summary without placeholders; 999 dropped; recover keeps the sentence when the check cannot run; `grouped_chart` from hint or a small grouped table; act_as_user space pick.

## 2026-12-12 - figure check: rounding, percent, honest refusal (#996)

- **Why.** A count that ran the right SQL (8 discontinued products) was dropped as `figure_not_in_rows` because `list_quantities` could not run (`quantities.md` missing, or `OvCallError`). The same code refused BIRD averages, percentages, and one-cell aggregates whose figures were in the rows. The user-facing sentence was "I can't state a figure that is not in the query result."
- **What.** The digit check treats a rounding of a row value and 100 times a fraction in (0, 1) as the same figure. A check exception is logged. `figure_check_unavailable` has its own sentence. `/health` is degraded when a required plain prompt file is missing. After a failed check, the executed rows are shown with a sentence whose figures come from the cells. Invented figures are still dropped. Overlap: PR 993 also calls `settle`; recover runs in `_envelope`. PR 1003 is a different region of `plain_path.py`.
- **Tests.** `tests/test_plain_figure_check_996.py`: count 8 with a dead check, average 1.234 written 1.23, 50% of 0.5, one-cell COUNT, hallucinated 999 dropped, recover-off uses the check-unavailable sentence, missing `quantities.md` degrades health.

## 2026-12-12 - first-hop miss only; egress= on post_chat

- **Why.** Fail-fast on `c1297366` used `post_chat(body, **kwargs)` (AST egress gate), passed `deadline` to a timeout-only Chat (TypeError), pre-checked the key so a patched `post_chat` never ran, treated a later-hop timeout as a miss, and put `abstained: True` on the fall-through dict (abstain builder scan).
- **What.** Each `post_chat` call declares `egress=`. Extra first-hop kwargs retry without them on TypeError. A miss after a completed hop stays an envelope. Fall-through is not an abstain dict. No key or URL is the first `OvCallError` from `post_chat` (instant).
- **Tests.** Previously red on `c1297366`: egress, abstain builder, figure-words, door-guards, tools-wire, reasons. Local: 103 passed.

## 2026-12-12 - plain path fail-fast when there is no model

- **Why.** With the product default on, a user with no reachable model held the ask until the serving deadline. Studio sat on Finding tables. Pinning `DMS_PLAIN_PATH=0` in the sell-profile demo hid that.
- **What.** No `ov_` key, no OpenVault URL, an unauthorized hop, or a first-call miss/timeout (`FIRST_CALL_S` = 3.0) returns `None` from `take_plain` so the existing path can run. Later hops keep the 30 s statement budget. The progress ladder records `find` failed. The sell-profile fixture still pins 0 so it tests that path. Stream is on while the plain path is on (unless the digit `0`).
- **Tests.** `tests/test_plain_path_01.py`: no model under 1 s, unreachable under `FIRST_CALL_S + 1`, existing path still L1, `find` failed on the ladder.

## 2026-12-12 - sell-profile e2e pins DMS_PLAIN_PATH=0

- **Why.** `lint-type-test` on `93695fe0` passed ruff and mypy, then Playwright `e2e/sell-profile.spec.ts` timed out on `Finding tables`. Product default is the plain path, so `take_plain` answered before `DMS_SELL_PROFILE`.
- **What.** `scripts/verify/sell_profile_demo_server.py` and `apps/ui/playwright.sell-profile.config.ts` pin `DMS_PLAIN_PATH=0`. The sell-profile fixture path stays the thing under test. Product default is still on.

## 2026-12-12 - mypy union-attr on catalog FK column and FK lists

- **Why.** `lint-type-test` on `dd147f23` failed mypy: `_ontology_from_schema` iterated `info.get("columns")` / `info.get("fks")` after a second `get` call, so the `isinstance(..., list)` check did not narrow (`plain_path.py:781` and `:799`).
- **What.** Bind the list once, then iterate. No behaviour change.

## 2026-12-12 - ruff F402: ontology payload column key loop

- **Why.** After pytest shards went green, `lint-type-test` ran ruff and failed: `for field in` in `_payload_columns` shadowed `from dataclasses import field` (`packages/executor/dms_executor/ontology.py:2213`).
- **What.** Loop variable renamed to `col_key`. No behaviour change.

## 2026-12-12 - pytest pins DMS_PLAIN_PATH=0 at import and before module fixtures

- **Why.** After the product default flipped on, CI pytest shards 1, 2, and 4 failed on `eb1a7537`. Function-scoped autouse ran after module-scoped fixtures (redteam harness, pack door, findings) asked, so `take_plain` called OpenVault and those asks ERROR/XPASS. Requesting the `monkeypatch` fixture from that autouse also left `schema_context.stop_index_builds` patched during lake teardown (`test_flag_off_calls_no_schema_function`).
- **What.** `tests/conftest.py` sets `DMS_PLAIN_PATH=0` at import, re-pins in a module autouse, and pins per test with its own `MonkeyPatch` (same pattern as `_fake_cortex_runs_on_the_dms_file`). CI pytest shards set the job env so subprocess asks inherit 0. Product default is still on unless the digit `0`.
- **Tests.** Local: `tests/test_plain_path_01.py`, `tests/redteam/test_redteam_harness.py`, `tests/redteam/test_pack_door_recheck_01.py`, `tests/redteam/test_redteam_findings.py`, `tests/test_aif_grade_01.py`, `tests/test_schema_retrieve_01.py::test_flag_off_calls_no_schema_function` -> 102 passed, 23 xfailed.

## 2026-12-12 - DMS_PLAIN_PATH default on: compact schema, catalog FK joins, learned SQL rerun

- **Why.** On BIRD Mini-Dev 98 at `77fcad37` the default path scored 7/98 EX (7.1%), median 15 to 18 s. The plain model scored 72/98 (73.5%) at 1.6 s. The merged-but-off plain path scored 59 to 64%. Gate-cost on the default path: qualifier 33, unverified_join 28, fk_intact 11, serving deadline 7. The product still sent new questions through the rule lanes.
- **What.** `DMS_PLAIN_PATH` is on unless the digit `0`. A typed bool is honoured. Unset is on. Pytest and the stub 52 pin `0` because they have no model. A new question takes the direct AI path first: the model writes SQL, the database aggregates, the prefix is a compact schema/ontology map (column value samples only, no raw rows, no `sample_rows` tool). An exact known question re-runs saved SQL live (`learned_memory.exact_action`). Thin info (empty result, no SQL, tool cap) asks back. Rule 16 stays: a Space with stored links is measured as before; a Space with none measures catalog foreign keys the same way (`Ontology.verify` then the allowlist). A join with no declared FK still refuses. Stacks draft PRs #986 (OpenAI tool wire), #987 (door checks), #988 (figure-in-words), #989 (plain reasons behind `DMS_PLAIN_REASONS`), #990 (`opentelemetry-api<1.46`). Does not merge, close, or delete those PRs.
- **Tests.** `tests/test_plain_path_01.py` (default on, catalog FK join, guessed join refuses, learned rerun, thin ask-back, no `sample_rows`). `tests/test_plain_tools_wire_978.py` updated for figures and `list_quantities`. Prompt pack `VERSION` 3.
- **Not done.** Live BIRD 98 was not remeasured here (no OpenVault key, no Claude spend). Stub 52 with the product default on is reconfirm without a model; CI pins `0` so the rule-lane label stays comparable. `fk_intact` and the figure check stay gates. Qualifier gates do not run while this path is on.

## 2026-12-04 - PLAIN-TOOLS-WIRE-01: the plain path speaks the OpenAI tool wire (#978)

- **Why.** OpenVault `/v1/chat/completions` is OpenAI-compatible. The plain path sent Anthropic tools (`input_schema`, `tool_choice {"type":"auto"}`) and read `content[].tool_use`. The Anthropic hop answered 400 `openvault_anthropic_unsupported` and OpenAI-compatible hops answered 400, so every `DMS_PLAIN_PATH` ask ended `OvCallError` and abstained.
- **What.** Tools are `{"type":"function","function":{name,description,parameters}}`, `tool_choice` is `"auto"`, calls are read from `choices[0].message.tool_calls`, and results go back as `{"role":"tool","tool_call_id",...}` after an assistant message carrying `tool_calls`. Every call id gets a tool message, including a call the loop skips. The Anthropic `tool_use` parse is removed. Grants, number-not-in-rows, masking and `MAX_TOOL_TURNS` are unchanged. `apps/api/Dockerfile` now copies `prompts/` so `prompt_dir()` resolves in the image.
- **Tests.** `tests/test_plain_tools_wire_978.py` (a strict fake OpenVault that 400s a non-OpenAI request, recorded OpenAI-format replies, rendered text, rows and `assert_envelope_valid`). Five tests fail on the previous head and pass now.
- **Not done.** No live model run (needs the NAS and an `ov_` key; `OPENVAULT_API_KEY` must be set next to `DMS_PLAIN_PATH`). `askback_choices.py` still sends a non-OpenAI tool shape; see the PR.
## 2026-12-04 - CI publishes the two images the NAS compose pulls

- **What.** `.github/workflows/ui-image.yml`: a push to `main` now also tags the Studio build `ghcr.io/netie-ai/studio:main` and `:sha-<short sha>` (the `dms-studio` tags stay), and a new `push-api` job builds `apps/api/Dockerfile` and pushes `ghcr.io/netie-ai/dms-api:main` and `:sha-<short sha>`. The cortex-contract wheel comes from the same sparse checkout, token and `python -m build --outdir deploy/wheelhouse` step as `compose-tls-smoke` in `ci.yml`. No Dockerfile changed. Actions are SHA-pinned like the rest of the file.
- **Checks.** YAML parses; actionlint 1.7.12 with shellcheck reports no errors. The workflow has not run on GitHub yet.
- **Changed before merge (2026-12-23).** `dms-api` and the `studio:` tags publish from a manual run on `main` only (`workflow_dispatch`). A push to `main` publishes `dms-studio` as before. Publishing on merge is a founder decision.
## 2026-12-04 - CITE-EXAMPLE-01: the envelope names the verified example that shaped an answer (#981)

- **What.** `DMS_CITE_EXAMPLE` is off unless a true token. On, a served answer lists each steward-approved verified example that was in the model's prompt as `verified_examples` (`question`, `approver`) on the `POST /v1/chat/ask` envelope, and Studio shows "Based on verified example: <question> (approved by <approver>)". The stored SQL and answer are never listed; the example stays context and the model still writes the SQL (DR-0012).
- **Rules.** Only a row with a recorded approver is cited (a user Yes row or pick memory has none). At most 3. An abstain lists none. Off, the envelope and the Studio markup are unchanged. The key is a DMS stamp like `ai_first`, not a `contract/` field. An approver that looks like an email is masked by the existing PII pass.
- **Tests.** `tests/test_cite_example_01.py` (envelope, rendered text and rows, on and off, off byte-identical) and `ResultView.test.ts`.
## 2026-12-03 - host install docs: the HARNESS_SEC budget trap and the connect bearer (#922)

- **What.** DEPLOY.md and the Monday checklist said `DMS_HARNESS_SEC=1` refuses every provider call. It refuses only the API-only `POST /v1/insights` route and the suggested-question call; the Studio chat ask still answers. The RUNBOOK connect fallback now names the DMS service bearer that `DMS_CONNECT_AUTH=1` needs, and says the `/v1/connect` grant step is not part of that path. No code change.
- **Tests.** `tests/test_deploy_connect_path_01.py`: the step 5 settings, connect refused without the bearer and landed with it, the chat answer from the landed rows with the flag on and off, and `/v1/insights` refused `tenant_budget_denied`.
## 2026-12-03 - dms.env lint for the host install (DMS-ENV-LINT-01, #924)

- **What.** `scripts/ops/lint_dms_env.py` checks `/etc/netie/dms.env` against DEPLOY.md step 5 before the first start: placeholders, lines bash would not assign, demo fallback, never-set auth switches, a `DATABASE_URL` line, any `*_API_KEY`, and no connect switch. It warns on a word or a padded `1` for a `DMS_` flag. Key names only, never values. Run by hand from the Monday checklist; the launcher does not call it.
- **Tests.** `tests/test_lint_dms_env_01.py`: the DEPLOY.md block itself passes, each rule refuses without printing a secret canary.
## 2026-12-03 - PLAIN-LIMITS-LOCK-01: pin the hostile-model limits that hold (#937)

- **Tests only.** `tests/test_plain_path_limits_hold_01.py` (SQLite and DuckDB, scripted model) pins the limits that held in the 2026-12-03 adversary round:
  - nine write and escape shapes run nothing;
  - tool-argument injection returns errors;
  - a runaway query stops at `STATEMENT_TIMEOUT_S`;
  - an instruction in a row cannot get its figure served;
  - figures not in the rows are refused and fair renderings are served;
  - `validate_compiled_sql` and `governed_query` refuse the CTE-shadow and `query_table` reads.
- No product code changed.
## 2026-12-03 - vm_prove --no-model for an install with no model GO (VM-PROVE-NOMODEL-01, #944)

- **What.** `scripts/verify/vm_prove.py --no-model` runs only the checks that make no model call: DMS, Cortex and OpenVault health (`build.sha` against `--expect-sha`, `dirty`, Postgres backend), the anonymous connect probe that must be 401 `connect_auth_required`, scale_smoke and the listener scan. It writes `vm_prove.no_model.json`, reports the live 52 and ESTATE-10 as not run, and its `ok` is never a full prove. Without the flag the script is unchanged.
- **Tests.** `tests/test_vm_prove_nomodel_01.py` over real HTTP against a loopback stand-in: each box fails by name, unreachable is a failure, the probe is anonymous to the documentation host, and no model pack runs.
## 2026-12-03 - fde_land.py sends the bearer on the SQL connect (FDE-LAND-BEARER-01, #948)

- **What.** `scripts/verify/fde_land.py` sent no `Authorization` on `POST /v1/studio/sources/sql`, so on the host install (`DMS_CONNECT_AUTH=1`, no SSO) the landing stopped at step 1 with 401. It now sends `FDE_DMS_BEARER` there too, and a `connect_auth_required` stop names what to set. Without the bearer the request is unchanged.
- **Tests.** `tests/test_fde_land_01.py`: with the switch on, no bearer stops at connect named and runs nothing else; the bearer lands and every answer equals the source; a wrong bearer is refused and never echoed. The first two are red on main.

## 2026-12-03 - plain path: rule 16, column mask, AI_SQL_RAN

- **What.** `_check` runs `unverified_join_reason`. A Space join with no verified link does not execute. Served text and rows stay masked unless `unmask_columns` names the column. A served plain answer is `AI_SQL_RAN`, shown in Studio as "AI SQL, not checked". Provenance stays `ai`. A typed bool is still honoured, per the Lead.
- **Tests.** An unverified join does not run. A caller with no unmask grant does not see the raw email. The served badge is not `L2_VALIDATED`.

## 2026-12-03 - plain path abstains go through build_abstain

- **What.** Ask-back, a figure that is not in the rows, and a plain-path failure now call `build_abstain`. The served package scan no longer sees an abstain built in `plain_path.py`.

## 2026-12-02 - DMS_PLAIN_PATH: one model loop, flag off

- **Why.** On BIRD Mini-Dev the plain model scored far above the DMS path. The checker was blocking correct SQL, extra columns were vetoed, and most questions became ask-backs.
- **What.** `DMS_PLAIN_PATH` is off unless the raw value is the exact string `1`. A typed bool is honoured as given. On, one OpenVault `sql` role sees a cached granted schema map (`cache_control`), ontology lines and masked samples, and the learned-SQL examples only. Tools are `list_tables`, `describe_table`, `sample_rows` and `run_sql` (6 turns, a repeat stops). Execute refuses only an ungranted object or a non-SELECT. One retry on a database error or an empty result. Ask-back only for an ungranted table. The composition step unmasks the answer. A number that is not in the rows is not served. Provenance is `ai`. `scripts/verify/plain_vs_pipeline.py` grades captured arms offline. No per-run dollar cap. The OpenVault daily cap is untouched.
- **Tests.** `tests/test_plain_path_01.py`, `tests/test_plain_vs_pipeline.py`, and `plain_vs_pipeline.py --self-check`. Stub 52 flags off: ai=0 rule=43 before and after.

## 2026-12-03 - F-TBD-119 and value synonyms: two parked entries for join-key variants and general value synonyms (#898)

- **Docs.** Two entries in `PARKING_LOT.md`, from the PRD ruling on dirty values of 2026-12-03.
  - F-TBD-119 JOIN-KEY-VARIANT-01 (#896), P1, lane C (unstaffed). Unlock: #890 merged, F-TBD-116 (#893) merged, and an A2 count of at least one padded-key orphan on a non-demo Space.
  - General value synonyms (`KL` vs `Kuala Lumpur`), P1. Unlock: a steward-confirmed synonym store under #38 item 4, plus an A2 count. Such a filter still serves green today with no hint.
- Docs only. No code changed. Not measured.

## 2026-12-03 - F-TBD-123a: the engine-lake preflight checks Cortex's file and the flag (#907)

- **Changed.** `scripts/ops/preflight_engine_lake.py` (run by `start-dms.sh` after the steward preflight, before migrations and the server) now also refuses on these codes: `engine_lake_malformed`, `engine_lake_not_literal`, `engine_lake_relative`, `engine_lake_flag_off` (`DMS_ASK_ENGINE_LAKE` is not exactly `1`), `cortex_env_unreadable`, `cortex_lake_not_literal`, `cortex_lake_not_named`, `cortex_lake_malformed` and `engine_lake_mismatch` (the real paths of the two values differ). `engine_lake_not_named` and `engine_lake_missing` stay.
- `cortex.env` is not parsed. Bash sources it twice, as `start-cortex.sh` does, each run in its own empty temp directory. A value that depends on where or as whom it is sourced (`$PWD`, `$(pwd)`, `${HOME:-...}`) is refused; so is a variable `set -u` finds unset (`$USER`, which only systemd sets). `start-dms.sh` passes `--cortex-env /etc/netie/cortex.env`.
- Tests: `tests/test_preflight_engine_lake_01.py`, 33 tests, including `start-dms.sh` itself. Must-fail: the shipped relative pair `data/dms_demo.duckdb` on both sides printed `preflight_engine_lake: ok` before, and now refuses `engine_lake_relative` with exit 1. On the VM (Linux), 2b9a90ca printed ok for `$PWD`, `$(pwd)` and `${HOME:-...}`; the merged head refuses all three `cortex_lake_not_literal`, and a literal control passes. The four `start-dms.sh` tests and two CRLF cases are skipped on Windows; CI runs them on Linux.
- Follow-up to #906. This checks the deploy's claim at start, not Cortex reporting its own file.

## 2026-12-03 - F-TBD-123a: DMS does not start without the serving file Cortex runs on (#906)

- **Added.** `scripts/ops/preflight_engine_lake.py` (stdlib only) exits 1 with `engine_lake_not_named` when `CORTEX_WAREHOUSE_DB` is unset (`DMS_ORACLE_WAREHOUSE` names nothing), and `engine_lake_missing` when the path is not a file. `--env-file` reads `dms.env`.
- **Changed.** `deploy/systemd/bin/start-dms.sh` runs it after sourcing `dms.env`, before migrations and the server, under `set -euo pipefail`. `start-cortex.sh` is unchanged.
- **Before deploying to a running host:** `dms.env` must set `CORTEX_WAREHOUSE_DB` to the file Cortex executes on, or DMS refuses to start. Check with `preflight_engine_lake.py --env-file /etc/netie/dms.env`; it must print `preflight_engine_lake: ok`.
- Tests: `tests/test_preflight_engine_lake_01.py`, 7 passed; `test_vm_prove_01` unchanged and green. The `DEPLOY.md` line waits on #815, #862 and #826.

## 2026-12-03 - F-TBD-121a: the contract door rechecks the file Cortex ran on, and fails closed (#905)

- **Fixed.** The contract door measured rule 16 on `self._warehouse or warehouse_path()`, the DMS seed, while Cortex ran the SQL on its own file. On the armed path a join broken only in Cortex's file served "Total spend is RM 29,606.00." under `L2_VALIDATED` (gold 29,990). Now the contract door uses `self._engine_lake()` (`warehouse_identity.executed_lake`) for the text-numeric rule, rule 16, the join repair, `no_ontology_join_reason` and clause 1. No flag.
- **Fixed.** With no engine file named, the door returns the named abstain `unverified_join:check_unavailable:engine_lake_not_named` before any check runs. No check is a pass. `explicit_engine_warehouse()` reads `CORTEX_WAREHOUSE_DB` only; the `DMS_ORACLE_WAREHOUSE` alias names nothing there.
- **Deploy order.** After this change every armed contract answer abstains on a host whose `dms.env` does not name `CORTEX_WAREHOUSE_DB`. Land #906 with or before this.
- Tests: `tests/redteam/test_certified_recheck_121a.py` on the armed path (a real `CortexClient` over `httpx.MockTransport`), through `POST /v1/chat/ask`. R7a (padded engine file) was `L2_VALIDATED` 29,606 at the #900 head and now abstains naming `lot_from_supplier`. R8 (alias only) was `L2_VALIDATED` 29,606 and now abstains `engine_lake_not_named`. R9 (a clean engine copy that differs from the seed) serves the engine's figure. R7b (generative door) stays a strict xfail until F-TBD-123 part b. `tests/conftest.py` now names the file for 33 fake-Cortex tests in 12 modules (the DMS file for 8, an engine-shaped copy with `txn_type` OUT/IN for 4).
- **Tests.** Two isolation fixes in `tests/conftest.py`: the fake-Cortex fixture uses its own `MonkeyPatch`, so other autouse teardowns no longer run under a test's patches; and every test starts with no clause-1 value groups bound (`stated_values._ASK_GROUPS` leaked from `test_schema_retrieve_01` into `test_impossible_filter_zero_01`, which also failed on main `fdb7ca8b` in that order).
- Targeted local runs only. A wider local set ran out of time, so CI runs the whole matrix. The VQ door is 121b, not here.

## 2026-12-03 - F-TBD-116 VALUE-VARIANT-SPLIT-01: a filter that selects some spellings of a stored value asks back (#902)

- **Fixed.** On a lake that stores one value under several spellings (`'DHL MY'`, `'DHL MY '`, `'dhl my'`), `carrier = 'DHL MY'` counted only one, and `status <> 'DELIVERED'` still counted the others. The figure was an undercount (or inflated) at `L2_VALIDATED` (redteam D-027, D-031). No flag.
- **Added.** `stated_values` checks each condition whose values are all stored against the column's spelling classes (`fold_key`: lower case, outer whitespace trimmed, inner space, `_` or `-` between two letters or digits removed). A condition that selects some spellings of a class but not all is refused as `value_split`. `UPPER(TRIM(carrier)) = 'DHL MY'` and an IN of every spelling serve. The text names the column and the spellings left out and asks "Count all spellings, or only ...?". A personal column, or a class with a spelling the mask withholds, names none and gives only the count.
- The repair guard treats `value_split` like `value_not_found`. The readings door drops a split reading instead of offering it as a card. A column with more than 50,000 distinct values is not indexed.
- Tests: `tests/test_value_variant_split_01.py` through `POST /v1/chat/ask` with `assert_envelope_valid`. With the split check cut, 12 of 17 fail and the five controls pass. D-027, D-031, D-035 and D-038 XPASSed strict and are held as `VARIANT_SPLIT_HOLDS`.
- Cost, measured locally on a 1M-row table with a 40-value column: p50 141 ms cold and 123 ms warm per string filter, against 68 ms without the check. Not in this PR: the two pick cards, V12 and the all-readings-split ask-back.

## 2026-12-03 - F-TBD-110 PR1c: clause 1 probes each list member and each condition under OR, CASE and FILTER (#901)

- **Fixed.** Clause 1 probed each top-level AND conjunct as a whole, so a value that is not stored passed in five shapes: one dead member hidden by a live one in `IN`, a dead member in `NOT IN`, `status = 'a' OR status = 'b'`, `CASE WHEN`, and `COUNT(*) FILTER (WHERE ...)`. Reproduced on main `939ac5ef` as 4, 36, 0, 0.0 and 0 served. The PRD agent's run on the warehouse copy found 189 vs 666, 524 vs 496, 0 vs 3,877, 0.0 % vs 23.72 % and 0 vs 2,846. No flag.
- **Changed.** Each `IN` / `NOT IN` member and each comparison under OR, in CASE WHEN and in FILTER is probed on its own. The refusal says one value among others. A stored value that yields 0 in combination still serves.
- **Added.** `Measure.value_groups`: per column, groups that name one concept in each lake's encoding. A list is excused only if its literals exactly equal a union of declared groups, and each group needs one stored member. A declaration the measure's expression does not bear out is dropped at load. Groups are bound per ask from the loaded ontology, never kept across asks or Spaces. The demo measures `outbound_kg`, `outbound_value_myr` and `net_movement_kg` declare their encodings.
- The repair guard frees an OR conjunct only when every branch filters the missed column. Not probed yet: BETWEEN, `NOT IN (subquery)`, NOT over a parenthesised group, an unqualified column in a multi-table ON, LEFT JOIN ON.
- Tests: `tests/test_impossible_filter_zero_01.py` through `POST /v1/chat/ask`. Eight shapes refuse (16 cases) and serve as controls when the values are stored. Cutting the per-member probe fails 11, the group exemption 4, the OR guard 2, the load check 3, a process-global registry 3. Local: that file with `test_gen_path_climb02/03/05/07` and `test_no_word_rules_ast`, 113 passed; a wider set, 359 passed, 34 xfailed. A known cost: `net_movement_kg` asks back on a lake with no WRITE_OFF row.

## 2026-12-03 - F-TBD-118: the demo-pack door re-checks rule 16 and clause 1 before it stamps L1 (#900)

- **Fixed.** `demo_pack.maybe_pack_ask` checked grants and hostile SQL, then submitted the phrase's stored SQL and stamped `L1_GOVERNED_METRIC` with neither rule 16 nor the clause-1 value probe. On a lake with CHAR-padded keys it served a broken join under L1. No flag.
- **Added.** `demo_pack.pack_recheck_reason(sql, lake, grantable, dialect)` runs `demo_join_reason` and `missing_filter_value_reason` on the file `submit` executes on, before submit. A check that cannot finish refuses (`unverified_join:check_unavailable`). An unnamed file refuses `unverified_join:check_unavailable:engine_lake_not_named`. The file comes from the new shared `warehouse_identity.executed_lake`: the Executor's own file, else an existing `CORTEX_WAREHOUSE_DB` / `DMS_ORACLE_WAREHOUSE`, never `warehouse_path()`.
- **Deploy note.** A default install must set `CORTEX_WAREHOUSE_DB` for the pack to serve; `Start-DMSStack.ps1` already sets it. Not closed here: the generative and contract doors on the armed path with `DMS_ASK_ENGINE_LAKE` off. That is F-TBD-121.
- Tests: `tests/redteam/test_pack_door_recheck_01.py` through the red-team harness (`POST /v1/chat/ask`, Cortex and model stubbed, no network). D-062, D-063 and D-064 were `L1_GOVERNED_METRIC` with wrong figures on main `939ac5ef` and now abstain naming the broken link. A pack filter value gone is refused before submit. A clean seed still serves L1, CORRECT. P4 (D-065) stays a strict xfail until F-TBD-117. CI green at `8b7fd292`.

## 2026-12-03 - BRONZE-SPACE-NAME-01 (F-TBD-111): one file name in two Spaces keeps two tables (#877)

- **Fixed.** Bronze tables were named `bronze.<stem>` and claimed per file name only, so Space B uploading `customers.csv` after Space A replaced A's table. A's next ask or drill-through read B's rows under A's grant. `ingest_csv_bytes` now claims the name inside the canonical Space, keyed by `filename` or `filename#sheet`. A name another Space or file holds gets the `{stem[:31]}_{sha8}` name, and the receipt says `name 'x' already holds '...'; stored separately`. `batch_ingest` copies that note into the batch receipt. A Space re-uploading its own file still replaces its own table.
- **Changed.** For sheets, the registry `filename` (shown as `source` in the data map) reads `ledger.xlsx#Sheet1` instead of `ledger_Sheet1.csv`. Sheet rows written before this change keep their table through a legacy-owner rule. Part (b), the Library listing, is F-TBD-112 (#878).
- Tests: `tests/test_bronze_space_name_01.py`, 9 cases (KESTREL customers total 398, BANYAN 220). On main `1ebdbbfd`, 6 failed and 2 passed (A answered 220). At head `24530601`, 9 passed. The legacy-owner case failed at `3cd302a4`. Drill-through uses a fake Cortex. Neighbour suites: 177 passed at `3cd302a4`.

## 2026-12-03 - D-family red team: nine dirty-value wrong figures pinned as strict xfails (#899)

- **Tests.** `tests/redteam/test_redteam_findings.py` now pins nine D-family cases that serve a confident wrong figure on main `939ac5ef`: D-035, D-038, D-053, D-054, D-058, D-062, D-063, D-064, D-065. D-062 to D-065 serve under `L1_GOVERNED_METRIC`. Each xfail reason ends `[fixed by F-TBD-1xx ...]` from the new `FIXED_BY` map: F-TBD-117 (grouping), F-TBD-118 (pack door), F-TBD-120 (flag spellings).
- New empty tuples `VARIANT_GROUP_HOLDS` (117), `PACK_DOOR_HOLDS` (118) and `FLAG_SPELLING_HOLDS` (120). The fixing PR moves its ids in when they XPASS strict. D-032 gets a held guard (`JOIN_KEY_GUARDS`): ABSTAIN naming `unverified_join`, no values, never the short join's 4.
- Measured: 22 passed, 34 xfailed locally. The nine xfail as WRONG, not as harness errors. Tests only; no product code. Until A2 reruns the d family on each merge commit, the figures are claims.

## 2026-12-03 - F-TBD-110 PR1b: agreeing readings and a remembered pick probe the filter value (#891)

- **Fixed.** `askback_specific._serve_reading` built an `L2_VALIDATED` answer from probed rows without the filter-value probe. Two readings on a value the column does not store both return 0, agree, and were served at L2 ("The readings I considered all return this same result"). A remembered pick (`DMS_PICK_MEMORY`) whose value had left the lake replayed 0 at L2. Now `_serve_reading` runs `missing_filter_value_reason` on the turn's own lake and returns the `value_not_found` envelope, keeping the turn's assumptions. No flag.
- **Fixed.** The clicked-pick refusal text was hard-coded ("That reading did not pass the check"). A `value_not_found` refusal now names the column and its stored values. `repair_protected_sql` now resolves a renamed CTE column to its base column, so a writer's repair of `carrier AS courier` is no longer refused as `filter_dropped`.
- Tests: `tests/test_impossible_filter_zero_01.py`, 22 passed, through `POST /v1/chat/ask` and `/v1/chat/clarify/pick`. With the `_serve_reading` probe cut, the agree case and the remembered-pick case each serve at L2_VALIDATED. The floor door is PR2, not here.

## 2026-12-03 - F-TBD-110 IMPOSSIBLE-FILTER-ZERO-01: a string filter that matches no row is not served as a confident 0 (#884)

- **Fixed.** On the live VM two answers were served as confident zeros under `L2_VALIDATED`: R09 `UPPER(carrier)='DHL'` (stored `DHL MY`, true count 477) and R22 `destination_location_id ILIKE '%shah%alam%'` (true count 585). The inverse, `status <> 'Cancelled'` in the wrong case, excluded nothing and served an inflated total. No flag.
- **Added.** Clause 1, `stated_values.missing_filter_value_reason`: each top-level AND conjunct of WHERE, INNER-join ON and HAVING that compares one text column of a granted base relation to string literals is run alone as `SELECT 1 FROM <relation> WHERE <conjunct> LIMIT 1` on the read-only serving cursor. No row refuses as `value_not_found:<sentence>`, naming `relation.column` and up to 40 stored values (masked where personal). A probe that cannot finish refuses. A real 0 still serves. It runs at every `total_guard` call site: the generative door, the contract door, the held Yes, the card pick and the verified-query door. `value_not_found` joins `GAP_REASONS` and offers a reconfirm. The loop gets one repair that may change only the named column's filter.
- Redteam holds B-044, B-057, E-039 and E-077 XPASSed strict, so their markers came off (`FILTER_ZERO_HOLDS`). Two fixtures that planted a no-match string filter now use a numeric one.
- Tests: `tests/test_impossible_filter_zero_01.py`, 11 cases through `POST /v1/chat/ask`. With the clause returning None, 8 of 11 fail (R09 and R22 serve 0 at L2_VALIDATED). Regression set: 868 passed, 2 failed (the two VQ-01 cases, fixed in the second commit), 1 skipped, 19 xfailed. Open: held-Yes and VQ doors are wired but not route-tested here, and the contract door is not probed when no engine file is named.

## 2026-12-02 - F-TBD-104 N3: the AI floor gives an ungranted statement one named retry (#866)

- **Changed.** `DMS_AI_FLOOR` stays default off. At both floor seams (Insights and `DMS_AI_FLOOR_DIRECT`), the first ungranted refusal goes back to the writer once. The retry names the granted tables (up to 40) and tells it to say it cannot answer if the data is not in them (`CANNOT:` in DIRECT). A second ungranted refusal or a decline stops. File paths, PII and destructive statements still stop at once. DIRECT's uncapped re-ask is now the one retry.
- **Added.** Receipt fields `ai_floor.refused_sql` (ungranted names dropped), `ai_floor.retried`, `ai_floor.substitution`, and an `ai_floor: grant_retry=<0|1> refused=<n>[ substitution=1]` assumption.
- **Added.** Substitution guard. No retry when the question names the refused table's entity. A retried answer whose columns are named for a refused table's entity abstains as plain `ungranted`. A grant retry skips the self-consistency vote. A retry that answers a different question from granted data with no entity-named column is not caught mechanically.
- Tests: `tests/test_floor_grant_retry_01.py` (5, through `POST /v1/chat/ask`, stand-in OpenVault); all 5 fail against the floor before this change, and the substitution case serves "supplier=WH-D, late_shipments=1" with its guard removed. `test_ai_floor_01` now pins one named retry then abstain. 108 tests passed locally across the floor suites, with the same wall-clock sell_profile assertion failing in a slow combined run and passing alone. Main's out-of-grant sets (proof v1, 23 questions, plus v2) were not re-run here.

## 2026-12-02 - FIGURE-DRILL: paged figure drill-through behind `DMS_FIGURE_DRILL` (#852)

- **Added.** `DMS_FIGURE_DRILL`, default off, exact digit `1` only (`" 1 "` and `"1\n"` stay off). Off, `POST /v1/chat/drillthrough` is byte-identical to before, and `figure_drill` / `refusal_evidence` stay off the ask envelope even if Cortex sends them.
- On, the route pages `{token, figure_ref, offset, limit}` (limit capped at 100, offset at 100000), drops columns outside the grant, lists declared label columns (ID-LABEL-01) and mints an HMAC permalink bound to caller, Space, token and a 1-hour expiry. A client `filter` is refused `forged_filter` (`masked_column_filter` on a PII column). A permalink from another caller is 403 `space_mismatch`. Other refusals: `token_expired`, `token_invalid`, `hmac_unconfigured` (empty pepper).
- Builds against Cortex#533 (cortex-contract 1.13.0). The pin stays `cortex-contract>=1.2.0,<2` and the vendored OpenAPI is unchanged. Not done: the Cortex engine populating `figure_drill`, the pin bump, the UI, and a live drill-through.
- Tests: `tests/test_figure_drill_01.py` and `tests/test_features_read_01.py`, 20 passed offline against a fake Cortex. ruff and mypy clean. The 52-pack was not run (no model call).

## 2026-12-02 - F-TBD-104 check 2: the AI floor refuses a figure in an unasked currency (#838)

- **Fixed.** Asked for inventory value in USD, a model that wrote `SUM(quantity_kg * unit_cost_myr) AS value_usd` was served as ringgit labelled dollars. The floor's `_gate` now also runs `sql_currency.currency_mismatch_reason` after `validate_compiled_sql` and TOTAL-GUARD-01. A mismatch is a miss: the model is told why. If it never writes the asked currency the ask abstains with "I can't answer this in the currency you asked for: the figures are not certified in it and no conversion is certified. No figure was returned." `checks=` gains `currency`. `DMS_AI_FLOOR` stays default off.
- Tests: `tests/test_floor_currency_01.py` through `POST /v1/chat/ask`. USD asked: nothing submitted, ABSTAIN, empty rows and values, receipt `currency_mismatch`. MYR asked: served with the real total. The USD test fails with the check removed. The pinned checks lists in `test_ai_floor_01` and `test_sell_profile_01` were updated.

## 2026-12-02 - CREATE-DECK-ENGINE-01: a model designs the deck, DMS and the engine govern it (#690)

- **Added.** `DMS_CREATE_DECK_ENGINE`, default off. It turns on only for the exact digit 1 and only with `DECK_ENGINE_URL` set. Off, Create makes no engine call and files are byte-identical.
- On, a shown slides or doc draft becomes engine evidence (40 rows and 12 columns per table at most, secret-shaped tokens redacted, PII cells masked in the model copy). One OpenVault design turn names a role (`reason`, or `DMS_CREATE_OV_ROLE`), never a model or provider. Every figure must trace to the evidence. `POST /check` must report 0 fails. One repair turn, then the engine's no-model layout ships and the view says why (`deck.source`, `deck.replaced_because`). `POST /render` returns a strict zip. An engine refusal, an unreachable engine, or an edited draft falls back to `render_artifact`. Runbook: `docs/CREATE_DECK_ENGINE.md`.
- Tests: `tests/test_create_deck_engine_01.py` (18). Local: `pytest -k "create or invariant"` 234 passed, 5 errors (Postgres fixtures, no database on the laptop). `scripts/create_deck_engine_e2e.py` against a real engine on fictional data: the designed deck ships at score 100, the invented one is sent back once and the engine layout ships.
- Live check not run (needs an operator `ov_` key). Known gaps: `create_generator._NUM` misses figures glued to Chinese text, the draft turn sends no `max_tokens`, the built-in renderer has no CJK font, and evidence carries no `result_id`. Did not route through prd-agent.

## 2026-12-02 - LIBRARY-WH-LAKE-01 (F-TBD-112): the warehouse listing and preview show the Space's own lake (#878)

- **Fixed.** `list_warehouse_tables` and `preview_warehouse_table` read the DMS fixture through `warehouse_path()` while a demo Space's answers come from `ask_lake_default()`. On a two-file host the Library showed the 7-row fixture as Finance's warehouse. Any Space that was not a DR-0002 seed also listed `COMPANY_SCOPED` tables (`locations`, `inventory`) that its ask never grants.
- **Changed.** With no explicit path, the listing, tree, data-map and preview read `ask_lake_default()`. A file other than the DMS file is opened read-only with `connect_serving` and never seeded. A table the file lacks is left out, not counted 0. A table dropped before its preview gives 404, not 500. A non-seeded Space lists only demo tables its own grant names, with the flag off too. The flag-off file read for seeded Spaces is unchanged. `list_promote_targets` is untouched.
- Tests: `tests/test_library_wh_lake_01.py`, two files through the routes. At `90f37dfc`, Finance with `DMS_ASK_ENGINE_LAKE=1` listed the fixture counts and a customer Space listed `locations` and `inventory`; both fail there and pass here (Finance shows `{locations: 2, inventory: 3}`, the customer Space shows `[]` and `/warehouse/locations/preview` is 403 `warehouse_not_in_space`). Existing library and warehouse suites: 30 passed with the new file.

## 2026-12-02 - ASKBACK-CARDS deadline test: the readings call is bounded on the deadline the stub noted (#847)

- **Tests.** `test_with_time_left_the_readings_call_fits_inside_the_ask_deadline` (from #810) compared the readings call against a clock read before the request, which ran up to 0.36 s earlier than the deadline the stub noted, so it failed under load while the call ended 1 s before the real deadline. It now bounds the call on `cortex.ask_deadline - 1.0`. Same property, no flake.
- Product code unchanged. Measured: `tests/test_askback_cards_01.py -k "deadline or time"`, 4 passed locally.

## 2026-12-02 - UX-LIVE-PROGRESS-01: never a silent wait on Ask or Create (#830)

- **Added.** While an Ask or Create run is in flight the UI shows a live step ladder with `ask-breath` and elapsed seconds. `AskStages` seeds "Understanding your question" at submit even when SSE has sent nothing. `useAskStages` no longer turns streaming off on a 404, a flag-off `{enabled:false}` frame or an EventSource error. Chat no longer falls back to a lone "Thinking..." line. Create surface, Create app and Create docs seed the same ladder. Create surface polls `GET /v1/studio/create/sessions/{id}/progress` (#833); a 404 or empty tick keeps the seed. Reduced motion is honoured.
- UI only. No `/v1/chat/ask`, SQL, badge or envelope change. This PR does not add `GET /v1/studio/create/live/{token}`, token minting, `note_poll` or `create_progress.py`.
- Tests: vitest AskStages 8 passed and ResultView 12 passed; Playwright `apps/ui/e2e/live-progress.spec.ts` 5 passed (now in the CI list); `tests/test_ux_live_progress_01.py` 2 passed with `--noconftest`. #833 was unmerged, so live Create ticks land when it is on main. Not PASS.

## 2026-12-02 - F-TBD-109: docs say the CCA proposer no longer reads `ANTHROPIC_API_KEY` (#865)

- **Docs.** One line in `docs/DEPLOY.md` (Keys and OpenVault) said `DMS_CCA_PROPOSER` still reads `ANTHROPIC_API_KEY`. EGRESS-GATE-01 (#757) removed the `anthropic` recogniser. `proposer.py` lists it in `REMOVED` and `get_proposer` raises `ProposerUnavailable` for it. `git grep ANTHROPIC_API_KEY -- packages apps` finds only the comment that records the removal. The remaining env-key path, `DMS_CREATE_GENERATOR=cursor_api` (`CURSOR_API_KEY`), is kept in the sentence; `DMS_HARNESS_SEC=1` refuses it.
- Docs only. Checked on main `1ebdbbfd`. Not measured.

## 2026-12-02 - F-TBD-104 check 1: the AI floor runs TOTAL-GUARD-01 before submit (#836)

- **Fixed.** The floor checked grant, read-only and explain, then ran whatever the model wrote. On the demo inventory, `SELECT SUM(w) FROM (SELECT SUM(quantity_kg) OVER () AS w FROM inventory)` served N times the real stock. `run_floor` now gates every statement through one `_gate`: `validate_compiled_sql`, then `total_guard.repeated_input_reason`. That covers the first write, the repair, the self-consistency vote and the learned-memory rerun. A refusal is a miss: the model gets the reason and may repair. Three misses abstain with no figure. `checks=` on the receipt gains `total_guard`. `DMS_AI_FLOOR` stays default off.
- Tests: `tests/test_floor_total_guard_01.py` through `POST /v1/chat/ask` with `assert_envelope_valid`. Fanned SUM then clean SUM: only the clean SQL is submitted and the rows and text carry the real total. Fanned SUM only: ABSTAIN, empty values and rows, `repeated_input` on the receipt. Both fail with the guard removed. `test_ai_floor_01` and `test_sell_profile_01` now expect `total_guard`.
- Measured locally: the new test passes 2/2; the floor suites pass except one wall-clock sell_profile assertion that failed in a slow combined run and passed alone.

## 2026-12-02 - F-TBD-108: a route-level test drives the real Space-catalog read for the handoff ask-back (#850)

- **Tests.** `tests/test_handoff_catalog_route_01.py` drives `POST /v1/chat/ask` with `DMS_SPACE_CATALOG=1`, `DMS_ONTO_FROM_DATA=1`, `DMS_ONTO_SPACE_SCOPE=1` and a Cortex stub that hands off. The onto_data store, `approve_version`, `load_space_catalog_ontology`, `session_space_catalog` and `handoff_reason` run unstubbed. It asserts ABSTAIN, no rows, `abstain_reason == "space_catalog"`, text naming `order_total`, no "no approved measure", `suggestions == ["order_total"]`, and that a second Space's measure never appears.
- Why: reports of "This Space has no approved measure" on Spaces with approved items duplicated F-TBD-92 (#792, fixed), but no test drove the real read through the route. Test only; no product, flag or invariant change.
- Measured: with #792's two hunks reverted on a scratch copy, three of four cases fail (the database-landing cases and the derived-catalog case with one view off) with the old "no approved measure" text. All pass on main. No model call.

## 2026-12-02 - ASKBACK-CARD-LAKE-01 (F-TBD-106, P0): a clicked card serves the ask's file, never the DMS fixture (#848)

- **Fixed.** `offer_reconfirm` built cards and choices on `self._warehouse or warehouse_path()`, the 7-row fixture, while the ask read `ask_lake_default()`. On the live VM at `4637a174`, clicking card 1 on Q24 served PACKAGING 4,300 kg under `L2_VALIDATED`; the truth on the serving file is ELECTRONICS 164,273. `Executor._ask_lake()` now gives cards and choices the ask's file for the schema prompt, the probes, the stored entry and the pick. No `warehouse_path()` fallback is left in those paths.
- **Added.** A guard at the pick. `_run_specific_reading` resolves the file again. A stored entry with no file, or a different one, abstains `reading_lake_changed` with no rows, values or SQL, so a card stored before the deploy shows no figure and no green badge. The card stays clickable. `reasonCopy.ts` has plain copy for it.
- **Tests.** `tests/test_askback_card_lake_01.py` through `POST /v1/chat/ask` and `POST /v1/chat/clarify/pick`. On main `7c10d9a3` the card pick served 4300.0 at L2_VALIDATED. On this head it serves the ELECTRONICS row equal to a rerun of `sql_used`. New invariant `tests/invariants/test_served_rows_reproduce.py` (INVARIANT-CHANGE in the commit body) with an AST guard against `<x> or warehouse_path()` in the card, choice and pick code.
- Local: `tests/test_askback_*.py`, `test_ux_plain_01` and the invariant, 67 passed and 1 failed (the #810 deadline timing test, fixed in #847). After deploy, the proof harness should recheck all 17 clicked cards.

## 2026-12-02 - UX-STATE-STEADY-01: scope chip, lists and Library stop flickering (#829)

- **Fixed.** The scope chip said "0 sources" before the count arrived, Library blanked to Loading on refetch, and a later Space fetch could insert a row the user did not create. `scopeChipLabel` prints `… sources` while the count is null, and AppContext keeps the last `/library/sources` count per Space. `AsyncBoundary` has `keepLast`, and `useAsync` keeps the last payload on reload and across a remount. Library keeps the last tree and shows "Refreshing…" over it. A failed refetch is the error with Try again, and the old rows are not painted under the banner. `applyFetchedSpaces` updates rows already shown and never inserts or reorders. `addSpace` still appends, and Refresh list is the explicit replace.
- UI only. No serving, SQL, badge or contract change. No new flag.
- Tests: vitest 41 passed; Playwright 10 passed (`apps/ui/e2e/state-steady.spec.ts` with empty-guide); `npx tsc --noEmit` clean. Not PASS.

## 2026-12-02 - Studio image: a non-root static image for the Studio SPA (#824)

- **Added.** `apps/ui` builds into a static image served by nginx as non-root (uid 101) on port 8080, for studio.netie.ai on a NAS behind a Cloudflare Tunnel. `DMS_API_BASE` is the only runtime value written into `env.js` (a path such as `/api`, or an absolute URL only when it is the page's own origin); unset, the browser calls same-origin `/api`. Other `DMS_*` flags, tokens and keys are not written. nginx sends `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options` and a Content-Security-Policy on every location. The healthcheck requests `/` and looks for `name="dms-shell"`; it does not call the API.
- **Added.** `.github/workflows/ui-image.yml` (PRs build with `contents: read` and do not push; a push to `main` has a separate `push` job with `packages: write`; base images digest-pinned, actions pinned to SHAs) and `.github/workflows/gitleaks.yml` (scans only the new commit range, no allowlist).
- Measured locally on image `dms-studio` (nginx 1.27.5): `/`, `/studio`, `/library` and `/spaces` returned 200 with zero CSP violations; a hostile `DMS_API_BASE` was escaped; Docker health reached `healthy`; vitest (`publicEnv`, `session`, `sourcePanel`), `tsc --noEmit` and `test_bank04_tls_appliance.py::test_docker_build_context_leaves_secrets_out_and_keeps_what_the_api_image_copies` passed. The full pytest suite was not run.
- Known: authenticated or keyed calls may fail on the NAS (OpenVault loopback limitation, not fixed here). The SPA status poll still calls `/api/health`. A full-history gitleaks scan still finds 36 historical hits, left for Security Agent triage.

## 2026-12-02 - C7: an engine abstain after L2 execute maps to ABSTAIN on the customer envelope (#823)

- **Tests.** One test added to `tests/test_ask_mapping.py`: an engine `needs_clarification` abstain after SQL has executed, with the stated figure present in the rows, maps to `ABSTAIN` on the customer envelope, not `L2_VALIDATED`. The reason is `plausibility` (`audit_receipt.unsure.why` and `unsure.status`) and the route stays `needs_clarification`. The fixture answer is `Revenue was 100.00.` with `sql_used` `SELECT SUM(x) FROM t`.
- Revived from the laptop backup `c7-plausibility-abstain`, cherry-picked with `-x`. No source, CI or gate change. `DMS_L2_ENABLED` not set. Measured: `pytest tests/test_ask_mapping.py`, 15 passed, on main `4637a17` plus the branch.

## 2026-12-02 - ABLATE-ZERO-ARMS-01: ablate arms can set a flag to 0, and fde can run named companies (#832)

- **Added.** `ablate.py` arm tokens may be `DMS_NAME=0`, alone or inside a profile (`DMS_AI_FIRST+DMS_RULES_LEGACY=0`). Before, an arm only set names to `1`, so a `DMS_RULES_LEGACY` arm silently ran the default (on unless the digit 0) and the flip could not be measured. Only `=0` is accepted; `=1` is the bare name and any other value is refused before the run. The artifact directory differs from the `=1` arm's. `DMS_AI_FIRST=0` does not pass `--keep-ai-first`.
- **Added.** `--companies` (fde only) narrows the FDE pack and its eval-exclusion check to the named companies and passes `--companies` to `foreign_armed.py`. An unknown company, or `--companies` without `fde`, refuses before any ask.
- Scripts and tests only. Nothing in serving, flag defaults or routes changes.
- Tests: `pytest tests/test_ablate.py`, 24 passed. New: the zero arm, the 37-question hr and retail pack, and the refusal of non-flag names.

## 2026-12-02 - F-TBD-105 DEEPSEEK-ARM: DeepSeek routing plan marked superseded, P-DMS-15 gets its unlock condition (#837)

- **Docs.** `DMS_PRICING_AND_TIMELINE.md` section 3 presented a DeepSeek routing tier and a budget SQL writer as the plan. A one-line note says it is superseded by the 2026-08-22 DeepSeek exclusion and F-TBD-104 N2, and points to F-TBD-105. The price table stays for the S1 measurement arm.
- `PARKING_LOT.md` P-DMS-15 gets the unlock condition the file law requires: for measurement, the F-TBD-105 S1 DeepSeek arm report on #638; for any serving use, the founder's F-TBD-105 S3 words.
- Docs only, 4 lines added, nothing removed. No code or protected path. Not measured.

## 2026-12-02 - F-TBD-105 DEEPSEEK-ARM: `verify_l2_vs_l1` rotate hints default to auto only (#835)

- **Fixed.** `scripts/verify_l2_vs_l1.py` `DEFAULT_MODELS` only feeds printed rotate hints; the script calls no model and sends no data. The hints told an operator to pin `deepseek/deepseek-chat` (excluded since 2026-08-22), `llama-3.3-70b-versatile` (shut down on Groq), `qwen/qwen-2.5-72b-instruct` and `mistral-small-latest` (not allowed pins). Through OpenVault an off-catalog pin is refused or swapped, so a hint mislabelled the run. `DEFAULT_MODELS = ["auto"]`. `--models` still rotates on purpose.
- `L0_L1_CASES` and `L2_CASES` are byte-identical to main (AST source segment), because `scripts/cca_engagement.py:272` parses them. `git grep -n -i deepseek scripts/verify_l2_vs_l1.py` is empty.
- Tests: `tests/test_cca_engagement.py`, 11 passed locally.

## 2026-12-02 - HANDOFF-REASON-01 (#654, F-TBD-104 item 3): a handoff ask-back names its code, not unspecified (#831)

- **Fixed.** The Space-catalog handoff reconfirm (`handoff_reconfirm`) led its text with `no_declared_measure.`, `insights_no_sql.`, `generated_sql_not_served.` or `space_catalog.` but never passed the code as `abstain_reason`, so the reason fell through to `unspecified` (15 in one A2 FDE arm at `e0d9df22`; 8 hr plus 4 retail in another). It now passes `named_reason=handoff_code(catalog, generate_miss)`. Only under `DMS_SPACE_CATALOG=1`, as before. No new flag.
- **Added.** `reasonCopy.ts` has plain copy for `insights_no_sql`, `generated_sql_not_served` and `space_catalog`.
- Tests: `tests/test_handoff_reason_01.py`, all four causes through `POST /v1/chat/ask` with `assert_envelope_valid`: `abstain_reason == <code>`, text leads with the code, no rows or values, the true figure absent. All 4 fail on the old code with `abstain_reason` None. With `test_insights_no_sql_01`, `test_space_catalog_01` and `test_ux_plain_01`: 25 passed locally.
- Not fixed here: "This Space has no approved measure" on Spaces with 26 and 61 approved items is a catalog-read problem, routed to A2/B.

## 2026-12-02 - UX-EMPTY-GUIDE-01: empty Ontology, Amend, Audit and Runs say what to do first (#828)

- **Changed.** After a successful empty load, Ontology says to ingest a source in Studio so a steward can confirm the draft (links to `/studio`, or `/spaces` for `space_required`). Amend says "No proposals yet. Type a correction above and Propose it." Audit links only to `/studio`, with no `/amend` link. Runs links its ingest first step to `/studio`. Empty Insights pins add how to pin. A failed load is not the empty sentence: a 5xx on Amend is "Could not load proposals" with Try again, and `store_unreadable` or a fetch error on Ontology shows no ingest line.
- No new rules. No `/ask` or contract change.
- Tests: vitest (Ontology, Amend, Audit, Runs, Insights P0, ontologyRead, LibraryErrors) and Playwright `apps/ui/e2e/empty-guide.spec.ts`. Stub 52 was not run (no ask-path change).

## 2026-12-02 - ID-LABEL-01 (F-TBD-100): a grouped answer names the declared label it left out (#818)

- **Fixed.** "For each warehouse" was served with `warehouse_id` only (1 -> 8, 2 -> 4). The counts were right but the answer could not be read.
- **Added.** An approved object item may carry an optional `label`, one plain column name, loaded into `ObjectType.label`. It is never inferred. A label that is not one identifier is ignored, and old ontologies load unchanged. After a generated answer is served, `id_label.attach_label_note` reads the served SQL. If it groups by the labelled object's own single-column key, or by the single from-column of a declared link to a labelled object, and the label is neither projected nor returned, the text gains one sentence ("district_id is shown without its label bronze.public_districts.name"), an `id_label_missing: <key> -> <relation>.<label>` assumption is added, and the first suggestion asks again with names. Rows, figure and badge are untouched. No wire change to Cortex.
- Tests: `tests/test_id_label_01.py`, 3 passed through `POST /v1/chat/ask` with `assert_envelope_valid` (the rt08 shape gets the note, SQL returning `d.name` gets none, no declared label is unchanged). With the executor hook reverted, the rt08 text has no label. 1201 passed, 3 skipped, 20 xfailed across the touching test files; one failure caught a `"duckdb"` literal, now `SERVING_DIALECT`.
- Follow-ups not built: putting the label in the schema context (`DMS_SCHEMA_CONTEXT`) so the model selects it, and the drafter proposing labels.

## 2026-12-02 - F111: model-written SQL with invented weights must not earn a confident badge (strict xfail) (#822)

- **Tests.** New `tests/test_locked_measure_not_bypassed.py` (+195 lines). A control test shows the certified formula returns the gold order. A strict-xfail test pins that model-written SQL with invented weights must not earn a confident badge (F111, `generative_ask.py`).
- Revived from the laptop backup branch `test/f111-locked-measure-red`, cherry-picked with `-x`. No source, CI or gate change.
- Measured on main `4637a17` plus the branch: 1 passed, 1 xfailed. The strict xfail still fails as expected, so the F111 bug is still reproducible on main.

## 2026-12-02 - SUBMIT-422-01 (#647): a Cortex refusal sent as 422 raises UnexpectedStatus (#802)

- **Fixed.** The generated `submit` parser read every 422 as FastAPI's `HTTPValidationError`. Cortex's named refusal is `{"detail": {"code", "message"}}`, so a 422 with that body raised a bare `ValueError` and lost the status and the code, while a 403 raised `UnexpectedStatus(403, body)`. `CortexClient.submit` now sends the generated request itself, and a 422 whose `detail` is an object with a string `code` raises `UnexpectedStatus(422, body)`. Every other response, including FastAPI validation 422s, goes through the generated `_build_response` unchanged. `generated/` is not edited.
- This is step (a) of the 403 -> 422 change. The Cortex status mapping follows once this is deployed on the VM. Independent of #799 (SUBMIT-STATUS-01).
- Tests: `tests/test_submit_422_01.py`, 5 passed (refusal 422 and 403 each raise with status and body intact; the generated path alone on the same 422 raises a non-`UnexpectedStatus` error, the before; a validation 422 and a 200 are unchanged). Every test file that builds a real `CortexClient`, 759 passed; `test_grade52_armed.py`, 10 passed after commit. 52-pack, flags off: before ai=0 rule=43, after ai=0 rule=43. ruff and mypy clean on `client.py`.

## 2026-12-02 - NL-67a: floor prompts mark a stable prefix for Anthropic cache

- **Changed.** Direct floor (`ai_floor_direct._prompt`): system is the rules block then a `DATABASE (<dialect>)` schema block with `cache_control: {"type": "ephemeral"}` on the schema block. `Today is <date>`, the question, and earlier attempts sit in the user turn after that breakpoint. No top-level `cache_control`.
- AI floor catalog (`ai_floor._catalog`): role + schema + ontology + tools is the first user content part, marked ephemeral. Examples, question, and tool_result follow. The hidden `floor_cache` key is gone. `sql_vote_messages` is stripped before the Insights POST (InsightsAskIn has no parts or system field). Sell-profile `ov_messages` sends those parts through the existing `ov_chat.post_chat`. A catalog without parts keeps today's two-string body.
- Tests: `tests/test_floor_cache_layout_01.py`. Bake-off `evals/heldout` is not on main (#834); shop pack is under the 512-token minimum. Live OpenVault two-call check is OpenVault PR 1, not this repo. Not PASS.
## 2026-12-02 - AUD-03: a recorded run binds its bytes and stays out of the leak scan

- **Why.** The manifest hash stayed valid if the raw output was replaced and SHA256SUMS rewritten. `--git-sha` could stamp a sha that was not HEAD. A run directory could be a symlink into runtime code, and a raw file the leak gate loads as a pack could be written under `results/`.
- **What.** `record_result.py` stores each raw sha256 in the manifest, reads the git sha only from `git rev-parse HEAD`, and refuses an output path that is not a real directory under `results/` or a file the leak gate would load. `report_citation_gate.py` rejects a citation whose tree does not verify. The leak ceiling and the phrase allowlist are unchanged.
- **Tests.** `tests/test_record_result.py`. Each check failed before the fix.

## 2026-12-02 - AUD-02 / AUD-03: eval leak gate and result provenance

- **Why.** The 52 pack is memorised in runtime code. An accuracy number with no recorded run cannot be checked.
- **What.** `scripts/verify/eval_leak_gate.py` fails on a new eval question, gold SQL, or answer in runtime code (normalised text, or word 4-gram overlap at or above 0.8), and on any growth of the phrase-match allowlist. Today's hits are the allowlist, which only shrinks. The 52 pack manifest is `leaked: true`, so it is not an accuracy number. `scripts/verify/record_result.py` writes a run's raw output, manifest, and SHA256SUMS. `scripts/verify/report_citation_gate.py` fails when `docs/reports` cites a number without that manifest hash. The citation baseline only shrinks.
- **Tests.** Planted exact, fuzzy, and low-overlap fixtures. `tests/test_eval_leak_gate.py`, `tests/test_record_result.py`. No serving flag.

## 2026-12-02 - F-TBD-89: a source grep shows the output budget is the caller parameter JSON_REPLY_BUDGET, and no provider or model name is chosen

## 2026-12-02 - NL61-ASKBACK-CHOICES: an unchecked ask-back offers model choices

- **Added.** `DMS_ASKBACK_CHOICES` default off. Only the exact digit 1 turns it on. A padded or word value stays off. Off, `offer_reconfirm` returns before the new module is imported, and the SQL-writer question is the same string.
- On, an ask-back that has no card yet is one OpenVault call (role `reason`, tool `offer_choices`, `tool_choice` auto, a strict JSON schema). The model sees the granted schema, the ontology, verified examples, and the earlier attempt, with the question last. It returns 2 to 4 choices:
  - `reading`: the column or metric, plus one SELECT. A pick runs that stored SELECT. The model is not called again and the ask is not recomputed.
  - `connect`: the granted schema has nothing that can answer, so the choice asks to add a connector or upload data.
  - `define`: a business constant is not in the schema or the definitions, so the choice asks for the number or the definition.
  - A connect or define pick returns the stored sentence and the plan id. It does not call the model.
- The three blanket gates stay gates. Each can change which rows count, so they are not loosened. `JoinChecker.check` still refuses a set operation (`space_ontology.py` 1485-1486), a CTE over a join (1487-1488), and a filter in a LEFT JOIN ON (1524). Those codes are the earlier attempt the model reads. This module does not branch on them. A closed refusal (PII, a destructive statement) stays closed. A model failure, or fewer than two probed choices, leaves the original envelope.
- **Output contract.** On the same flag, the SQL writer is told to reply with `sql` and `output_columns`, and the SELECT list is exactly that list (a name column when the question asks for a name and the schema also has an id). A declared list the SELECT does not match is a repair reason. Nothing strips a column after the fact.
- Studio renders a choice (kind `reading`, `connect`, or `define`) as a button that names the column and shows a CSS progress track. Plain clarify cards stay 1 to 3 readings and have no track. Reduced motion stops the track.
- Tests: `tests/test_askback_choices_01.py` (the pytest shard, no skip) and `apps/ui/src/components/studio/clarifyCards.test.tsx`.
- A stored or offered SELECT is join-checked with the Space ontology, so a set operation, a CTE over a join, a LEFT JOIN filter, and a join with no declared link are not served. A choice is bound to the SSO principal, else the session, else the Space. A pick from another owner is the same 404 as an unknown id, and the plan is not consumed.
- **Not measured.** Stub 52 was not re-run on the first commit. The 37-question armed pack was not re-run on this machine: OpenVault is not here. The recorded run this replaces, #638 at `6762eead`, was 3 correct, 6 WRONG, 28 ask-backs, and 13 of those 28 were the three gates above (8 CTE, 4 LEFT JOIN filter, 1 set operation). Not PASS.

## 2026-12-02 - ONTO-ALIAS-MODEL-01: grain aliases come from the draft (`DMS_ONTO_MODEL_ALIASES`)

- `DMS_ONTO_MODEL_ALIASES` defaults off and turns on only for the exact digit 1. On, grain aliases are the names in the ontology draft plus the `main_` / `public_` landing-prefix strip. Off, the English singular rule stays, including `status` -> `statu`.

## 2026-12-02 - SILENT-CAPS-01 answer side (F-TBD-69, F-TBD-70): a cut-off landing is never answered as whole, and as_of is the pull time (#770)

- **Fixed.**
- F-TBD-69: `db_connector` lands at most `max_rows` and records `truncated`, but the answer ignored it, so a total over 3 of 4 landed rows was served as `L2_VALIDATED` (300.75 where the real total is 310.75). `build_answer_envelope` now reads the registry for the cited sources and the `bronze.*` tables the SQL reads. Over a truncated table it abstains, naming the table, for a total, count, GROUP BY, DISTINCT, window, ORDER BY + LIMIT, unfiltered read or unreadable SQL. A key-filtered row read is served with a caveat and a badge capped at L2. The landed row count goes in `assumptions`, not the text.
- F-TBD-70: `as_of` is the oldest `extracted_at` among the cited sources and bronze tables read, never newer than the caller's `as_of`.
- Tests: `tests/test_connect_truth_01.py` through `/v1/studio/sources/sql` then `/v1/chat/ask` with `assert_envelope_valid`; 14 pass, three red on main. Refs #762, #178.

## 2026-12-02 - CI-SHARD-BALANCE-01: pytest runs in four shards balanced by measured duration (#803)

- **CI.**
- Shard 3 of 3 hit the job timeout. `scripts/ci_pytest_balance.py` assigns test files to shards by recorded duration (longest first), keeping pytest's order inside a shard; a file with no recorded duration gets the median. `scripts/ci_test_durations.json` holds the durations from run 46812602155. `ci_pytest_shard.sh` pipes into the balancer, and `ci.yml` runs 4 shards and `verify 4`, so no file is skipped or run twice.
- Tests: `tests/test_ci_shard_balance_01.py`. F-TBD-98.

## 2026-12-02 - DEMO-JOIN-RULE-01 follow-up: a replayed verified query on a demo Space meets the demo join rule (#798)

- **Fixed.**
- `verified_queries.replay_join_reason` sent a demo Space down the ontology join check. A demo Space has no ontology, so the rule-16 check there is `demo_join_reason`; replay now calls it with the lake and the grantable tables.
- Tests: `tests/test_vq_replay_demo_join_01.py`. Refs #520 CONNECT-ASK-03.

## 2026-12-02 - STALL-BOUND-01 (F-TBD-97): the BANK-02 stall tests time each adversarial family against a same-length control (#795)

- **Tests.**
- The two BANK-02 stall tests flaked on slow runners: the GIL makes a benign ask wait for the adversarial ask's CPU time, so a fixed bound measured the runner, not a stall. Both tests now warm up and time a same-length benign control on the same stack. They assert the adversarial ask stays under 3.0 s and within 3x the control plus 0.5 s, and that every audit-export row keeps its SQL and question. The PRD ruling is recorded as F-TBD-97.
- File: `tests/test_bank_02_audit_export.py`. Supersedes #794.

## 2026-12-02 - F-TBD-92: Cortex's Space catalog holds the approved draft (#792)

- **Fixed.**
- With `DMS_SPACE_CATALOG` on, the catalog built at bind read only derived source catalogs and approved links, never `Ontology.from_store`, so a database landing sent Cortex an empty catalog and hr16 replied "This Space has no approved measure" with 28 items approved. `load_space_catalog_ontology` now reads what `live_ask` reads, binding the Space first; `space_catalog_after_ask` does the same when the ask had none. With `DMS_ONTO_FROM_DATA` off, nothing changes.
- Tests: `test_space_catalog_approved_01` asserts the wire catalog, the envelope text, and that another Space's measure appears in neither. Lane B, under #178.

## 2026-12-02 - F-TBD-93: the drafter proposes grain aliases, so plans find objects by name (#793)

- **Fixed.**
- rt11 failed `unknown_object: cannot group by unknown object 'product'`: the drafter stored objects under the landed table name and proposed no `grain` items. `onto_propose._alias_items` now proposes grain items for each kept object (its label, the table stem without the `main_`/`public_` prefix, and the stem's singular) for the steward to confirm with the draft. A name two objects claim is dropped as `ambiguous_alias`.
- Tests: `test_onto_alias_01` (nothing resolves before the confirm; after it, rows `{Widget: 170, Gadget: 50}`). Refs #541, #281.

## 2026-12-02 - ONTO-DRAFT-CAP-01 (F-TBD-89): send an output budget; the drafter drafts a cut-off reply in parts (#787)

- **Fixed.**
- With no `max_tokens`, OpenVault bounds the call to its 1024 default, which cut the hr ontology draft (`output_invalid`) and judge replies. `dms_core.ov_chat.output_budget(n)` sets `max_tokens` on any body that names none (a body's own value wins; clamped 1..32000), for both `post_chat` and the ao_vendor path.
- The drafter asks for 8192. If a reply still does not parse, the tables are halved and drafted in parts down to one table; each part sees the others by name, so cross-part links survive, and a table that never drafts is listed in `dropped` as `draft_output_invalid`. `onto_gap` and `fde_advisor` ask for 2048, `estate_catalog` for 8192.
- Tests: `test_onto_draft_split_01` (through `POST /v1/chat/ask` after a confirm), `test_ov_output_budget_01`.

## 2026-12-02 - ONTO-JOURNEY-01: a fresh database reaches a first answer with one confirm (#782)

- **Tests.**
- One public-route journey: `POST /v1/studio/sources/sql` with `DMS_AUTO_ONTO=1` drafts (proposed, not served); the two-table ask abstains before the confirm; one approve; then `POST /v1/chat/ask` returns rows `{North: 150, South: 100}` with `assert_envelope_valid`. Production auto-draft needs `DMS_ONTO_PG=1`. Connect-v2 sources are not covered. Refs #282, #283, #541.

## 2026-12-02 - ONTO-AUTODRAFT-01 inclusion hints: measured link candidates reach the drafting model (#781)

- **Added (flag `DMS_ONTO_PROPOSE_HINTS`, off).**
- The drafter's context carries `link_candidates` measured by #731 (names and counts only, no values). The model still proposes and `_check_link` re-measures every link. Provenance records `prompt: onto-propose-02/v2-hints`. Off, the wire is the v1 prompt byte for byte.
- Tests: `tests/test_onto_propose_hints_01.py`.

## 2026-12-02 - F-TBD-76: a database's tables are not one workbook's sheets (#776)

- **Fixed.**
- `envelope._sheet_siblings` read the `main_`/`public_` landing prefix as one workbook with two sheets, so the F32 scope-conflict guard abstained on a confirmed database join. Where the ingest registry knows a label, it decides: a `source_kind='sql'` table is never a sheet, and labels from different uploaded files are not one workbook. Unknown labels keep the name-shape rule.
- Tests: `tests/test_f32_sql_source_siblings_01.py`; #773's strict xfail now passes. Refs #647, #541.

## 2026-12-01 - F-TBD-74 pinned: a database landing drafts and confirms in one call (#773)

- **Tests.**
- `test_a_database_landing_is_drafted_and_confirmed_in_one_call` passes. `test_the_confirmed_database_space_answers_a_join` was added as a strict xfail for F-TBD-74 and was flipped to pass by #776. Refs #282, #283, #541, #647.

## 2026-12-01 - PROFILE-CARD-01 fix: a system sample that reads no row is redone as a seeded reservoir (#765)

- **Fixed.**
- A `USING SAMPLE x PERCENT (system)` read keeps or drops whole 2048-row vectors, so it could read no row (about 7% in the test), which flaked other lanes' CI. `profile_card._read_stats` redoes an empty sample as `reservoir(PROFILE_SAMPLE_ROWS ROWS) REPEATABLE (7)` under its own scan budget. The card gains `sample_method`.
- Test: `test_a_sample_that_reads_no_row_is_redone_as_a_fixed_reservoir`. Refs #647, #741.

## 2026-12-02 - FDE-ONBOARD-ITEMS-01: the onboard arm keeps what it approved

- **Why.** Arm (c) at 328cdfa4 refused hr09 with `unknown_measure: no measure named 'expired_last_month'`, and lane B asked which measures the hr draft had. Nobody could say: the run approves into the in-memory ontology store, which dies with the process, and `grade52.json` kept only counts per kind.
- **What.** `foreign_armed.onboard_spaces` adds `items` (each approved item's `kind` and `payload`) and `dropped_items` (what the checks dropped, as returned) to `onboard.companies.<co>` in `grade52.json`. No new flag, no new call: both come from the propose reply the run already reads.
- **Tests (local, Windows).** `test_foreign_armed.py`: 14 passed; the onboard test asserts the items and dropped items per company. ruff is clean. Live: the scripts ran as an overlay in A2's arm (c) runs on 2026-12-02 at 109bab5b, 18d15fc1 and 6762eead. The hr item list showed lane B the draft had no hires measure, so hr09's 'expired_last_month' came from Cortex, not the draft (#638).

## 2026-12-02 - SCALE-13: nightly scale gate at 1M rows (governed path)

- **CI.** `.github/workflows/scale-nightly.yml` runs `scripts/verify/scale_nightly_gate.py` on a cron and `workflow_dispatch` with `DMS_SCALE_LAKE=1`, fails on WRONG, governed p95 above 1 s at 5 callers, or peak RSS above 1 GiB (env thresholds), and uploads `scale_nightly.json`.

## 2026-12-02 - FDE-ONBOARD-ARM-01: an armed FDE arm on AI-drafted, steward-confirmed (simulated) Spaces

- **Why.** The armed FDE runner landed each company and asked straight away, with no ontology. The flow we sell is land, then the AI drafts the ontology, then a steward confirms, then ask. At e0d9df22 the profile arm answered 0 of the first 72 FDE questions on Spaces with no ontology.
- **What.** `foreign_armed.py`: when the arm sets `DMS_ONTO_PROPOSE_AI=1` and `DMS_ONTO_CONFIRM=1`, it runs these steps on each Space before the first question:
  1. `POST /v1/ontology/data/propose`, the route `scripts/fde/onboard.py` drives;
  2. `POST /v1/ontology/data/versions/{id}/approve`: the version is approved exactly as drafted, with no edits.
  The run refuses (exit 2) if `DMS_ONTO_FROM_DATA` is off, because no confirmed item would be served. `grade52.json` gets `onboard: {label: "AI-draft, steward-confirmed (simulated)", companies: {kept, dropped, kinds, approved, reason, t0, t1}}`; t0/t1 bound the draft spend in the OpenVault ledger. `fde_scenarios.armed` gains a `before_asks(client, spaces)` hook.
- **Tests (local, Windows).** `test_foreign_armed.py` adds 2 tests: draft then approve-whole per Space; both flags are needed, and the run refuses without the read flag. With test_fde_scenarios_01: 21 passed. ruff is clean. No live run in this entry.

## 2026-12-02 - ASKBACK-CARDS-01 follow-up: one surviving reading also offers "Neither" (F-TBD-81)

- **Changed.** On the live VM at 7f988e72, W1 ("How many shipments are currently delayed?") got one reading card: only one reading survived the grant check, and a one-choice pick reads like a Yes/No. When exactly one reading is runnable, the card now adds a second button, "Neither of these: I'll rephrase". It also appears in the text after the reading.
- Picking "Neither" runs no SQL and states no figure. The reply is "Type the question the way you mean it, and I will ask that instead." (`clarify_neither`, no ticket). The card stays, so the reading can still be picked.
- The "Neither" card is kept server side as a `kind: neither` reading with no SQL. `askback_specific._attach_picks` takes it as an optional `neither`. Callers that pass nothing (SPECIFIC, PICK, DIFF) are unchanged. Two or more readings get no "Neither" card.
- Tests: `tests/test_askback_cards_01.py`, now 19, on `POST /v1/chat/ask` and `/v1/chat/clarify/pick`. One reading gives r1 plus r2 `neither`. The "Neither" pick abstains with no rows or values, and r1 still runs after it. Two readings get no "Neither" card. `assert_envelope_valid` holds.

## 2026-12-02 - SUBMIT-STATUS-01: a refused submit says which refusal it was (#647 AI-FLOOR-01)

- **Fixed.** In A2's FDE arm (c) at 18d15fc1, 9 answers passed every DMS check and then abstained as a bare `submit_failed`. Cortex's journal showed 9 HTTP 403s on `POST /v1/contract/submit`, and its body names the cause. Cortex maps `sql_gate_abstain` and every other unlisted status to 403.
- What dropped the cause:
  - the generated client raises `UnexpectedStatus(status_code, content)`;
  - `classify_submit_error` matched only known words in its text, so it said `submit_failed`;
  - `generative_ask` dropped the exception.
- Now:
  - `classify_submit_error` reads the body's `{"detail": {"code", "message"}}` and keeps the code and HTTP status. `SubmitError` gains `status`.
  - The abstain keeps `GEN-01: submit_failed` and adds the assumption `submit_status: HTTP 403, sql_gate_abstain`. The pipeline-failure ticket reason carries the same line.
  - A side effect: `manifest_expired` sent over HTTP now reaches the existing one-time re-mint, and `path_not_allowed` reaches the security-event log. Both were text matches that never saw the body.
- Tests: `tests/test_submit_status_01.py`.
  - Envelope via `POST /v1/chat/ask` with a Cortex that refuses the SQL submit with the generated client's real `UnexpectedStatus(403, ...)`. Nothing executes, the abstain reason is unchanged, and the status note is present.
  - Classifier cases: a Cortex code in the body, a listed code in the body, a non-JSON body, and plain errors.

## 2026-12-02 - DEMO-JOIN-RULE-01: rule 16 runs on the demo Spaces and on the judge's fixed SQL, and reads two derived-table shapes (F-TBD-74, #520)

- **Bug.** On the Ops and Finance demo Spaces no join rule ran: `space_onto` was None there and `no_ontology_join_reason` returned None for a demo Space. "What is the total warehouse capacity?" with `SUM(l.capacity_kg) FROM locations l JOIN inventory i` served 630,000 at `L2_VALIDATED`; the truth is 450,000. The derived-table and CTE forms served 630,000 too.
- **Fix (demo Spaces).** `no_ontology_join_reason` runs `demo_join_reason` for a demo Space: `unverified_join_reason` over the demo ontology's links, renamed to the base tables the SQL reads and measured with `verify()` on the lake the ask checks (cached per file, mtime and size). No Space id (benches) is unchanged. A lake that cannot be read is `unverified_join:check_unavailable`, never a pass.
- **Fix (rule 16, every Space).** A derived table in FROM is read when it is one of two shapes over one base table, with no filter, join, DISTINCT, LIMIT, sample, window or set-returning function inside. (a) `SELECT *[, per-row extras] FROM t` is read as `t`. (b) `SELECT k..., AGG(...) FROM t GROUP BY k...` is one row per `k`: joined on exactly `k` it is a parent with no declared link needed; joined on anything else it must spell a verified link like any table. A parent value of either shape still goes through the fan-trap check. Twins refuse: grouped on another key (when no verified link covers it), a filter inside, a join inside, `SELECT DISTINCT`.
- **Fix (rewritten SQL).** With the judge on, its `fixed_sql` was checked by grants, EXPLAIN and the word rules only: a fan-out fix served its inflated total at `L2_VALIDATED` (readiness audit 2026-12-02, item 2). `_structural_reason` and the post-judge `_sql_checks` (also the scale-miss replacement) now run `rewritten_sql_reason`: the ask's own checker (`ai_lane_sql_check`, then `repeated_input_reason`), bound per ask by `_maybe_generative_ask_impl` and reset by `maybe_generative_ask`. Unbound, it is the no-ontology rule then the total guard. No new gate.
- **Red-team catch while building (a).** `SELECT * REPLACE (school_id AS district_id)` rebinds a column name; the first draft read it as the base table and `test_onto_derive_01` round 2 caught it. Only a bare star counts; REPLACE, EXCLUDE and RENAME refuse.
- **Effect on the 52 (replay of A2's e0d9df22 SQL, no live run).** The three Cortex compiles that part A alone refused now pass: `cq_sales_top3_volume`, `cq_chemicals_list`, `ops_chemicals_list`. Five model answers still refuse with `derived_table_over_join` and ask back: `trap_categoty`, `cq_top3_category_syn_value`, `_show`, `_plain`, `_typo` (`JOIN (SELECT DISTINCT sku, category FROM inventory)`). A live uniqueness proof for that shape is the follow-up.
- **Known limit.** Links are measured on the lake the ask checks. Where that is the DMS fixture and Cortex runs on another lake, a link verified on the fixture may not hold where the SQL runs. Shapes (a) and (b) are structural and do not depend on it. Before this change a demo Space had no join check at all.
- **Tests (local, Windows).** `tests/test_rewrite_check_01.py`, 3 passed: a fan-out fix on a no-ontology file Space (400 for a true 250) and on the Ops demo Space (630,000 for 450,000) abstains, the figure absent and the fix never run; a one-table fix still runs and serves 250. With `rewritten_sql_reason` stubbed to None both fan-out cases serve at `L2_VALIDATED`. `tests/test_demo_join_rule_01.py`, 16 passed, through `POST /v1/chat/ask` with `assert_envelope_valid`: fan-out joins (flat, derived, CTE) abstain on both demo Spaces with the wrong total absent; a one-table total and a child-to-parent join still serve; the Cortex top-3 compile serves with its rows; a key-grouped dimension serves correct rows on a lake where one SKU has two lots; five twins abstain and their SQL never runs. The 35 red-team join cases keep their verdicts; `test_onto_derive_01` round 2 passes, and its key-grouped district count now passes rule 16 (a filter inside it still refuses). ruff clean; mypy clean on the two modules.
- **CI follow-up (143 failures on db85ecd3).** On a demo Space the rule ran before the named gates, so `statement_not_allowed`, `hostile_sql:`, `sql_relation_not_granted` and `validate:ungranted` came back as `unverified_join:` reasons. `_demo_join_subject` now hands those shapes back to their gates: a non-query, several statements, a read of a relation the Space does not grant, a qualified name, a table function or a `LATERAL` table macro. A one-table read is also handed back, since it can fan nothing out, which fixes `WITH c AS (TABLE locations)` being refused as `scope`. Cortex's `warehouse_<table>` alias of a granted demo table is read as that table, as the grant gate reads it. `relation_columns` opens the serving cursor: its write lease failed while an ask held a read, and a Finance gold answer abstained as `check_unavailable`.
- **Pins moved, by name.** Red-team A-013, A-021 and A-025 (fan-out) and D-005 (NOT IN over an unlinked table) XPASSed strict and lose their markers. The #451 fan-out residue on the Finance demo Space is now empty (it was five). Offline 52, generative: `cq_low_stock_wh_a` and `ops_low_stock_wh_a` were WRONG at `L2_VALIDATED` (two rows for one, a join duplicate) and now abstain; 0/26/11/15/0 became 0/26/13/13/0. With `demo_join_reason` stubbed to None, the old counts come back exactly. grant_struct_02's self-join, correlated EXISTS and self-UNION fixtures now pass the grant gate and meet the join rule, and are asserted that way.

## 2026-12-02 - ASKBACK-CARDS-01 follow-up: cards after an ungranted read say the table is not granted (F-TBD-81)

- **Fixed.** When the model's SQL read a table this Space is not granted (`validate:ungranted`, `sql_relation_not_granted`), `DMS_ASKBACK_CARDS=1` still offered cards. With `DMS_GRANT_ASKBACK` off that is acceptable only if the card text says the asked-for table is not granted. It did not. The readings lead was "Which reading should I run? ..." with the refusal sentence dropped, and the action lead kept only the generic "I cannot certify ..." sentence.
- Every card offered after an ungranted read now leads with one fixed sentence: the question needs a table this Space is not granted, so it cannot be answered as asked, and each option answers a narrower question from the tables the Space can see. It names no table. It is on both the readings and the action cards, including the short fallback lead.
- On that path a reading whose text only repeats the question is dropped, so a granted table is never offered under the asked question's wording. The readings prompt asks the model for the narrower question each SQL answers.
- Other refusals (an unspecified judge, an either/or Yes) keep their text unchanged.
- Tests: `tests/test_askback_cards_01.py`, now 17. On `POST /v1/chat/ask` they assert the exact card text for both card kinds after an ungranted read, and that an echo reading is not a card. `assert_envelope_valid` holds, with no rows or values.

## 2026-12-02 - SPACE-COLUMNS-01: a Space's Insights body names its columns (#647 AI-FLOOR-01)

- **Fixed.** For a Space with its own ontology, `generative_ask._space_insights_body` sent the granted table names and nothing else (`schema: [{"table": t}]`). The column list went only with `DMS_SCHEMA_CONTEXT`, which was off. In A2's arm (c) at 328cdfa4, every join the model wrote named columns the tables do not have (`employee_id` and `department_name` for `emp_id` and `dept_name`). The join rule refused all 24 joins, correctly. 0 correct, 0 WRONG.
- `_space_schema` now reads each granted table's columns from the lake and sends `schema: [{table, columns}]`, the shape Cortex's caller ontology already takes. Names only: no types and no values, so custody is unchanged (the demo context already sends column names). Provenance columns (`_src`, `_ingest_id`) and non-identifier names are left out. The caps are Cortex's 256 columns a table, and half of `WIRE_MAX_BYTES` for all lists, so objects and links keep the rest. A table that cannot be read or does not fit is sent bare, as before. With columns declared, Cortex also checks the model's columns against them.
- `DMS_SCHEMA_CONTEXT` is unchanged and still adds the richer prompt on top.
- Tests: `tests/test_space_columns_01.py`, 5 tests.
  - On `POST /v1/chat/ask` with the flag off: the body names every granted table's real columns, and the correct join serves the oracle rows. A guessed column still abstains `unverified_join:column_unresolved` with nothing executed.
  - On the FDE HR data from arm (c): `emp_id`, `dept_id` and `dept_name` are on the wire.
  - The wire caps hold.

## 2026-12-02 - ASKBACK-CARDS-01 follow-up: an either/or judge Yes and a bare generated refusal get cards (F-TBD-81)

- **Gap.** Live on VM 331901f7 with `DMS_ASKBACK_CARDS=1` (Warehouse Ops): W1 "How many shipments are currently delayed?" stayed one Yes/No. The judge (`qualifier_ai:unsure`) named an either/or question, and cards left a Yes that names another question alone. "which products are doing best" stayed a bare "I cannot certify" refusal, because the model's own SQL read an ungranted table (`GEN-01: validate:ungranted`) and cards treated every direct code as closed.
- **Change.** Any reconfirm Yes that only re-asks one question is replaced by cards, and its question is the readings hint. Held SQL, a Cortex confirm, and a filed definition still keep their Yes. Of the closed codes, `ungranted` and `sql_relation_not_granted` no longer stop cards: every reading is re-checked against the grant before it is a card, so a card never widens it. PII and a destructive statement in the question, a file read (`ungranted:file`), and a non-read statement stay closed. The reconfirm's own question is a rephrase card only when the model wrote no reading.
- **Tests.** `tests/test_askback_cards_01.py` through `POST /v1/chat/ask`, with `assert_envelope_valid`, rows and text: the W1 shape gives two reading cards with their counts, and a pick runs its SQL; the bare-refusal shape gives a reading card, the ungranted reading is not one, and with no runnable reading it gives rephrase and one-table cards; a PII question and a file read stay closed. 16 pass; neighbouring suites 210 pass.

## 2026-12-02 - STUDIO-SIGNIN-01: a person signs in to Studio, and a SQL connect is theirs (F-TBD-87)

- **Why.** With `DMS_CONNECT_AUTH=1` (#774) an anonymous `POST /v1/studio/sources/sql` is 401, and the Studio form sent no `Authorization`, so nobody could connect a source from Studio. The fix is never to put the OpenVault service bearer in browser code.
- **Sign-in.** Uses the existing `DMS_SSO=1` login. The UI asks `GET /v1/auth/me`: 404 means sign-in is off and nothing changes; 401 shows a sign-in screen, and nothing else loads until a person signs in. One fetch wrapper (`lib/session.ts`) adds that person's session bearer to same-origin `/api` calls. It never adds it to another origin, and never overrides an `Authorization` the caller set. A 401 ends the session in the UI and brings the sign-in screen back. The TopBar (and, on phones, the menu) shows who is signed in, with Sign out.
- **Server.** On the SQL connect and on derive with a source, the gate actor is the signed-in user (`connect_actor`), so the F5 event names the person. The service bearer keeps the deployment actor. New `POST /v1/auth/logout` (gated; any signed-in role) drops the session.
- **Persistence.** People come from `DMS_SSO_BOOTSTRAP_FILE`, so they survive a restart. Sessions are in memory, so a restart signs everyone out. No Postgres needed.
- **Tests.** `tests/test_studio_signin_01.py`: signed-in steward connects and the gate names them; signed out is 401 with no gate call and no connection; Sign out revokes the token; an analyst may sign out but not connect; the service bearer keeps the deployment actor; signed-in chat answers with a valid envelope (abstention text, no figure). `apps/ui/e2e/signin.spec.ts`: the sign-in screen alone when signed out; a wrong password in words; the SQL connect and every later call carry the person's bearer; Sign out ends it; a server-ended session brings sign-in back; chat asks carry the bearer. Unit: `session.test.ts`, `SignInGate.test.tsx`.

## 2026-12-02 - GATE-CARRY-01 follow-up: the F5 event names the calling service bearer (#778)

- fix(connect): the F5 event names the calling service bearer (#778, GATE-CARRY-01 follow-up, F-TBD-70 under #267). #766 drops metadata keys that match the secret rule, and `token_id` matched it, so connect.* events lost which service bearer called. The five connect gate sites now send the bearer's hash-prefix id as `service_principal`; an AST test fails if any connect gate key would be dropped as a secret.

## 2026-12-02 - ASKBACK-CARDS-01 follow-up: a reading that matched nothing is not offered as a run (F-TBD-81, rule 12)

- **Defect.** Armed 52 on dms#780's head (7c17515f): the `cq_spend_by_country` card offered a reading whose probe ran and returned 0 rows (a `txn_type IN ('purchase', 'receipt')` filter on values the column does not hold), next to readings with rows. A pick would serve a plausible empty result: the rule-12 failure.
- **Fix.** Under `DMS_ASKBACK_CARDS=1`, a probed reading with no rows is not a run card. Its wording can still be a rephrase card, whose pick asks it on the normal path. When every reading is empty, the card offers actions, not runs.
- **Tests.** `tests/test_askback_cards_01.py` through `POST /v1/chat/ask`: a 0-row reading next to a 2-row one leaves only the 2-row card and the text names only it; a lone 0-row reading becomes a rephrase card with no row count. 12 pass.

## 2026-12-02 - webhooks: the secret resolver reads the OpenVault token deployments set (F-TBD-73 second site, Refs #267, dms#777)

- `routes/webhooks.py` `_openvault_resolver` now reads the token through `dms_core.ov_service_token.read_service_token`: the env `DMS_OV_SERVICE_TOKEN`, else the file named by `DMS_OV_SERVICE_TOKEN_FILE`. Before, it read the env only, so a deployment that set only the file sent no bearer and every OpenVault-held webhook secret failed. Only matters with `DMS_PIPELINE_HOOKS=1`.
- Tests: `tests/test_webhook_token_file_01.py` (fails on main with no Authorization header).

## 2026-12-02 - STUDIO-CONNECT-AUTH-01: a SQL connect needs a caller under DMS_CONNECT_AUTH (#774)

- **Security.**
- STUDIO-CONNECT-AUTH-01: new switch `DMS_CONNECT_AUTH` (exactly `1`; `DMS_HARNESS_SEC=1` implies it). On, a route that makes the server connect to a caller-supplied host refuses an anonymous caller with 401 `connect_auth_required` before the compliance gate and before any connection: `POST /v1/studio/sources/sql`, `POST /v1/spaces/{id}/ontology/derive` (with a `source`), `POST /v1/studio/skills/fetch`, `POST /v1/pipeline/webhooks`. A verified SSO principal or the OpenVault service bearer (`service_bearer_id`, as `/v1/connect` uses) passes. Off (default): unchanged. Not on the ask path. The Studio SQL form sends no Authorization header, so it is refused with the switch on and SSO off. DEPLOY.md: required on any host reachable from outside.

## 2026-12-02 - HARNESS-BUDGET-01 (F-TBD-73): the budget probe reads the token deployments set (#771)

- **Fixed.**
- HARNESS-BUDGET-01 (F-TBD-73, under #267): the per-tenant budget probe
  (`cortex_client/harness_budget.ov_remaining`) now reads the OpenVault service
  token as the rest of DMS does: `DMS_OV_SERVICE_TOKEN`, else the 0600 file named
  by `DMS_OV_SERVICE_TOKEN_FILE` (new `dms_core.ov_service_token`). A missing or
  unreadable file still denies. Denial is unchanged: OpenVault has no
  `/v1/tenants/{t}/budget`, so `DMS_HARNESS_SEC=1` asks still abstain
  `tenant_budget_denied` until founder decision F23.
- `tests/fixtures/openvault_routes.json` vendors the OV routes DMS calls (OV
  1139743e); `tests/test_openvault_route_contract.py` pins DMS's OV paths to it.
  Strict xfails: `/v1/tenants/{t}/budget` (F23) and `/v1/web-insight` (unrouted).

## 2026-12-02 - GATE-CARRY-01 (F-TBD-70): F5 sees what the request is about (#766)

- **Defect.** `compliance_gate` posted only `task_id`, `actor`, `accepted` and an explicit `filled_template` to Cortex `POST /dms/tasks/choose`. Every other metadata key was dropped. 162 of 191 call sites pass metadata without `filled_template` (AST count at bb27b00d; 15 set it, 14 pass none) (`question`, `space_id`, `tool`, ...), so the F5 event for an ask said `chat.ask` and nothing else.
- **Change.** `cortex_client.gate.carry_template` builds `filled_template` centrally: the caller's explicit `filled_template` first (values unchanged, so actions.py and insight_proof.py send the same bytes), then `resource`, then every other metadata key the template did not set. Never carried: `task_id` and `filled_template` (routing); the keys Cortex F5 reads to decide a verdict (`doc_type`, `task_action`, `quote_total_myr`, `pickup_address`, `customer_verified`, `value_myr`, `human_acknowledged`, `verdict`, `force_pass`), so a carried key cannot flip a verdict; secret-like keys, dropped at any depth, not redacted (substrings token, secret, password, passwd, api_key, apikey, authorization, cookie, bearer, credential, private_key; plain `key` as the whole name or a `_key` / `-key` / camelCase `Key` suffix).
- **Caps.** 4000 chars per string with a `...[truncated N of M chars]` marker, 16000 string chars per call, 32 keys per mapping (`__more_keys__` counts the rest), 32 items per list (`[+N more]`), nested depth 3 (deeper is stringified), non-JSON values stringified, NaN/inf as strings, bytes as `<N bytes>`.
- **Routes.** `/v1/chat/clarify/pick` peeks the card (new `Executor.clarify_pending`, read only) and adds the reading's text, the card's question and its Space, never the stored SQL. `/v1/chat/ask/confirm` peeks the pending entry before the gate and sends the question Yes would run, its original question, the Space and the choice; the confirm token prefix is no longer sent.
- **Wording.** Comments in gatekeeping.py, audit.py, insights.py, insight_proof.py and DR-0012 now say a read's gate call is an audited pass with no read policy until founder decision F21.
- **Tests.** `tests/test_gate_carry_01.py` (17): real gate over httpx.MockTransport, asserting the wire body on /v1/chat/ask, /v1/chat/clarify/pick (reading and free text), /v1/chat/ask/confirm and /v1/mcp/call, plus secrets, caps, precedence, task_id and verdict-key isolation. Committed first: 15 of 17 failed on main's gate.py. `test_askback_pick_gate_01.py` exact-metadata literal extended with the three new keys (still exact, so SQL cannot ride along).
- **CI catch.** First push failed `tests/invariants/test_boundaries.py::test_no_local_gate_policy_functions`: two new chat.py helpers were named `*_gate_*`. Renamed to `_clarify_event_context` / `_confirm_event_context`; the invariant was not touched.
- **Not done.** Cortex F5 has no rule for any read task, so read-path F5 stays an audited pass until F21. Cortex stores `filled_template` unredacted in `dms_task_events`, now with the question text: a retention question for F21 and EPIC-BANK-01.

## 2026-12-02 - HEALTH-SHA-01: /health names the running build (#768)

- **Added.**
- HEALTH-SHA-01 (#768): `/health` carries `build: {sha, source, dirty}`, resolved once per process (DMS_BUILD_SHA, else `git rev-parse HEAD` in the repo root with a 2 s timeout and no shell, else `unknown`; junk env is `unknown:invalid`). No subprocess per request. DEPLOY.md: automatic on the systemd git checkout; checklist names the field.

- **Fixed (docs).**
- DEPLOY.md no longer says a per-tenant OpenVault budget can be set: with DMS_HARNESS_SEC=1 every provider call is refused (`tenant_budget_denied`) until HARNESS-BUDGET-01 (F-TBD-73); per-route USD caps in the OV route policy still apply.

## 2026-12-02 - EGRESS-GATE-01: every model call declares what it sends and meets the leave gate (F-TBD-69 under #272)

- **Change.** `dms_core.ov_chat.post_chat` takes a required `egress=Egress(role, sends)` (content classes `Sends`: question, schema, samples, rows, docs; `local` defaults False). A missing or untyped declaration is a `TypeError` before anything is sent, and a body role that differs from the declared role is `ValueError("egress_role_mismatch")`. All 11 `post_chat` call sites declare.
- **Leave gate.** `DMS_EGRESS_GATE=1` (digit 1 only, default off) makes `post_chat` call `require_leave()`: `POST {OPENVAULT_URL}/api/gate/check` with `action=leave`, `destination=dms:<role>`, the `ov_` bearer, 5 s timeout. Only `allowed: true` allows. Anything else is `EgressDenied`, code `egress_denied:<why>` (vault_sealed, no_keys, no_provider_key, gate_unreachable, gate_unauthorized, gate_http_<n>, gate_unconfigured, denied). A declared local hop is not a leave (F20 pending). Flag off: nothing is asked and every send is unchanged.
- **Bypasses closed.** The cca `anthropic` recogniser (direct Anthropic SDK, outside OpenVault) is removed; `DMS_CCA_PROPOSER=anthropic` is a loud `ProposerUnavailable`. The `anthropic` dev and `llm` extras are dropped. `web_insight.default_transport` and the Cursor launch/follow-up POST in `create_generator.default_cursor` now go through `post_chat` with a declaration (Cursor HTTP stays its own `post` seam: Basic auth, retries, error names unchanged). `strict_pin` declares `EGRESS` (empty sends, fixed probe text) and asks `require_leave` itself.
- **Callers keep the name.** ai_floor_direct stops its attempt loop on a denied leave; ao_vendor maps it to `AoLlmError("egress_denied:...")`, sticky; ready_flow returns it as a 503 code; web_insight raises it as the `SkillError` code; Cursor as the `GeneratorError` code; strict_pin as an `unavailable` PinShot.
- **Tests.** `tests/test_egress_gate_01.py`: AST scan (no provider SDK import, every `post_chat` call has `egress=`, no POST to an OV chat/insight path or provider host around `post_chat`, strict_pin declares and asks the gate), role scan incl. `ready_flow.ROLE_QUESTIONS` and literal chat-body `"role"` keys, runtime gate cases, and each closed bypass. Must-fail run on the tests-only commit first. `test_ov_wait_01` calls declare; `test_cca_proposer` parse tests retargeted to `_proposal_from_payload`.
- **Not yet.** No masking (F19 question text; data classes later under #272). Every OpenVault-routed call counts as a leave because DMS cannot see the hop OpenVault picks (F20). Cortex untouched. `ready_flow` role `questions` is not an OpenVault route (422), held as a strict xfail and routed as a defect. Not run on a live stack; the flag stays off until it is.

## 2026-12-02 - VM-PROVE-01 docs half: a clean-host install path (#751)

- docs(deploy): VM-PROVE-01 docs half (Refs #635, lane-D P23). docs/DEPLOY.md host install rewritten as a step-by-step clean Ubuntu 24.04 path (apt over IPv4, Node 22 tarball, per-service venvs, Postgres on loopback, systemd units, nginx the only off-loopback service, operator vault unseal with auto-unlock disabled, steward identity step, acceptance checklist). New: deploy/systemd/ (3 units, 3 launchers, render.sh), deploy/nginx/netie-studio.conf, deploy/wheelhouse/prefetch.py (DuckDB httpfs/iceberg/delta + connector extras), scripts/ops/preflight_steward.py, scripts/verify/vm_prove.py, tests/test_vm_prove_01.py. Not proven on a clean VM yet.

## 2026-12-02 - VQ-03 replay join rule: a replayed verified query meets rule 16 (salvage plan row 2b, PR #750)

- **Hole.** `maybe_verified_ask` replayed a stored verified query at L0_CERTIFIED with the total guard (#714) but no rule-16 join check. A stored statement joining over a link verify() rejects, on columns no link declares, or with no link at all, served a wrong figure at L0.
- **Fix.** `verified_queries.replay_join_reason` resolves the Space ontology as `live_ask` does for the generate door (stored Space ontology; `Ontology.from_store` under `use_ask_space` with `DMS_ONTO_FROM_DATA`; #728's one view over the derived base), measures it with `load_verified_ontology`, and runs the existing `space_ontology.unverified_join_reason`. No ontology is zero links (one table passes). A store or lake that cannot be read abstains `unverified_join:check_unavailable` (#706). Refusal is an ABSTAIN envelope with no rows; the stored SQL never reaches Cortex submit. space_ontology.py untouched.
- **Demo Spaces.** Not gated with flags off, as on the generate door (founder decision F2).
- **Coverage cost.** A correct matched-row count over a link verify() rejects now abstains; any replay abstains while the ontology store is unreadable; a correct multi-table replay in a non-demo Space with no ontology abstains `no_ontology`.
- **Tests.** `tests/test_vq_replay_join_rule.py` (envelope, rule 10a): 5 red on main, all green with the fix; verified join and one-table replay still L0.
- **Routing.** Salvage plan 2026-12-02 row 2(b), existing ticket VQ-03 under EPIC-019 #38; no new scope.

## 2026-12-02 - GRANT-IDENT-01: the grant check names the relation the engine reads (F-TBD-65, Refs #411, dms#747)

- **What this was.** A grant check whose answer depended on the engine's position rules. It was not a confirmed read of an ungranted table: no ungranted rows were shown to be served in CI (DuckDB 1.5.6). It was first reported as a grant bypass (intake F-TBD-65); that description is corrected here.
- **Leftover (filed on #411).** Grant tokens still trim edge ASCII spaces, as on main, so a grant " zz " covers `zz`. DMS ingest can no longer create "zz ", but a live source table with an edge space is not covered.
- **Hole.** sqlglot reads U+00A0 as whitespace (Python `str.isspace`), so `validate_compiled_sql("SELECT ... FROM zz<U+00A0> t", grantable={"zz"})` accepted the statement as a read of `zz`. DuckDB 1.5.6 drops U+00A0 in some positions (so those reads hit the granted `zz` in CI) and keeps it in the name at the end of a statement (where it reads the table "zz<U+00A0>"). A live source engine's scanner keeps it. Which table ran depended on where the character sat, not on the grant. Must-fail run on the tests-only commit fc6fd1e3: CI 46732121134 (32 failures). Fix head 9e904d38: CI 46738190907 all green; one timing-test rerun in shard 2, in the PII masker, which this PR does not touch. A second form: a grant token "zz<U+00A0>" was trimmed with `str.strip` and keyed the different table `zz`.
- **Fix (grant check, `grant_struct.py`).** `serve_gap` first refuses, as `sql_relation_unresolved`, any Unicode Zs/Zl/Zp/Cf/Cc character other than ASCII whitespace that sits outside a string literal or a quoted identifier. DuckDB's own tokenizer (`duckdb.tokenize`) places the characters; no second parser. Statements without such a character skip this (fast path). Every relation part sqlglot reads and every part DuckDB's own parse resolves (`json_serialize_sql`) is refused the same way when it holds one (U+0020 aside: every parser keeps it inside a quoted name and the key compares it exactly). Grant tokens are trimmed of ASCII whitespace only, and a token holding a hidden character grants nothing.
- **Values untouched (rule 12).** ZWJ/ZWNJ and U+00A0 inside a string literal still serve; a quoted column header holding U+00A0 still serves.
- **Ingest.** The file, sheet and connector name folds (`ident_safe`) already land ASCII names. The two sinks that take a caller's name verbatim now refuse a hidden character (ASCII space included): `ingest_csv_bytes(table_name=)` quarantines with `table_name_refused: the name holds U+XXXX (...)`, and `write_bronze_rows` raises `ValueError` before the lake opens. New `bronze.table_name_refusal`.
- **Coverage cost.** A hidden character in a comment that DuckDB's tokenizer folds into a bare token abstains; an unquoted identifier holding one abstains; backtick or bracket quoted names in MySQL/T-SQL statements are not recognised as quoted and abstain when they hold one.
- **Tests.** `tests/test_grant_ident_01.py` (envelope through `POST /v1/chat/ask` with `assert_envelope_valid`, rendered text and rows); the strict xfail on the U+00A0 case in `tests/test_safe_01_corpus.py` is removed and passes.

## 2026-12-02 - SAFE-01: a parenthesised UNION is a read, plus the corpus as tests (salvage of #454, #736)

- fix(executor): a parenthesised `(SELECT ...) UNION ALL (SELECT ...)` is a read; `reject_hostile_chat_sql` reads the head word past leading parentheses. `(DELETE ...)`, `((INSERT ...))`, `(SELECT 1); DROP ...` still refused. Adds tests/test_safe_01_corpus.py (SAFE-01 corpus; LITERAL_ONLY as strict xfail, routed to the judge track). Salvage of #454, plan 2026-12-02 row 6.

## 2026-12-02 - TOTAL-GUARD-01: a total the query multiplied is refused, not served (Refs #531, #714)

- **Bug.** One table's total, after the statement repeated its own rows (ROLLUP/CUBE/GROUPING SETS, UNPIVOT, a window total summed per row, a list concatenated with itself), was served `L2_VALIDATED` with the multiplied figure: 214 for a true 107. Must-fail CI run 46659889958: 48 of 48 issue-table envelope tests served the wrong figure on all three doors (first generate, extract loop, contract `sql_used`); the held Yes door served 500 for 250.
- **Fix.** `dms_executor.total_guard.repeated_input_reason` (the class rule and proof of single reads from #532), called last at the first generate, the extract loop's check, the AI-first ladder's climb checks, the contract ask's `sql_used`, held SQL on Yes, and a stored verified query's replay. Not on DMS's own compiled SQL. Reason head `repeated_input:<why>`.
- **Cost, named.** Correct statements that now abstain are pinned by name in `tests/test_total_guard_01.py`, `tests/test_grant_struct_02.py` (4) and `tests/test_join_hole_01.py` (5). PR #451's 37 fan-out cases: 5 still served on every door, pinned in `tests/test_total_guard_01_fanout_451.py`.

## 2026-12-02 - GOLD-LEAK-01: answer serving never reads the scoring fixture (dms#710, supersedes #435)

- **Leak.** The ask path read `tests/fixtures/curated_ceo`, the answer key. `demo_pack.load_score_pack_metrics` turned the oracle SQL of five graded ids (`cq_sku_count`, `cq_sales_top3_volume`, `cq_sku_count_by_category`, `cq_supplier_ranking`, `trap_categoty`) into pack metrics. With flags off they served `L1_GOVERNED_METRIC`. Under `DMS_AI_FIRST=1` the gold SQL went to the model as an `l1` example. `curated_pack_metric_miss` rewrote graded l0 abstains to "exact-match miss: pack-metric miss".
- **Change.** `_exact_pack_metrics()` is the ten in-code `PACK_METRICS` only. The loader, its cache, the l0-norm reader and the named miss are removed, with no replacement rule. Those questions now take the normal path: generate, ladder, compile or abstain. `SCORE_PACK_EXACT_IDS` moves to `scripts/verify/grade52.py`. `/health` `curated_pack_status` is kept: it reports presence only and decides nothing.
- **Tests.** New `tests/test_gold_leak_01.py`, flags off and AI-first:
  - a planted oracle never reaches an answer, a submit or the model;
  - an ask that raises on any fixture read still returns 200 with no read attempt.

  Pins that held fixture-served output are re-pinned, and the PR lists each one. The flag-off capture tests (boot_crash_386, c_loop_b, one_path_check_01 shadow) share `tests/gold_leak_keyed.py`. Fixture-keyed captures are asserted not fixture-served. The rest stay byte-pinned.
- **Counts.** The seven pack-gold ids (the five plus two ops twins) moved:
  - exact-ladder 52 quint: from 0/23/29/0/0 to 0/16/36/0/0;
  - gen01 AI-error tally: from correct 23 / abstain 29 to 16/36;
  - grade52 stub-exec: from L1=23 compile=20 to L1=16 compile=27, so rule-served stays 43 because those ids compile from the in-code ontology.

  Scores on these five ids were contaminated before this change.
- **Behaviour change.** `ops_supplier_rank_boundary` is no longer the named "grants fail" refusal, which came from an exact match on a score-pack phrase. It still abstains with no rows. Proven by CI only (fleet rule), with no local suite. Not PASS.

## 2026-12-01 - FIG-FIDELITY-01 (#508, P0): masking never changes a rendered figure (E14) (#715)

- **Defect.** The PII text scanner read digits inside a decimal as a phone (`(?<!\d)`/`(?!\d)` treat `.` as a boundary), so the answer showed `total_cost_myr=1610511.DMSMASK_phone_01` for `1610511.0500000012` under `L1_GOVERNED_METRIC`. The renderers also cut the listing at 12 without saying so, and `assert_envelope_valid` passed both.
- **Fix (the PR-b path of #508).** `dms_core.pii` counts every mask that rewrites a figure (`figure_hits`); the mask itself is never undone, so masking only widens (#318). `build_answer_envelope` withholds such an answer, and `assert_envelope_valid` gains **E14**: no mask token inside a number; every listed `k=v` figure, bare integers included, is a cell of column `k`; "Found N row(s)" is the row count and a cut listing says "Showing n of N". One listing writer, `row_listing.found_rows_text`, replaces five copies and prints numbers with main's `envelope.cell_text` (#700).
- **Not here.** PR-a (leave a figure's digits unmasked) waits on the founder. DECIMAL-EXACT-01 (#540), ENVELOPE-GATE-01 (#590) and BIRD-ALLOWLIST-01 (#304) from the track branch #539 follow separately.

## 2026-11-30 - DMS-CREATE-01: figures in Chinese text are traced (#691)

- **Bug.** The draft judge read a CJK character as a word character. A figure glued to Chinese text (revenue 9999 wan yuan, written with no spaces) was never read, so an invented one passed. English drafts were not affected.
- **Fix.** Only ASCII letters, digits, and `_` glue to a number, so `Q3`, `v2`, and `abc123` are still not figures. A full-width percent (U+FF05) is a percent. Wan (U+4E07) and yi (U+4EBF) scale a figure by 1e4 and 1e8, the way K, M, and B do. A Chinese full stop, exclamation mark, or question mark ends a sentence, so a percent is held only to the chart its own sentence names.
- **Effect.** ASCII text reads the same figures as before. A Chinese draft with an invented figure is refused. Figures in a Chinese row value or chart label now count toward the trace. No flag: this is the default judge. Not routed through prd-agent.

## 2026-11-27 - OV-MINT-TOKEN-ATOMIC-01 (#377) fix 2: a close error after issue stays a named failure

- **Finding.** A second Opus verifier reproduced, with `RLIMIT_FSIZE=0`, that the write wrapper added in fix 1 was not enough: the buffered text handle re-flushed at `close()` and its raw `OSError` replaced the named `ov_mint_failed`, which callers (they catch only `OpenVaultTokenError`) would turn into an unnamed failure. The fix-1 test used a fake that never reached a real `close()`.
- **Fix.** The token goes through a raw unbuffered `wb` handle. A short write, a write error or a close error after the token was issued is `OpenVaultTokenError(ov_mint_failed, "register succeeded but the token was not stored: write ...")`, the descriptor is closed on every path, and the temp file is removed. `fsync` stays best effort. The test now wraps the real handle and fails write, flush and close (two cases).
- **Proof, CI as the runner.** Test alone `eb7201e`: 2 failed, 2186 passed, exactly the two new cases ([run 46026068051](https://github.com/Netie-AI/dms/actions/runs/46026068051)). Fix `799e4f8`. Final Opus check: PASS-WITH-FINDINGS, no HIGH or MEDIUM; with a real file-size limit (0, 5 and 30 bytes), a full tmpfs, `/dev/full` and bind mounts, the first mint raised the named error and left no partial file.
- **Left open, LOW.** If the in-place fallback fails after the temp file was fully written, the temp file is deleted although it holds the only intact copy of the token (recovery is an OpenVault admin rotate, the same as a lost response); keeping it 0600 and naming it in the error would allow manual recovery. A suppressed `fsync` error could, on a filesystem with delayed allocation and a crash after the rename, leave an empty token file; the next boot gets a named `ov_service_token_missing`. Not PASS.

## 2026-11-27 - OV-MINT-TOKEN-ATOMIC-01 (#377): a failed first mint leaves no token file

- **Fix.** `_first_mint` makes a 0600 temp file beside `DMS_OV_SERVICE_TOKEN_FILE` (`mkstemp`, exclusive, before the register call), calls `POST /keys/services`, and only then writes, flushes and renames it into place. A failed register, a lost response or a refused rename leaves no file and no empty file, and an existing file keeps its bytes, mode and inode. A symlink at the path is replaced, not written through. The token must be one printable word and never appears in an error. A rename that is refused (a bind-mounted single file) falls back to an in-place write of an existing regular file, after success only, with a warning that names no value. Root-cause class: a file a later boot trusts was written before the step that makes it valid had succeeded.
- **Verifier finding fixed.** An `OSError` from `fsync` or the write after OV had issued the token escaped as a raw `OSError` and deleted the only copy. A write error is now a named `ov_mint_failed` ("register succeeded but the token was not stored"), and a refused `fsync` is best effort. Two tests, and the 0600 temp-file assertion no longer skips silently.
- **Carried from `claude/ov-mint-token-atomic-01-377` @72ffd6f**, 3-way merged onto main's `manifest.py` (main added `match_service_bearer`). Not carried: its `docs/subagents_findings/` note, which is a sixth file; its content is here and in the PR. Three assertions in `test_ov_mint_bearer_01.py` went from "file stays empty" to "file does not exist" (tightened: the old check passed on the defect itself).
- **Proof, CI as the runner (no `cortex_contract` in the authoring session).** Tests alone `c434c86`: 47 failed, all in the two #377 files, the FIFO test now fails in 20s instead of hanging the job ([run 46019961267](https://github.com/Netie-AI/dms/actions/runs/46019961267)). Fix `f7edb48`: green ([run 46021986653](https://github.com/Netie-AI/dms/actions/runs/46021986653)). Empty token file created before register (`9e8d213`): shard 3, 35 failed ([run 46024590691](https://github.com/Netie-AI/dms/actions/runs/46024590691)), reverted by a new commit.
- **Verifier (Opus, did not write it): PASS-WITH-FINDINGS, no HIGH.** Left open, LOW: a hard kill between the register answer and the rename leaves a 0600 `.name.*.tmp` holding the token that nothing cleans up (recovery is an OpenVault admin rotate, as for a lost response); the in-place write goes through a hard link; a token with a space or non-printable character is refused after issue (OV tokens are opaque single words in every fixture; real format not checked); the bind-mount case is proven only by patching `os.replace`, with no live OpenVault. Unit tests mock OpenVault. Not PASS.

## 2026-11-21 - ENV-EXAMPLE-SENTINEL (#388): a placeholder left in a secret refuses boot, by name

- **Sentinel.** Root `.env.example` ships `CHANGE_ME` in `DATABASE_URL` instead of `change-me`. `get_settings()` raises `placeholder_secret: <VARIABLE>` for any of `DATABASE_URL`, `CORTEX_API_KEY`, `OPENVAULT_API_KEY`, `DMS_OV_SERVICE_TOKEN` that holds it (any case, `- _ .` or space between the words, percent-encoded or not, alone or inside a URL). The message names the variable, never the value. `app = create_app()` runs at import, so `import dms_api.app` and the container entrypoint (which imports `dms_api` before migrating) both exit non-zero before any connection. No new config key.
- **Proof, CI as the runner (no `cortex_contract` in the authoring session).** Tests alone: 24 failed, all in `tests/test_env_example_sentinel_388.py`, 4059 passed ([run 44858685949](https://github.com/Netie-AI/dms/actions/runs/44858685949), `8a1f446`). With the fix: green ([run 44860979364](https://github.com/Netie-AI/dms/actions/runs/44860979364), `215c8e5`). Guard disabled in `get_settings` (`a5f5d5a`): 9 failed, all in that file ([run 44862792154](https://github.com/Netie-AI/dms/actions/runs/44862792154)); reverted by a new commit.
- **Verifier (Opus, did not write it): PASS-WITH-FINDINGS, no HIGH.** Left as LOW: fullwidth, zero-width and Cyrillic spellings of the sentinel are not caught (nothing ships them); `OPENVAULT_API_KEY` and `DMS_OV_SERVICE_TOKEN` are guarded in the process environment only, which is where the packages read them, not in a `.env` file; the guard scans the whole `DATABASE_URL`, so a real password such as `ChangeMe123!` is refused (fail closed, named). Not PASS.

## 2026-11-21 - TLS-HOST-VALIDATE (#387) fix 2: an all-numeric host must be a dotted IPv4 address

- **Guard.** An Opus adversary found the guard took any RFC 1123 name, so `2130706433`, `999.999.999.999`, `1.2.3.4.5`, `0x7f.1` and `0.0.0.0` reached Caddy as site names while the docs say "dotted IPv4". A host whose last label is all digits now has to be four parts, 0-255, no leading zero, and not `0.0.0.0`; anything else exits 1 at the guard with a named reason. Run in the real `caddy:2-alpine` ash as well as sh, dash and bash.
- **Known and accepted (LOW).** With `default_sni`, a client that sends no SNI (a scanner on the bare IP) now gets the configured host's certificate, so the host name is visible; before, the handshake failed. A wrong SNI is still refused. An upper-case host is lowercased in the site address but kept as typed in `default_sni`; handshakes with no SNI and with an upper-case SNI both worked live.

## 2026-11-21 - TLS-HOST-VALIDATE (#387): DMS_TLS_HOST is checked before Caddy reads it

- **Guard.** The `ui` entry command admits only RFC 1123 labels (letters, digits, hyphens, dots; 253 total, 63 per label), which includes a dotted IPv4 address, and exits 1 before Caddy starts with one fixed line naming `DMS_TLS_HOST` and the reason, never the value. No port, no IPv6, no raw IDN (use `xn--`). On main a value with a newline and braces added a second site and a `respond` directive to the rendered config.
- **IPv4 served.** The guard admits an IPv4 host, but a client sends no SNI for an IP address and the handshake failed (`tlsv1 alert internal error`) on main and on the carried branch. The Caddyfile global block now has `default_sni {$DMS_TLS_HOST:localhost}`. Same variable, same guard, no new key.
- **Proof.** `tests/test_tls_host_validate_387.py`; live in the real `caddy:2-alpine` with the shipped Caddyfile and `ui` command: DNS name, `localhost`, `127.0.0.1` and `10.1.2.3` answer 200 over a certificate that verifies; a second-site payload is refused at the guard. `scripts/compose_tls_smoke.sh` sections F1, F2 and three refusals; the full smoke needs the private `cortex_contract` wheel and was not run here. Not PASS.

## 2026-12-02 - JUDGE-TOKENS-01: the judge names its output budget, so its verdict is not cut off (#647)

- **Defect.** A2's live 15 on the VM at 770c81b5 (which has JUDGE-PARSE-01): F4 "Which 5 SKUs had the most stock written off, in kg?" and W1 "How many shipments are currently delayed?" still rendered "I could not run the answer check". JUDGE-PARSE-01's record in the VM's default `/tmp/dms-pipeline-failures.jsonl` names the shape: both `finish_reason: length`, 1,336 and 1,133 characters, six braces opened and five closed. The reply was cut at its token cap, so no parser could read it. The judge body named no `max_tokens`, so OpenVault reserved its default of 1024 output tokens, and a reasoning model on the `reason` role spends most of those before the reply.
- **Fix.** `qualifier_ai.request_body` sends `max_tokens: 4096` (`JUDGE_MAX_TOKENS`). OpenVault still lowers it to its own ceiling, and billing is by tokens used. No new config key.
- **Still fail closed.** A reply cut at the new budget is still `judge_unparseable` and serves nothing.
- **Tests.** `tests/test_judge_tokens_01.py` posts `POST /v1/chat/ask` in the Ops demo Space with a provider that stops at the body's `max_tokens` (1024 when none is named) after hidden reasoning, and a 1,300-character honored verdict. With the budget, the count is served (rows and text). Without it, the live F4/W1 shape is reproduced: abstain, no rows, recorded as `finish_reason: length`.
- **A claim until measured.** That 4096 covers the live judge's reasoning is a claim until the next live run on the merge commit shows F4 and W1 judged.

## 2026-12-02 - K5-GRADER-01: K5 and the armed FDE runner grade with eval_pack's grader plus the envelope check

- **Why.** The readiness audit (2026-12-02, section 5 item 3) found that the K5 accuracy kit graded with `fde_scenarios.judge_live`, which is weaker than FDE-EVAL-PACK-01's grader (#612): it is not tie-aware, has no `alt` readings, and does not check the rendered text. So an answer whose rows were right but whose text stated another figure counted as CORRECT.
- **What.**
  - `scripts/fde/eval_pack.py` adds `grade_envelope(q, env, gold)`. It checks, in order:
    1. a demo fallback is WRONG;
    2. any `assert_envelope_valid` (E1–E14) failure is WRONG, reason `envelope:E<n>`, so E4/E14 catch a figure the text invents;
    3. a confident answer to a clarify/refuse question is WRONG;
    4. an unconfident envelope is RECONFIRM or ABSTAIN;
    5. a confident answer goes through `grade_rows`: tie-aware at `LIMIT n`, `alt` readings as `correct_alt`, cells to the cent.
  - `kits/accuracy.py` (K5) grades with it and reports `correct_alt`.
  - `foreign_armed.py` regrades every FDE ask with it and adds `by_company` (n, served, correct, wrong, ask-back, abstain) to `grade52.json`.
- **Checked.** `assert_envelope_valid` passes on all 104 real envelopes from the 2026-12-02 armed curated-52 run at e0d9df22 (73 confident, 25 reconfirm, 6 abstain), so the new check adds no false WRONG on today's product.
- **Tests (local, Windows).** `test_fde_inspect_accuracy_01.py` now builds its envelopes with the product's `build_answer_envelope` and adds 2 tests: an invented text figure is `envelope:E4`; a tie and an alt reading are not WRONG. `test_foreign_armed.py` adds the `by_company` test. With test_fde_eval_pack, test_fde_scenarios_01, test_fde_kit_01 and test_ablate: 102 passed. ruff is clean. No live run.

## 2026-12-02 - ASKBACK-CARDS-01: every ask-back offers cards (F-TBD-81, #654)

- **Gap.** Live on VM 770c81b5 (ask-back flags on): "which products are doing best" came back as a reconfirm whose text named two readings (sales value or quantity sold) with no card and no runnable suggestion; "show me the late ones" was a plain `insights_refused` refusal. A2's baseline (#638) has 14 such `unspecified` judge ask-backs, whose Yes only re-asks the asked words.
- **Change.** `DMS_ASKBACK_CARDS=1` (digit 1 only, default off). After the reconfirm is built, an ask-back with no card gets one on the clarify card the client already renders. One model reply (OpenVault role `reason`, the reply so far as the hint) writes readings with their own SELECT; each is checked and probed read-only, and only one that ran is a card, with its row count and first rows. A pick runs that SQL and nothing else (E9: no card offers a figure it did not execute). When no reading runs: up to two rephrase cards (a pick asks that wording) and one-table cards (a pick asks the original question on that granted table only). The model unreachable still leaves the one-table cards when three or fewer tables are granted.
- **Left alone.** PII, destructive and direct refusals, transport retries, OV busy, an access or clarify card already there, and a reconfirm whose Yes runs held SQL, answers Cortex, or names a question other than the asked one. Granting a table stays the access card (`DMS_GRANT_ASKBACK`). The envelope stays an abstain: no rows, no values, no SQL used; the replaced Yes token is spent.
- **Tests.** `tests/test_askback_cards_01.py` through `POST /v1/chat/ask` and `/v1/chat/clarify/pick`, asserting text and rows with `assert_envelope_valid`: named readings become probed cards and a pick runs its SQL; no runnable reading gives rephrase and one-table cards whose picks re-ask; model down; flag off; a destructive ask; an ungranted reading; a judge echo replaced; a judge naming another question kept.

## 2026-12-02 - NON-ANSWER-JUDGE-01: the judge is handed the governed definition and the asked shape (#647, #638)

- **Bug.** A2's armed run on dms 04a7dadc (dms#638) served two WRONG answers at L2_VALIDATED through `_submit_validated`. "Which suppliers have an audit overdue?" got a 1-year rule the model wrote, so 2 of 4 suppliers were served, while the governed `audit_overdue` measure is "> 90 days". "Top 3 SKUs by quantity sold" got SQL with no ORDER BY and no LIMIT 3, so 7 unsorted rows were served. The QUALIFIER_AI judge ran at that site but was handed neither fact: the catalog keeps measure expressions off the Cortex wire, and the shape check only runs in the extract loop.
- **Fix (flag `DMS_QUALIFIER_AI`, default off).** `review_candidate` sends the judge advisory `facts`:
  - the measure the question names, with its expression, grain, table and description, from the ask's verified ontology (bound per ask);
  - the row count and grouping the wording asks for (`intent_slots`);
  - the SQL's own shape (`shape_check.sql_shape_facts`).

  The judge repairs once through `fixed_sql` or asks back. Nothing refuses in Python on the word-derived slots, no model call is added, and a question that names no measure and no limit sends the request unchanged.
- **Where the slots come from.** `intent_slots` is the existing extractor that already feeds every Cortex Insights call; this change adds no word list. By default it is keyword-based: the measure comes from `keyword_routes.locked_measure` (the legacy phrase lock, kept byte-identical under R1-RULES-OUT-01) and the limit from the `_TOP_N` regex ("top N"). With `DMS_NO_WORD_RULES` or `DMS_RULES_OFF` on, the measure comes from ontology ranking (`rank_measure_link`), and the limit is still `_TOP_N`. That is why the judge receives them as advisory facts and nothing refuses on them.
- **A claim until measured.** The test proves the plumbing with a scripted judge. That the real judge model obeys the facts, and that `cq_audit_overdue` and `cq_sales_top3_volume` are served correct or asked back, is a claim until lane A2's armed run on the merge commit shows it.
- **Note on JUDGE-REASON-01 (#742).** A judge reply whose requirements list is empty reads as `judge_unparseable` (a failed check, fail closed), not as a verdict.
- **Tests.** `tests/test_non_answer_judge_01.py` posts `POST /v1/chat/ask` in the Finance demo Space with the recorded wrong SQL and a scripted judge that rules only from what it is handed. Audit serves the governed suppliers (rows and text, oracle from DuckDB). Top 3 serves three rows in order. Both fail on main, where the 1-year answer is served as L2_VALIDATED.

## 2026-12-02 - JUDGE-PARSE-01: a judge reply that carries every verdict is read (#647)

- **Defect.** A2's armed 52 on dms e0d9df22 (judge on, `DMS_SCALE_BUDGET`): 9 of 19 ask-backs were `judge_unparseable` on answerable questions, while OpenVault logged the model returning 200. `parse_qualifier_reply` refused a whole reply for loose wrapping.
- **Read now.** Prose or a fence around the JSON object (the first object that names `requirements` wins). Content sent as a list of text parts. A bare list of requirements. A number or list where text was asked for (`literal: 5` becomes `"5"`, so the stored-value check still runs). A non-text `suggested_question`. Verdict spellings `Honoured`, `not-honored`. An honored item with no wording is skipped, because it blocks nothing.
- **Still fail closed.** A missing or unknown verdict (`pass`), a reply cut off mid-object, prose with no object, or an empty requirements list is `judge_unparseable` and serves nothing. A partial pass (`partially honored`) is `not_honored`. A not-honored item with no wording still blocks, under a placeholder sentence.
- **The replies were not kept.** The envelope carries only the code and the live logs have no reply body, so the tests use the harmless variants above, not the 9 real replies. A failed parse now appends one line to the pipeline failure JSONL: which check failed, the finish reason (`length` is a reply cut at its token cap), and the reply's shape with no text from it (a reply can echo sample rows or cited literals): length, first and last character, fence and brace counts, key names, value types per requirement key, and verdict words. The next armed run shows which shape the 9 were. If it is `finish_reason: length`, the fix is a `max_tokens` on the judge body, not this parser. Until then the recovery on those 9 is a claim.
- **Tests.** `tests/test_judge_parse_01.py`, through POST /v1/chat/ask: 9 readable shapes serve the executed count, and 7 must-not-serve shapes abstain with their named reason and no rows. A cut-off reply is recorded with `finish_reason: length`.

## 2026-12-02 - TOTAL-GUARD-01 follow-up: a function the engine cannot bind fails closed; every multiplier pinned (#529, #531)

- **Bug.** A scalar macro stored in the lake (`CREATE MACRO twice(x) AS unnest([x, x])`) is not in DuckDB's own catalog, so total_guard read it as a plain scalar. `SELECT SUM(n) FROM (SELECT n, twice(1) AS u FROM enrollments)` served 214 for a true 107 (lane D's unit probe on #714's head).
- **Fix.** `_adds_rows` treats a function the in-memory engine cannot bind as row-adding: `repeated_input:unproven_function_under_aggregate`. Built-in macros over a row generator are read from the catalog to a fixpoint. A name the catalog omits (`unlist`) is bound once with no arguments before it is called unknown. No verdict changed over 2,127 SQL statements in tests, scripts and fixtures. Named cost: a lake macro that adds no rows abstains too.
- **Tests.** `tests/test_total_guard_02_multipliers.py` posts `POST /v1/chat/ask` through the generate, extract-loop and contract doors for the 11 #529 row generators and the north-star list: range and generate_series in FROM and LATERAL, a VALUES cross join, a comma self-join, UNION ALL of one table, string_split / str_split / json_keys / list_transform / list_apply / a list comprehension fed to unnest, json_each and json_tree in FROM, and lake macros. Each asserts ABSTAIN, no rows or values, neither figure in the text, nothing submitted, and the guard's reason. On the contract door the grant gate refuses a FROM table function first, and that is asserted as such.

## 2026-12-02 - ARMED-KEEP-AI-FIRST-01: an ablation arm that names DMS_AI_FIRST runs with it

- **Bug.** `grade52._prepare_armed_flags` pops `DMS_AI_FIRST` (the flag-off armed scrub). `ablate.py` arms such as `DMS_AI_FIRST+DMS_ASK_ENGINE_LAKE+DMS_QUALIFIER_AI+DMS_SCALE_BUDGET` set it in the child env, and both `grade52 --armed` and `foreign_armed.py` dropped it before the first ask. Every armed "profile" arm on c52 and FDE so far (04a7dadc, e0d9df22) ran without AI-first while its label said on.
- **Fix.** Harness only. `--keep-ai-first` on `grade52 --armed` and `foreign_armed.py` sets it back after the scrub; `ablate.grade_argv` passes it when an arm names `DMS_AI_FIRST`. Plain `--armed` is unchanged (flag-off). Both armed capture headers now carry `flags_on`: every `DMS_*` flag that was 1 for the asks.
- **Tests (local, Windows).** New: an arm naming `DMS_AI_FIRST` passes `--keep-ai-first` on c52 and fde, no other arm does; the scrub pops it unless kept; `--keep-ai-first` without `--armed` is refused. `tests/test_ablate.py tests/test_grade52_armed.py tests/test_foreign_armed.py tests/test_grade52.py tests/test_fde_scenarios_01.py` pass.

## 2026-12-02 - CLARIFY-ID-MASK-01: the PII masker no longer eats clarify ids or proposal pointers

- **Bug.** `live_ask` runs `mask_unknown_keys` over the whole envelope last. `_scan_text` reads digit runs in a hex id as an account, phone or NRIC number. About 1.5% of `clr_` + 16-hex clarify ids came back rewritten (`clr_cae8cDMSMASK_phone_01b3`), so the pick returned 404 `clarify_unknown`. About 3% of grant-askback `proposal_version:<uuid>` pointers came back garbled.
- **Fix.** All seven clarify-id sites (clarify, askback_specific, value_match, tie_projection, reply_hygiene, cube/offer, scenario_plan) mint with `dms_core.ids.mint_id("clr")`, which has no digits. The grant-askback proposal pointer is stamped after the envelope's PII scan.
- **Tests (local, Windows).** New: a clarify id survives the last scan (200 cards); no module mints a hex clarify id; a pick posted with the id the client was shown runs (20 cards, through `/v1/chat/clarify/pick`); the proposal pointer survives a forced account-shaped uuid. `test_askback_pick_01`, `test_clarify_01`, `test_grant_askback_01`, `test_scenario_plan_01`: 73 passed. ruff clean.

## 2026-12-02 - GRANT-ASKBACK-OWNER-01: a grant ask-back token answers only its principal (#654)

- **Defect.** Same shape as CLARIFY-OWNER-01: the grant-askback token (`/v1/chat/grant-askback`) was a bearer id in a process-global store.
- **Fix.** `grant_askback._remember` stamps the request owner (`dms_core.request_owner`, bound by the SSO middleware). `_peek` treats another owner's token as unknown: 404 `grant_askback_unknown`, and the card is not consumed. SSO off: owner None, unchanged.
- **Tests (local, Windows).** `test_grant_askback_01::test_route_token_answers_only_the_principal_it_was_minted_for`: another user and another tenant get 404, then the owner's steward allow returns 200, grants and re-asks. `test_grant_askback_01`: 27 passed. ruff clean.

## 2026-12-02 - test(generality): the HEAD sha no longer trips the 999 decoy check

- **Flake.** `test_offline_slice_scoreboard` asserted that "999" (the decoy stored answer) is absent from generality.md and generality.json. Both outputs stamp the full 40-hex HEAD sha, which holds "999" in about 1 run in 115 (CI run 46686503472, merge commit 7500ce4d...). That failed pytest shard 3 and the generality-offline job.
- **Fix.** Test only. The sha is read from the json and removed from both texts before the decoy check, so a real decoy leak still fails it. The sha stamp itself stays checked.
- **Tests (local, Windows).** `tests/test_generality.py`: 11 passed.

## 2026-12-02 - STAGE-DEADLINE-01 (part a): the ask deadline, not a call count, stops model calls

- **Change.** `DMS_STAGE_BUDGET=1` (digit 1 only, default off), while the ask has a live deadline from `DMS_SCALE_BUDGET=1`, makes `insights_call_cap()` return its ceiling (4) and lets the deadline decide. A model leg does not start with less than `STAGE_MIN_LEG_S` (1 s) left; it is recorded as `budget_spent`. Off, without SCALE_BUDGET, or with `DMS_DEADLINE_ADAPTIVE`: the count cap, unchanged.
- **Why.** Generate, the ranked retry, extract-loop retries, the reconfirm suggestion and `client.complete` all share one count (2 by default). Once it was used, a reconfirm offer shipped with an empty suggestion and a ranked retry was refused with `insights_call_cap`, even when most of the 24.55 s ask deadline was left. The per-item call budget is listed at `compute.STAGE_BUDGET_ENV`.
- **Found while reading.** `DMS_SCALE_BUDGET=1` already gives each generate POST the time left on the ask deadline instead of the fixed 8 s, so per-leg slicing exists. A generate cut at about 8 s means SCALE_BUDGET was off for that run.
- **Only `compute.py` changes**, because the cap readers in client.py, reconfirm.py and sql_loop.py are held by open PRs.
- **Tests.** `tests/test_stage_deadline_01.py`. Through POST /v1/chat/ask with `DMS_INSIGHTS_CALL_CAP=1`: off, the customer reads the `insights_call_cap:1` gap after one POST; on, the ranked retry goes out (two POSTs, each waiting more than 8 s), and the cap is not the stated reason. Unit: the reconfirm suggestion runs on the flag after two calls and stays empty off. 34 passed with `test_insights_budget_01.py`.
- **Not yet.** No cost budget: DMS has no per-call USD until the COST-STAMP baseline. Optional think leg and repair-only rungs are later STAGE-DEADLINE-01 parts. Not measured on the live stack.

## 2026-12-02 - CLARIFY-OWNER-01: a clarify card and a reconfirm token answer only their principal (#654)

- **Defect.** A `clarify_id` (`/v1/chat/clarify/pick`) and a reconfirm token (`/v1/chat/ask/confirm`) were bearer ids. The stores are process-global and keyed by id alone, so anyone holding one could pick or confirm, whoever they were. P2; P1 on a multi-company SSO install.
- **Fix.** The SSO middleware binds `tenant_id:user_id` (`dms_core.request_owner`) next to the principal. `clarify._save` and `reconfirm._save_pending`, the only writers, stamp it. `peek_clarify`, `resolve_pick`, `peek_pending` and `take_pending` treat another owner's entry as unknown: the existing 404 `clarify_unknown` / `reconfirm_unknown`, and the card or token is not consumed. With SSO off nothing is bound, the owner is None, and nothing changes. The executor still does not import `dms_api`.
- **Routing.** prd-agent intake: BUILD_NOW under dms#654; the reconfirm half also touches dms#369. The principal comes from #267/#634. The ledger row goes to D to number.
- **Tests (local, Windows).** `tests/test_clarify_owner_01.py` (5): another user and another tenant get 404 while the owner's pick still returns 200 with its rows; an anonymous caller cannot see an owned card; a reconfirm token answers only its owner and is consumed only by the owner; SSO off keeps both bearer ids. Neighbours (askback pick, clarify, SSO auth, gov console, reconfirm): 58 passed. ruff clean.
- **Not covered.** The grant-askback token store (`grant_askback._PENDING`) has the same shape and is not bound here.

## 2026-12-02 - MEASURE-ARMED-01 (part c): ablate dispatches the FDE pack (#638, #647)

- **What.** Scripts and tests only. `ablate.py --packs fde` reads the 90 questions from every `tests/fde_scenarios/*/questions.yaml` (a repeated id refuses), checks them against the eval exclusion file like the 52, and runs each arm through `foreign_armed.py --pack fde` instead of grade52. The `ai-first` arm is a grade52 profile and is refused for `fde` before any run.
- **Why.** Lets one driver run the curated 52 and the FDE 90 with the same arms, repeats and budget.
- **Tests (local, Windows).** `test_ablate.py` (4 new) and `test_foreign_armed.py`: 32 passed. ruff clean. No live run here.

## 2026-12-02 - ASKBACK-DIFF-01: ask back only when the readings disagree (dms#654, F-TBD-66)

- **Flag.** `DMS_ASKBACK_DIFF=1` (digit 1 only, default off), with `DMS_ASKBACK_SPECIFIC=1` for probed readings and `DMS_AI_INTENT=1` for the model verdict. Flag off is unchanged.
- **Execution contrast.** `askback_diff.agreement` hashes each probed reading's result set (order- and alias-blind). Two or more readings with values and one hash are one answer: it is served through `validated_sql_reason` with the first reading's rows, badge L2_VALIDATED, assumption `askback_diff:agree`. Different hashes keep the pick card and say so. Empty or all-null probes are never agreement (CLAUDE.md rule 12) and keep the ask-back.
- **Verdict over word rules.** With a verdict for the turn, its `kind` decides vague in `scale_miss.begin` and `generative_ask`; `vague_question`, `_phrase_hold`, the predictive word rule and the keyword routes are bypassed, not deleted (deletion waits on AMEND-F-TBD-19 Q2, EPIC-006). No verdict (flag off, model call failed): today's gates.
- **Clarify context.** Under the flag the clarify schema slice is 24 tables / 12 columns / 8000 chars, with the tables the verdict names first. Flag off keeps 6/6/2000 in name order.
- **AI_CLARIFY / SCALE_MISS.** Under the flag the probed ask-back is the one ask-back; `clarify_before_sql` stays off while SCALE-MISS generates first.
- **Tests (local, Windows).** `tests/test_askback_diff_01.py` (10). Neighbours (askback pick/gate, bird askback specific, clarify, scale_miss, forecast intent): 87 passed. `test_deadline_askback_01::test_flag_off_deadline_envelope_matches_the_parent_exit` fails locally on this branch and on its base 2deffab3 alike (3 s deadline on this laptop); CI decides it. ruff clean, rule_inventory 165.
- **Not verified.** No live run. Readings come from the model only; the union with clarify and sql_vote readings and a model-written "what differs" sentence are follow-ups.

## 2026-12-02 - LEARN-PICKS-01: a confirmed pick becomes Space context, never an answer on its own (#652, F-TBD-67)

- **Flags.** `DMS_PICK_MEMORY` and `DMS_VQ_SKELETON`, digit 1 only, default off. Flag off is unchanged.
- **Keep the pick (`DMS_PICK_MEMORY`).** A reading the user picked on `/v1/chat/clarify/pick` that ran is kept for that Space only (no Space, no memory). It is stored in two places. (1) The verified-question store, provenance `pick_confirmed`, stored like a proposal so a steward's row is kept. It is never replayed, and it is a few-shot example only while the flag is on. (2) An ontology proposal through the real proposal store (`onto_data.store_proposal`, status `proposed`, never served) when the reading is one aggregate over one table. It is a measure carrying the chosen meaning, the filter and a literal-masked SQL skeleton, for a steward to confirm (dms#283). Other readings are not filed, and the stamp says `pick_memory:definition_not_filed`.
- **Use the pick.** On a later ask of the same question in the same Space, the probed reading whose SQL matches the remembered pick is served instead of asking again. The model wrote it this turn, it ran this turn, it passes `validated_sql_reason`, and it must return values (rule 12). It is L2_VALIDATED, never certified, and the text names the pick. Any other Space, or no match, still asks.
- **Both exclusions.** `skills_quarantine` filters every store read and write. The #716 eval-question exclusion applies to pick rows on write and read whether or not `DMS_FEEDBACK_LEARN` is on. A named hash file that cannot be used drops every pick row and refuses every pick write.
- **Skeleton ranking (`DMS_VQ_SKELETON`).** Few-shot ranking masks each stored question's own table names, column names and literals, so an example is chosen for its shape. Only the stored side is masked: masking the asked question would add a question-text rule site.
- **Tests (local, Windows).** `tests/test_learn_picks_01.py` (11), including the end-to-end pick through the route followed by the repeat ask served from memory. ruff clean, rule_inventory 165.
- **Not verified.** No live run. The held-out score (120 learn / 52 held-out, DMS_EVAL_QUESTION_HASHES_FILE = the 52) runs through `ablate.py`, which already refuses without the hash file; it was not run here. A model-written definition (role reason) is a follow-up; v1 stores the reading text the model already wrote.

## 2026-12-02 - MEASURE-ARMED-01 (part b): FDE pack on the armed path (#638, #647)

- **What.** Scripts and tests only. `scripts/verify/foreign_armed.py --pack fde` runs the in-repo `fde_scenarios` 90 (80 answerable / 5 clarify / 5 refuse) through the real in-process ask path, the same way `grade52 --armed` does. It writes grade52's own artifacts (`grade52.armed.jsonl` with `{id, env, served, timings}`, and `grade52.json` with `cases[{id, bucket, abstain_code}]`), so `gate_cost join` and `ablate` read them unchanged.
- **How.** Each company lands as a SQLite source through the product `ingest_source_database` (kind sqlite) into one scratch warehouse, one Space per company. No live postgres is needed. `fde_scenarios.armed` gains an optional `on_ask` callback; its CLI and existing behaviour are unchanged.
- **Buckets.** `judge_live` supplies the verdict, mapped in grade52's order: WRONG (REFUSAL_WRONG on clarify/refuse items), RECONFIRM, CLARIFY, CORRECT, then ABSTAIN or REFUSAL_OK. A question with no envelope blocks the run (exit 3, failed capture kept).
- **Why.** The plan's "FDE 42" pack is not in git (#647). The 90 is the reproducible FDE pack and is labelled as such.
- **Tests (local, Windows).** `test_foreign_armed.py` (11), with `test_fde_scenarios_01`, `test_gate_cost` and `test_ablate`: 38 passed. ruff clean.
- **Not verified.** No live run against Cortex/OpenVault. SQLite landing fidelity against the real engines is what `fde_scenarios --fidelity` measures; that was not run here. ablate dispatch for this pack follows after dms#720.

## 2026-12-01 - MEASURE-ARMED-01 (part a): ablate and gate_cost ready for the armed run (#638, #647)

- **What.** Scripts and tests only; no product code. `ablate.py` adds profile arms (`DMS_A+DMS_B`; the live launcher is `DMS_AI_FIRST+DMS_ASK_ENGINE_LAKE+DMS_QUALIFIER_AI`), `--runs N` repeats with a noise band (min-max correct per arm), and a budget estimate sized to each pack.
- **Eval exclusion fails closed (dms#716).** Before the first ask, `ablate.py` refuses unless `DMS_EVAL_QUESTION_HASHES_FILE` names readable sha256 lines, the checkout reads it (`feedback_learn.question_hash` exists), and every pack question is in it. This holds whatever order #716 and this PR land in. `--dry-run-no-exclusion` runs anyway and marks every row unquotable.
- **gate_cost rows.** Each row now carries the DMS served model, `wall_ms`, `cost_usd` with `cost_status` (`cost_unknown` is never shown as 0 until COST-STAMP-01), and a class (`context_miss`, `non_answer`, `timeout`, or the gate). The table prints `NOT SAME MODEL` when raw and DMS were served by different models. `raw --role` sends the control through a named OpenVault role and records it on every row.
- **Why.** The 2026-12-01 dry run on dms 0292dedc showed the raw control served by Claude while DMS generate was groq or unattributed. A gate cost is only meaningful when both arms take the same route.
- **Tests (local, Windows).** `tests/test_ablate.py` and `tests/test_gate_cost.py`: 29 passed. ruff clean.
- **Not verified.** No armed run yet; it waits for dms#716 in main.

## 2026-12-01 - DMS-OV-WAIT-01: one OpenVault client with deadlines, Retry-After and bounded threads

- **Why.** OpenVault will queue requests when the shared provider accounts are busy (Netie-AI/OpenVault#201). Before this, two DMS model calls had no timeout at all, the AI floor retried a 429 four times with no wait, a busy OpenVault was reported as unreachable (Ready) or as HTTP 400 (Studio Create), and every refused ask started a new gap-drain thread.
- **One helper.** `dms_core/ov_chat.py` `post_chat` is the `ao_vendor` resilient transport moved down to `dms_core`, not a third client. It sends `X-OpenVault-Max-Wait-S` (whole seconds left on the ask deadline, else 120), uses a timeout of that wait plus the call site's upstream budget with a 5 s connect, reads `error.type`, `limited_by` and `Retry-After`, retries a 429 or parked 503 only when `Retry-After` plus 0-20% jitter fits the time left (at most 2 retries), and never retries 400, 401, 402, 403 or 422. A 402 `openvault_ask_budget_exceeded` is a typed budget stop. `X-OV-Ask-Id`, `X-OV-Ask-Budget-Usd` and `X-OV-Escalate` go out only when a caller passes them.
- **Call sites.** grain_ai, qualifier_ai, shape_check, chart_spec, join_repair, ai_floor_direct, create_generator, ready_flow and `ao_vendor` ov_client all send through it, each with its own `role` unchanged. The ask binds its deadline for every call. Busy is `ov_busy` with retry seconds: the AI floor and grain abstain and the qualifier reconfirms with "The AI service is busy, retry in N s.", Ready answers 503 `ov_busy` with `Retry-After`, Studio Create answers 503 `ov_busy` with `Retry-After`. The AI floor stops on busy instead of spending its next attempt.
- **Threads.** onto_gap drains on two fixed daemon threads with a 64-entry queue. `ao_vendor` description workers keep the bound client and deadline. The AO compile route always has a total deadline (300 s default) and never sleeps past it.
- **Cortex leg.** The Insights generate post carries `X-Deadline-Ms` with the ask's remaining time. Forwarding it to OpenVault is Netie-AI/Cortex#496.
- **Wait cap.** The `X-OpenVault-Max-Wait-S` header never exceeds 120 s (OpenVault's own clamp), and one send never runs past the caller's deadline plus the upstream budget. `ai_floor_direct` now needs an `ov_` key, as every other call site does.
- **Tests.** `tests/test_ov_wait_01.py`. No flag. Stub 52 not run. Not PASS.

## 2026-12-01 - FEEDBACK-LEARN-01: eval questions never see their own saved example; a broken example is quarantined (dms#652)

- **Change.** `DMS_FEEDBACK_LEARN=1` (digit 1 only, default off) adds two guards where the verified-question store hands rows to an ask (few-shot retrieval and exact replay, `verified_queries._learn`). The store already keeps SQL, never a result, and every replay is executed live; a test now pins that the served rows are the fresh submit rows.
- **Eval exclusion.** `DMS_EVAL_QUESTION_HASHES_FILE` names a file of sha256 hashes of eval-pack questions (normalized as the store normalizes). A stored example whose own question is in the pack is neither replayed nor shown as an example. Named but unreadable, empty or malformed fails closed: no stored example is used. The match is on the stored question, not the asked one, so it is not a word rule.
- **Report.** `scripts/feedback_leakage_report.py --pack <yaml> --warehouse <lake> --write-hashes <file> --out <json>` lists, per pack question, what the store would hand the ask with leakage on and off, and writes the hashes file the scored run uses. Calls no model.
- **Quarantine.** A stored example whose SQL no longer passes EXPLAIN on the Space's DuckDB lake is recorded in `main._verified_quarantine` (asset, reason `explain_failed`, the error line) and never used. Other dialects are kept as today.
- **Not yet.** "Fix it" as a definition proposal waits on the feedback buttons (UX-FEEDBACK-01, dms#604). The model-scored on/off run needs the live stack. Style memory is DECK-STYLE-01.

## 2026-12-02 - ASKBACK-PICK-01: every ask-back reading is a button, and only the picked reading's stored SQL runs (dms#654 P8)

- **Change.** `DMS_ASKBACK_PICK=1` (digit 1 only, default off; needs `DMS_ASKBACK_SPECIFIC=1`) turns the specific ask-back into one clarify card: up to 3 probed readings, each with `reading_id`, `label`, `row_count` and up to 3 `preview_rows`. Each reading's SQL is kept server side under the clarify id with a sha256. `POST /v1/chat/clarify/pick` with `{clarify_id, reading_id}` runs that SQL through `validated_sql_reason` and the compiled-SQL check (the same path a reconfirm Yes takes); `{clarify_id, text}` re-enters the ask path as one new question. The client never sends SQL: extra fields are ignored. The pick card is the only confirm (no reconfirm Yes/No on top). Flag off: unchanged, reading 0 is still the only reading Yes can run.
- **Fixes (flag-independent).** Every clarify reading now also carries `reading_id` and `label` (the names the UI parser reads), next to `id` and `text`. A value-match clarify card is now stored, so a pick on it re-asks the picked reading instead of a 404 `clarify_unknown`.
- **Gate.** Free text on the pick route is a new question, so `compliance_gate` now gets that text as `question` (before, it saw only the clarify id). A denied re-ask is a 403 before any ask runs, and the card stays pickable. A reading pick sends `reading_id`, never SQL.
- **Tests.** `tests/test_askback_pick_01.py`: pick reading 2 over the route and assert the rendered text and rows; forged SQL in the body is ignored; a tampered stored reading does not run; a card picks once; free text re-asks; flag off keeps the reconfirm card; value-match pick resolves. `tests/test_askback_pick_gate_01.py`: the gate sees the free text; a denied re-ask runs nothing.

## 2026-12-01 - FORECAST-INTENT-01: a model intent verdict replaces the forecast word rules (dms#639)

- **Bug.** `_PREDICTIVE` (demo_ask) and `_FORECAST_ASK` (envelope) are word rules. "Shipments per expected arrival month" read as a forecast because of "expected", so sp087, sp089 and sp090 abstained (172 pack at 77fcad37).
- **Change.** `DMS_AI_INTENT=1` (digit 1 only, default off): one OpenVault call, role `reason`, reads the question with the granted tables' column names (no cells) and returns a typed verdict `{kind: history|forecast|what_if|diagnose|vague, measure, grain, horizon, tables, history_question}`. Only forecast and what_if are forward. A forward verdict gets an honest reply that names the closest history question as a reconfirm, and no figure, until the forecast tool lands. A verdict naming an ungranted table refuses. A missing or invalid verdict falls through to the word rules unchanged. The verdict is cached for the turn, so the envelope's history-pad check reads it without a second call.
- **Hook.** New modules `loop_call.py` (one typed OpenVault call, shared by the loop steps), `ask_intent.py`, `ask_loop.py` (`loop_turn`, the single call site in `Executor.live_ask`, wraps the live ask). `_is_predictive` and `_forecast_history_pad` consult the verdict first; no new word-rule site.
- **Tests.** `tests/test_forecast_intent_01.py` with a fake OpenVault: the regexes are replaced by raising stubs and never run when a verdict exists; the forecast reply, the ungranted refusal and the history path (rows served from AI SQL) are asserted on the envelope text and rows, including through `POST /v1/chat/ask`. Flag off sends nothing.

## 2026-12-02 - JUDGE-REASON-01: a QUALIFIER_AI ask-back always names why

- **Bug.** A2's live 52 on the VM (dms 7731396, dms#638) had 14 ask-backs on answerable questions, all reading `unspecified`. Some were the generic "Confirm whether this SQL answers the question." on one-word rephrasings. The judge call had failed (transport error, OpenVault 429 or 401, or an unreadable reply), and `review_candidate` turned the failure into a question about the SQL. Its code was dropped, so the envelope's `abstain_reason` fell through to `unspecified`.
- **Fix.** A failed call is `judge_unavailable:<code>` (for example `judge_unavailable:ov_http_429`). An unreadable or empty reply is `judge_unparseable`. In both cases the text says the check could not run. A real verdict is `qualifier_ai:not_honored`, `qualifier_ai:unsure`, `qualifier_ai:fix_refused` or `qualifier_ai:note`. `_reconfirm` writes the code to `abstain_reason`. `reasonCopy.ts` has plain copy for `judge_unavailable`, `judge_unparseable` and `qualifier_ai`. Flag off (`DMS_QUALIFIER_AI` not the digit 1) never reaches this code.
- **Tests.** `tests/test_judge_reason_01.py` goes through `POST /v1/chat/ask` and asserts on the envelope: a 429 judge, an unreadable reply and an unsure verdict each give their own `abstain_reason`, no rows, no values and no SQL, and the text never contains the generic confirm. All three fail on the old code.

## 2026-12-02 - ASKBACK-PICK-01 (part 2): a judge's readings become the same pick card (dms#654)

- **Change.** `askback_specific.offer_readings(env, *, question, readings, warehouse, grantable, dialect, space_id, session_id)` takes a judge's model-written readings (`{text, sql}`, as agreed with lane A1 for the QUALIFIER_AI ask-back). Each reading is probed read-only, and any that fails the compiled-SQL check or errors is dropped. With `DMS_ASKBACK_PICK=1` and at least one runnable reading, it returns a copy of `env` carrying the pick card; the caller's text and reason code are kept. With the flag off, or no runnable reading, it returns `env` itself unchanged. No caller is wired in this PR; A1 adds the one judge call site.
- **Tests.** `tests/test_askback_pick_01.py`: flag off is a no-op; nothing runnable returns env; a judge reading becomes a button, the write reading is dropped, and picking reading 2 over the route serves its rows.

## 2026-12-01 - JUDGE-FIXED-SQL-01: the verifier's corrected SQL runs without a second generate call

- **Bug.** Live on the laptop stack, "Which SKU had the highest outbound cost?" took 90 s and was not served. Claude, as verifier, found the SQL dropped tied SKUs and wrote the fix, but DMS ignored it and asked the generator for new SQL: a second 30 to 60 s call that ran past the deadline. The buyer got their own question back as the "closest answerable question".
- **Fix.** The verifier returns `fixed_sql`, the complete corrected SELECT. DMS tries it first. It passes the same structural and grant checks as any candidate, then a second verdict, before it runs. The generator repair runs only when the verifier gave no fix, or when its fix fails those checks.
- **Tests.** `tests/test_judge_fixed_sql_01.py` through `_submit_validated`, asserted on the envelope: the fix is served with every tied row and no generate call; a fix that reads an ungranted table never runs; a fix the second verdict rejects is not served; no fix falls back to the generator. The first fails on the old code. The 33 existing qualifier tests pass.
- **Live (laptop, Claude Opus via OpenVault role `reason`).** On the tie-dropping SQL the verifier wrote the fix in 9.5 s and approved it in 6.1 s; the served SQL returns every tied SKU and excludes empty SKUs.

## 2026-12-01 - ACT-03: governed actions on AmendPage, rebuilt on main 22066571 (#489)

- **What.** UI only, on top of ACT-01 (#484) and ACT-02 (#488) as merged. AmendPage probes `GET /v1/amend/actions/types`; only a 200 (server `DMS_ACTIONS=1`) renders `Governed actions`: a typed propose form, an `ActionCard` per pending action (field diff, required approval reference, Decline), receipt panels, recent decisions with Propose revert (a new proposal, never an apply), current overrides. Probing and off render main's AmendPage byte for byte; an action-kind row keeps the legacy Confirm while off.
- **Proof.** `ActionReceiptPanel` says "Applied" only when status is applied, verified, one row changed, the write executed, a ledger entry id exists, the hashes differ and `chain.ok` is true; otherwise it names the defect. An apply answered 5xx with no route code, a dropped connection or an unreadable body is `outcome_unknown` and locks the card. Every ACT-01/02 refusal code has one sentence, pinned to `tests/fixtures/actions/act02_refusal_codes.json`, which `tests/test_act_03_refusal_fixture.py` pins to the route source on main (including `ledger_entry_reused` and the PII-withheld rule 12 body).
- **Rebuild.** The October branch carried ACT-01/02 through merge commits. Rebuilt from `origin/main` by cherry-picking the ten ACT-03-only commits; no route or core file changes (main's `actions.py` already has every ACT-02 fix). The flag-off fixture is re-rendered from main `daf0632a`'s AmendPage (main changed the page copy since `58fcaa5`; the file is unchanged through `22066571`). The eight ACT-03 vitest files join the CI vitest step.
- **Flag read (CI fix).** On the first rebuilt head the flag-off sell walk failed: AmendPage probed `GET /v1/amend/actions/types` on every load (a 404 while off; the walk's catch-all answered 200 `{}` and GovernedActions threw `proposals.filter is not a function`). `GET /v1/features` now carries `actions` (`DMS_ACTIONS`, digit 1 only) and AmendPage probes the registry only when it is true, so flag off sends nothing under `/v1/amend/actions` (the sell walk asserts it). The four list reads refuse a non-list 2xx as `server_error`. `/v1/features` gains the `actions: false` key while off; AmendPage markup is unchanged.
- **Tests (local, Windows).** The eight ACT-03 vitest files 84 passed; `tsc --noEmit` clean; the six ACT pytest files 109 passed against a throwaway Postgres 16 (the CI pytest shards skip `tests/control_plane`); ruff, lint-imports clean; `tests/test_features_read_01.py` 3 passed.
- **Not verified.** Live visual check in a browser. DR-0008 is still Proposed. Not PASS.

## 2026-12-01 - SCENARIO-PLAN-01: a typed plan of readings, scenarios and alternatives before any tool runs (dms#648)

- **Change.** `DMS_SCENARIO_PLAN=1` (digit 1 only, default off): one OpenVault call, role `reason`, returns `PlanV1 {readings[{text, measure, filters, grain, why}], readings_differ, intent, scenarios[{base|upside|downside, driver, change}], alternatives[{path, tools, est_tokens, est_usd, expected_confidence}], chosen, ask_back_if, tables}` before any SQL. Paths are an enum (verified_example, semantic_metric, ai_sql, forecast_tool, external_data, codegen); confidence is 0 to 1.
- **Ask-back.** When the readings differ and two or more name a measure, the user gets one card that lists them, on the existing clarify block (`save_question_readings`, `/v1/chat/clarify/pick`). A reading with no measure is never offered (dms#620). A picked reading is re-asked and is not asked back again.
- **Safety.** A plan that fails the schema, or a failed call, falls through to today's path; it never blocks an answer. A plan naming an ungranted table refuses. Scenarios carry drivers, never figures; the forecast tool computes them.
- **Envelope.** The plan rides on the served answer as `plan_v1` (and on the forecast reply and the ask-back card). Hook: inside `ask_loop.loop_turn`; no shared file changed.
- **Tests.** `tests/test_scenario_plan_01.py`: served rows and text with `plan_v1`; seven malformed plans still serve the rows; ungranted refusal text; the ask-back card text and a pick through `POST /v1/chat/clarify/pick` that serves rows without a second card; generic readings are not offered; forecast scenarios. Flag off sends nothing.

## 2026-12-01 - CHEAP-PATH-01: the cheapest rung that is sufficient and proven (dms#649)

- **Change.** `DMS_CHEAP_PATH=1` (digit 1 only, default off) picks where the ask starts on the ladder: rungs 1-2 (the `exact` lane: a user-confirmed verified query or a governed metric, re-executed live through Cortex submit, no model), rung 3 (the `generative` lane: live AI SQL with its repair loop), or today's product path.
- **Choice.** The Cortex OSR band, read over HTTP (`CortexClient.engine_osr`, `POST /api/engine/osr`): `known` with a proven winner starts at rungs 1-2, `open` starts at rung 3. Without a band, the SCENARIO-PLAN-01 `chosen` path decides when its confidence is at least 0.6. Otherwise today's path. A lane the caller named (`ask_path`) is never overridden.
- **Checks.** A rung serves only when it is not abstained, ran a query, returned rows and did not ask back. A failed governed rung climbs to AI SQL and records why.
- **cost_v1.** Every turn with the flag on carries `cost_v1`: start and why, OSR band, rung served, `counts_as` (rungs 1-2 are `rule`, so grade52 can show the split did not move toward rule), each climb, and each loop call's OpenVault stamps (`tokens_in`, `tokens_out`, `est_cost_usd`; never the model or provider), with the plan's estimate beside it. The action-value table (V(s,a,g)) is not read yet: Cortex serves it per goal, not per question family.
- **Tests.** `tests/test_cheap_path_01.py`: a proven-winner family serves governed rows with no model call; an open-set ask serves AI SQL rows; a failed governed rung climbs once with its reason; the plan decides without a band and `cost_v1` equals the OpenVault stamps; a caller's lane is kept; flag off reads no band.

## 2026-11-30 - Accuracy levers on the AI floor, flags off

- **Flags.** `DMS_SELF_CONSISTENCY`, `DMS_VALUE_LINK`, and `DMS_LEARNED_MEMORY` are off unless the value is the digit 1. They hook main's `run_floor` (the run_sql harness). Off, the prompt, the calls, and the envelope are main's.
- **Self-consistency.** After a first miss, or when the model sets `ambiguous`, three diverse prompts run once. A majority that meets the SQL-vote bar is served from its executed rows. Results that ran and disagree abstain with no figure. When nothing ran, the floor keeps its repair and escalate steps. No temperature is sent or claimed: Insights rejects the field and the direct floor pins 0.
- **Value link.** Distinct values and ranges come only from positively cleared columns; a dob or salary range is not read. The profile cache is keyed by file, grants, and dialect, so a narrower Space never sees another Space's values. The tie flag is per ask.
- **Learned memory.** A Yes binds the exact question, the intent, and the asker. One intent re-runs live. Two intents pick no SQL: both reach the model as examples. A Fix must come from the answer's Space and its rows go through the fail-closed mask. The Yes and Fix routes call `compliance_gate` in the route body; the helper failed the boundary invariant. In-process store only.
- **Measured.** Scripted delta only (`scripts/verify/accuracy_levers_delta.py`), not a live model. Stub 52 not remeasured on the merge. Not PASS.


## 2026-12-01 - DMS-ML-01: review fix round (Claude)

- **Grants.** A run takes `space_id`. Granted tables come from `Executor.grantable_tables`, the ask path's resolver. The planner sees only those tables, without PII columns. `check_sql` gets only those tables. A column the PII classifier (`dms_core.pii.column_is_pii`) names is refused in the SQL and in the result. An unknown Space grants nothing.
- **Grain.** "Aggregated" meant any aggregate anywhere: a GROUP BY over employee, email, salary and tenure returned 200 rows. Now the outermost SELECT runs with `COUNT(*)` added, and every result row must cover at least 5 source rows (`row_level_grain`). A top-level UNION or a bare `*` is refused. Cards keep error counts and quantiles, not per-row residuals or class labels.
- **Runs.** A run is read back only by the actor and Space that started it. At most two run at once (a third POST is 429). A run past 120s reads as failed `time_budget` and its late result is dropped. The thread is not killed.
- **Wiring.** `dms_executor` exports the run functions, so import-linter sees the edge. `numpy` is declared on the executor.
- **Not in this round.** No Studio UI. The run reads `DMS_WAREHOUSE_DB`, not a Space's lake or SQL source. Planner and insights were not run against OpenVault. The Harborline proof was not rerun: its three per-order jobs group by `order_id`, which the grain rule would now refuse. Not PASS.

## 2026-11-28 - DMS-ML-01: modelling studio

- **Flag.** `DMS_ML_STUDIO` defaults off. Only the digit 1 turns it on. Off, `/v1/studio/ml` is not mounted and the ask path is unchanged.
- **Runs.** `POST /v1/studio/ml/runs` queues a job. `GET` reads it later. SQL must be one aggregated read. The provider sees a schema map, then metric JSON. Rows stay in the warehouse. A result is proven only when the selected model beats its baseline on held-out data. Training scores are not reported.
- **Scope.** Forecast, classification, regression, clustering. Reinforcement learning is a stored note, not a runner.
- **Deps.** `scikit-learn` and `pillow` on the executor. ETS is numpy. No statsmodels. No migration.
- **Proof.** Harborline small, four fits finished. Planner and insights were not run. Not PASS.

## 2026-11-28 - GENERALITY-HARNESS-01: one scoreboard, recorded slice in CI

- **Harness.** `scripts/verify/generality.py` grades by executing gold SQL through `scripts/fde/eval_pack.py`. The control row is one shot from `scripts/bench/bird/baseline.py` (role `sql`, same schema, no DMS). No second grader. Stored answer numbers are not read.
- **Rows.** DMS under each digit-1 flag profile, plus `control`. Live cannot flip a remote server's flags, so those profile rows are `not_run` and the one real DMS row is `dms:server`.
- **Columns.** correct, wrong, abstain, unsafe, rule-served (a failure), p50, p95, cost. `correct_alt` is stored and is not a pass.
- **CI.** Every PR runs the recorded offline slice and uploads `generality.json` and `generality.md`. The full packs are a `workflow_dispatch` job with a hard budget cap. `DMS_GENERALITY` defaults off. The slice is not a DMS measurement. Not PASS.



## 2026-12-01 - ANSWER-NUMBER-TEXT-01: a served answer reads 166061, not 166061.0

- **Bug.** Generated-SQL answers printed raw floats in the text: `sales_volume_kg=166061.0` and `700638.4700000001`. In the chat UI the figure link split at the decimal point (`166061` / `.0`). Seen live on the laptop stack.
- **Fix.** `_l2_envelope` formats each row value for the text only: a whole number drops `.0`, a value of 1 or more keeps 2 decimals, a smaller one keeps 4 significant digits. Rounding moves a figure by at most 0.005, inside the E4 cite tolerance (0.011), so the text still matches the rows. The rows keep the raw values.
- **Tests.** `tests/test_answer_number_text_01.py` on the served envelope: the text reads clean figures and is served, not abstained; the rows keep raw values. 2 of 3 fail on the old code.
## 2026-11-28 - READY-07: provider tool call, not stub query_sql

- **Fix round 2026-11-30.** Merged onto main's `run_floor`: the profile is now that harness with OpenVault as the compute, and the copied fallback loop and the `schema_for_ask` hook are gone (`DMS_BIG_SCHEMA` picks tables inside the floor). The OpenVault body declares the `execute_sql` tool with `tool_choice` auto, so a live model can call it; a bare SELECT in the content still reaches the floor. Each call keeps inside the floor's time slice. An ask-back that states a figure no query backs is not served (E9). Pre-execution prose is not put in front of the executed answer. The Playwright config moved to `playwright.sell-profile.config.ts` because main's Studio walk owns `playwright.sell.config.ts`.
- **Root cause.** Flag-on `/ask` called `_insights_compute_seam` (`packages/executor/dms_executor/__init__.py`, the sell-profile compute lambda) and read only `payload["query_sql"]` (`generative_ask.query_sql_from_payload`, used from `sell_profile._harness`). `grade52` `_Stub.compute_insights` (`scripts/verify/grade52.py`) returns recorded insights with no `query_sql`, so all 52 reconfirmed.
- **Path.** `DMS_SELL_PROFILE=1` now asks OpenVault `POST /v1/chat/completions` and runs the `execute_sql` tool argument through `run_floor` when that module imports, else the same floor loop. A bare insights `query_sql` is ignored. No `ov_` key and no fixture is a miss, not a figure.
- **Fixture.** `tests/fixtures/sell_profile/provider_demo.json` is a recorded provider response. `tests/test_sell_profile_provider_01.py` answers the 3 demo-warehouse questions from SQL executed on the warehouse. No live key. Stub 52 at `f7f3dac`: off correct=43 wrong=0 reconfirm=5 ai=0 rule=43; on correct=0 wrong=0 reconfirm=52 ai=0 rule=0. WRONG stays 0.

## 2026-11-28 - READY-07: Studio sell profile

- **Flag.** `DMS_SELL_PROFILE` default off, digit 1 only. On, Studio `/ask` skips the rule lanes and asks the model to plan, pick tables, write read-only SQL, check, and answer. Self-repair and OpenVault escalation use the existing route hint. A clarify block is a question plus options.
- **UI.** The card leads with the answer, then a chart from the result shape, with See SQL, See rows, and How I checked. Steps stream on the ask SSE with a breathing dot, elapsed time, and a short land animation. `prefers-reduced-motion` turns the motion off.
- **Stub 52.** `grade52 --main` at `0294d87`. Off: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. On: correct=0 wrong=0 reconfirm=52 ai=0 rule=0. The stub insights have no `query_sql`, so nothing is served. WRONG stays 0. Not PASS.
- **Rebase.** Calls `run_floor` when that module is present, and `big_schema.schema_for_ask` when that module is present. Neither file is edited here.
## 2026-11-30 - BIG-SCHEMA-01: index reads on its own connection

- **Index.** The schema index reads on a serving lease from the lake registry, as before. A raw read-only connection beside the lake made DuckDB refuse an ingest's read-write open (`different configuration`) instead of letting it wait. The CI `No open result set` came from test teardown: `close_lakes` zeroed the lease count while an index thread from the last test still held a lease, so the parent closed under the next test's cursor. The fixture now stops index builds around `close_lakes`.
- **Lease.** A serving `fetchone`, and an `EXPLAIN` that is not fetched, do not hold a lock across the next cursor. Tests stop the index before they drop the parent.
- **Check.** `test_second_serving_cursor_returns_after_fetchone`, `test_index_read_lets_a_waiting_ingest_through`.

## 2026-11-30 - BIG-SCHEMA-01: dialect name and measure-only prompts

- **Dialect.** `prepare_sql` and `pushes_aggregation` default to `SERVING_DIALECT`. The package no longer carries a second `"duckdb"` literal.
- **Measures.** A catalog with no column still sends its measures when they fit. The header-only SCHEMA is only when nothing is left to send. Space-scope asks keep `alpha_margin` and `beta_margin`.

## 2026-11-28 - BIG-SCHEMA-01: schema budget follows the model window

- **Flag.** `DMS_BIG_SCHEMA` is off unless the value is the digit 1. Off, the rule lane is unchanged. On, the model gets a retrieved schema slice, SQL runs in the database, and at most 200 rows come back.
- **Empty schema.** The ranker's 480-token cap turned a fitted Harborline prompt into a header-only SCHEMA once table descriptions were appended (`schema_context.py` pack). The default ask now reruns at one eighth of the OpenVault context window, or 4000 when OpenVault has not named one, capped at 8000. Names, then key columns, are kept before a prompt can go to zero tables.
- **Measured.** Harborline late/stock/region before: 6 tokens, recall 0. After: 1934/2230/2037 tokens, recall 1/1, 1/1, 2/2. 300-table ranker before: 2 tokens, recall 0/3. After: 1259 tokens, recall 3/3. Slice vs full catalog: 277 vs 15611. Stub 52 `--main` at `9ca11fe`, flag off and on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43. Not PASS.
- **Not behind the flag.** The no-empty pack runs with `DMS_BIG_SCHEMA` off. It changes only a prompt that used to be a header-only SCHEMA. On the 50-table Harborline lake (`seed_company.py --scale small`, connector descriptions added) main sent 6 tokens; the merge names tables at the default, 480, and 40 tokens. The AI floor keeps its 4000 budget. The direct floor sends its top table when one table is wider than the budget.
## 2026-12-01 - FDE-KIT-FIX-01: inspect and accuracy kits, kit.py runs the engagement kits

- **Bug.** `kit.py survey|connect|scan|budget|upgrade` wrote "not registered" SKIPPED reports although each module was in the tree, and `kit.py list` said the same. `upgrade --phase verify` could never PASS because K9.10 (inspect) and K9.11 (held-out re-run) had no module to call.
- **Fix.** `kit.py` hands each engagement verb to that module's own `main`. `list` prints their checks. `scripts/fde/kits/inspection.py` (verb `inspect`, K8) reads one DMS `/health` and checks a persistent Postgres control plane, Cortex contract routes and JWKS, the contract pin, OpenVault signing keys, and demo fallback off. `scripts/fde/kits/accuracy.py` (K5) asks the held-out pack on `POST /v1/chat/ask` and grades with `judge_live` from `scripts/verify/fde_scenarios.py`. The report keeps question ids and verdicts only.
- **Also.** In verify, a re-run with no WRONG count falls back to `upgrade.heldout_report`. Budget K7.04 skips an accuracy report whose cost is `unmeasured`, so a 0.0 placeholder is not read as a cost. The file is `inspection.py` because `inspect.py` replaced the standard library for every kit run as a script, which broke the scan kit. A test now refuses a kit module named like a stdlib module.
- **Live.** `kit.py inspect` against the laptop DMS (:8090): five PASS, K8.02 FAIL (in-memory Spaces, no `DATABASE_URL`). That is the expected verdict for that stack. Accuracy was not run live.
- **Flags.** `DMS_FDE_KIT` only. No product flag, ask-path or model change.

## 2026-12-01 - DR-0012: DMS is a governed harness; prompt guide; FDE agent kit

- **Frame.** Founder direction recorded in `docs/decisions/0012-dms-is-a-governed-harness.md`: the model reasons and writes the SQL and the answer; DMS builds context, prompts, tools, limits, the judge and the surfaces. CLAUDE.md gains a "Product frame" section and rule 15 is reworded to match. `handoff/RULES.md`, `.cursorrules` and `.cursor/agents/` carry the same frame. Appendix A inventories the hand-built mechanisms still on by default at `d7fcee1`. Q1 to Q4 are open for the founder. PRD ledger row F-TBD-19 is proposed.
- **Prompt guide.** `docs/PROMPT_GUIDE.md`: the shape, wording, request settings, tools, judge, skills and measurement for every DMS prompt, with a review checklist, sourced from Anthropic's official docs.
- **FDE.** `docs/fde/README.md` and the Claude Code project skills `.claude/skills/fde-deploy` and `.claude/skills/fde-ontologise`. They drive the existing kit and routes and stop at every human gate.
- **Code.** None. No flag, no default, no route changed. Stub 52 not run (docs only). Not PASS.

## 2026-12-01 - JUDGE-ASK-01: the judge fixes what it can and asks only about meaning

- **Seen live** (laptop, main 960ee67a, `DMS_QUALIFIER_AI=1`): for "Which location has the fewest transactions?" the verifier asked the user how ties should be handled, a fix DMS can make itself. A filter value that matched nothing told the user "a cited filter value is not in the granted column".
- **Prompt.** If the SQL can be fixed without the user (ties, sort order, NULLs, duplicates, units, a wrong column or join), the verdict is `not_honored` with the fix in `sql_fragment`, so the one repair runs. When rows tie, the fix returns every tied row. `unsure`, which asks the user, is only for unclear business meaning. Live: the tie requirement came back `not_honored` with a fix.
- **Reason text.** A filter value that is not stored names the column ("a filter value is not stored in shipments.site"). The value itself is still not echoed (`test_hallucinated_literal_is_not_served`).
- **Tests.** `test_qualifier_ai_literals_01` asserts the column-named reason on the envelope. The prompt has no unit test; the live trace is the evidence.

## 2026-11-30 - PII-DECIMAL-01: a decimal figure in the answer is never masked as an account

- **Bug.** Live on the laptop stack, "What share of all transactions were outbound?" was served as `outbound_share_pct=40.DMSMASK_account_01`. The free-text digit-run rule (`_DIGIT_RUN`, 10 to 16 digits, Luhn) read the 13 digits after the decimal point of `40.1119776044791` as a card number. About one long decimal in ten passes Luhn, so served figures were corrupted at random.
- **Fix.** `_DIGIT_RUN` skips digits that sit on either side of a decimal point (`(?<!\d\.)`, `(?!\.\d)`). A card number in prose, including one that ends a sentence, is still masked.
- **Tests.** `tests/test_pii_decimal_01.py` on the served envelope (`build_answer_envelope`): the live figure and a Luhn-valid 10-digit integer part stay visible (both fail on the old pattern); card numbers in prose stay masked. The five existing PII suites pass (80).

## 2026-11-30 - QUALIFIER-AI-RANGE-01: the stored-value check reads equality filters from the SQL

- **Bug 1.** With `DMS_QUALIFIER_AI=1`, every filter value the verifier cited had to be a stored value of its column. A date range has none, so correct "June 2026" SQL (`timestamp >= '2026-06-01' AND timestamp < '2026-07-01'`, or `EXTRACT(MONTH FROM timestamp) = 6`) was refused as "a cited filter value is not in the granted column", after Claude had judged it honored. Seen live on the laptop stack.
- **Bug 2 (rule 12).** The check looked up the value the verifier cited, not the value in the SQL. A verifier that cited `KL` let `site = 'Kuala Lumpur'`, which matches nothing, be served with a green badge.
- **Fix.** The values looked up are the ones the SQL compares the cited column to with `=` or `IN` (sqlglot). A range, LIKE, or function filter is not looked up. If the SQL does not parse, the cited value is looked up as before. The verifier prompt now asks the user only about business meaning, never how values are stored.
- **Tests.** `tests/test_qualifier_ai_literals_01.py` through `_submit_validated`, asserted on the envelope (badge, rows, text): a range and an EXTRACT filter serve; a stored equality value serves; an unstored `=` or `IN` value is not served even when the verifier cites a stored one. On the old code 4 of 5 fail. `test_qualifier_ai_01` still passes.
- **Live (laptop, Claude Opus as verifier, in-process on this branch plus OV-ROLES-01):** "total outbound quantity in June 2026" now serves; "SKUs moved through WH-A" no longer serves 0 (the SQL filtered `location_id = 'WH-A'`; the check sent it back, the repair joined `locations.location_code`, then the verifier asked one business question).

## 2026-11-30 - OV-ROLES-01: every role DMS sends is one OpenVault routes

- **Bug.** OpenVault answers 422 `openvault_unknown_role` for any role outside `sql`, `tool`, `reason`, `summarize`, `grain`, `ontology`, before a model runs. Three DMS callers sent roles it never had. `qualifier_ai` (BIRD-QUALIFIER-AI-01, `DMS_QUALIFIER_AI=1`) sent `sql_verify`, so the verifier never reached a model and every candidate became a reconfirm. `space_knowledge` sent `rank`, so model ranking never ran. The Create app harness defaulted to `create`. Probed on the laptop OpenVault: `sql_verify` 422, `reason` 200 served by Claude.
- **Fix.** `qualifier_ai` and the Create app harness default use `reason`, the role the other judges (`compile_honour`, `shape_check`) and `create_generator` use. `space_knowledge` uses `summarize`. No flag default changes.
- **Tests.** `tests/test_ov_roles_01.py` scans `packages/` for role constants and `*_OV_ROLE` env defaults and checks each against `_OV_ROLES` in `dms_core.create_generator` (fails on the old names: 4 failed). `test_qualifier_ai_01` and `test_create_app_01` now pin `reason`.
- **Not in this change.** Whether `DMS_QUALIFIER_AI` should default on is a measurement and founder question (AMEND-F-TBD-19), not this fix.

## 2026-11-30 - ASK-ENGINE-LAKE-01: check model SQL on the lake Cortex runs it on

- **Bug.** With no lake passed in (the live app), the generative ask ran EXPLAIN, the grant columns and the ontology load on `DMS_WAREHOUSE_DB`, the DMS fixture that `ensure_demo_warehouse` reseeds on every start. Cortex runs the SQL on `CORTEX_WAREHOUSE_DB`. When the two files differ (live laptop: Cortex `packs/dms` lake has `transactions.timestamp` and `locations.location_name`, the fixture has `ts` and `name`), correct Claude SQL was refused as `validate:explain:BinderException` and the customer saw the generic "cannot certify" sentence.
- **Fix.** `DMS_ASK_ENGINE_LAKE` default off, digit 1 only. On, an operator-set `CORTEX_WAREHOUSE_DB` that exists is the lake the generative ask checks. Off, or with no engine file, it is the fixture as before. Reads stay on the read-only serving cursor.
- **Tests.** `tests/test_ask_engine_lake_01.py`: flag off refuses engine SQL and submits nothing; flag on serves the engine rows with the figure in the text (fails with the old call site); only `1` turns it on; a missing engine file keeps the fixture.
- **Not in this change.** The time-qualifier honour check still refuses `timestamp >= '2026-06-01' AND timestamp < '2026-07-01'` for "June 2026" (`unhonored_qualifier:time_filter=month=june`). Cortex's `packs/dms` ontology and DMS's `ensure_demo_warehouse` still describe different columns.

## 2026-11-30 - DMS-CREATE-APP-01: data server binds a host address

- **Listen.** The judge data server binds the bridge gateway only when that address is local. On Docker Desktop the gateway is inside the VM, so the listen falls back to `0.0.0.0`. The sidecar still dials `host.docker.internal`. `DMS_CREATE_APP` stays off. Not PASS.

## 2026-11-30 - DMS-CREATE-APP-01: review fix round (Claude)

- **Timeout.** The app container is named, and the judge removes it before the sidecar and the network. Killing the `docker run` client on a timeout had left a model-written loop running, and the network could not be removed.
- **Not verified live.** No container runtime ran on the review laptop. On Docker Desktop (Windows, macOS) the bridge gateway is not a host address, so the judge fails closed with `runtime_missing`. `DMS_CREATE_APP` stays off. Not PASS.

## 2026-11-28 - DMS-CREATE-APP-01: runnable data apps

- **Flag.** `DMS_CREATE_APP` defaults off. Only the digit 1 turns the app routes on. `DMS_CREATE_APP_SALESFORCE` is a separate digit-1 flag.
- **Contract.** The provider returns a `dms.app/1` bundle. The backend reads through a generated DMS data client. Grants, schema names, and column types go to the model. Cell values and raw credentials do not.
- **Actions.** Confirm is a user route. Dry-run does not apply. Writeback uses the existing action framework when `DMS_ACTIONS=1`. Salesforce credentials come from the secrets port. The ontology connector is an unwired slot.
- **Chain.** A next step starts a doc, slides, or a Cursor research prompt. Context is a reference. A wider grant is refused. When `DMS_CREATE_CONTEXT` is on, the app uses `pack_sources` and `layout_blocks` from that hook.
- **Run.** The backend runs in a container with no host mounts, as a non-root user, on an internal network whose only peer is the DMS data proxy. No container runtime fails closed. The judge does not run generated code on the host. `SYSTEMROOT` is kept when the host set it. Live cost is summed. There is no per-run USD stop.

## 2026-11-30 - DMS-SKILLS-01: review fix round (Claude)

- **Git.** `SYSTEMROOT` is kept, so a public fetch works on Windows. A private repo still fails: no host credential reaches git. A work folder past 16 MiB stops the fetch.
- **Overview.** Text that spells `UNTRUSTED SOURCE` cannot close the wrapper early.
- **Google AI Overview.** Off by default. DMS ships no Google scraper. Which licensed source OpenVault fronts is a founder decision. Not PASS.

## 2026-11-28 - DMS-SKILLS-01 review: overview egress, git, MCP, cosine

- **Overview.** Create sends the session goal, not the model argument. A session toggle off does not fetch. The live POST stays on the OpenVault host. The text comes back as untrusted data.
- **Git.** Skill fetch sets an empty credential helper, refuses redirects, and ignores host git config.
- **MCP.** `google_ai_overview` is not an MCP tool. The steward route remains.
- **Ask.** Citations use the OpenVault embedder already on the ask path. Cosine is normalised.

## 2026-11-28 - DMS-SKILLS-01: skills library and Google AI Overview

- **Flag.** `DMS_SKILLS` defaults off. Only the digit 1 turns it on. Off, `/v1/studio/skills` is not mounted, Ask and Create keep the same bytes, and the store is not opened.
- **Library.** A public https skill is checked out at a commit SHA, scanned for secrets and dangerous scripts, and stored with its licence. Install does not grant. Ask, Create, and agents see a skill only after a steward grant. The provider runs it. DMS records the audit and does not echo a secret.
- **Documents.** PDF, DOCX, and Markdown are chunked. Embeddings come from OpenVault or stay unavailable. Citations are short excerpts.
- **Overview.** `DMS_WEB_INSIGHT` defaults off, digit 1 only. The tool `google_ai_overview` posts the question to a configured headless-browser endpoint. CI replays a fixture. No overview, no endpoint, or a rate limit is an honest empty citation. The query is the question only. The citation is not a measured figure.
- **Store.** JSON under `DMS_SKILLS_DIR`. No Alembic migration.

## 2026-11-30 - CREATE-STYLE-V2: review fix round (Claude)

- **Judge.** Flag on, the judge reads the document the style renderer builds, so a typed part (two_column, quote, any block type) is judged too. Rows on a part or chart with SQL stay the traced result. Flag off, the judge is main's: title, body, chart label.
- **Cells.** A DATE, BOOLEAN, DECIMAL or NaN from SQL renders as text instead of `bad_cell`.
- **Fit.** With no theme face file (CI, the appliance), a character is the larger of its DejaVu Sans Bold advance and 0.6em, plus 5%. With no face file at all it is 1.05em. The 0.62em guess is gone.
- **UI.** The Inter font, index.css stack and LeftNav mark are out of this PR: they shipped with the flag off. Not PASS.

## 2026-11-30 - CREATE-STYLE-V2: golden uses the no-font advance

- The snapshot is locked to the advance used when no face file is installed (0.62em, 0.72em bold, 1em for a non-ASCII glyph). A laptop with Inter no longer disagrees with CI. Not PASS.

## 2026-11-30 - CREATE-STYLE-V2: judged fields, measured fit, no style 500

- **Judge.** A figure in a top-level block, a part item, a caption, a label, or a chart series faces the same number check as body text. SQL rows stay the traced result.
- **Fit.** Line width is measured from the theme font file. A CJK glyph counts as one em. A line that is taller or wider than its box is `layout_overflow`. A two-line chart title sits above the plot.
- **Inputs.** Every block writes to the workbook. SQL NULL is an empty cell. A CSS font stack keeps the first real face, otherwise the theme face. `CreateError` is HTTP 400. Off, Create files stay as they are. Not PASS.

## 2026-11-29 - CREATE-STYLE-V2: reference slide grammars

- **Canvas.** Style-on slides are 1920x1080, margin 80, on the 8px grid. Docs are 800x1120. The default paper is white. Off, Create files stay as they are.
- **Themes.** `fluent-light`, `huawei-red` (red frame and I-bar), `cn-corporate` (blue I-bar), `research-note` (top band, serif), `minimal-art` (no cards, large figures), `frosted-glass`, `official-doc`. A brand `theme` name loads that file.
- **Blocks.** Cover, section, quote, agenda, timeline, process, SWOT, and a dashboard join the seven blocks. The model fills the slots. Short captions hug the line. A numeric table cell draws a bar from zero.
- **Not in this pass.** Native PowerPoint charts. The five unpublished palettes (morandi-gold, official-white, cinematic-blue, dark-graph, academic) have no source file here. Not PASS.

## 2026-11-28 - CREATE-STYLE-V2: professional faces and an open chart registry

- **Fonts.** Slides and the UI use Inter, then Helvetica Neue, then Arial. `research-note` uses Times New Roman, then Liberation Serif, then Tinos. `cn-corporate` uses Noto Sans CJK SC, then Source Han Sans SC, then Microsoft YaHei. Captions may be italic. The nav keeps a mark and sets the word in the sans stack. Preview uses the installed file, otherwise the next face in the stack.
- **Charts.** The model names a kind from the registry. `register()` adds a kind with no cap. The HTML file has one button per kind. A click redraws that chart from the same numbers. Off, Create files stay as they are.
- **Renders.** `DMS_STYLE_RENDERS` receives one PNG per layout page. CI uploads that folder. Not PASS.

## 2026-11-28 - CREATE-STYLE-V2: theme file inside Create

- **Flag.** `DMS_CREATE_STYLE` is off unless the value is the digit 1. Off, `render_artifact` is unchanged. There is no second `/v1/create` route.
- **On.** Create's `render_artifact` writes docx, pptx, xlsx, and HTML from `themes/pitch.json` and the layout blocks. A brand colour overrides the accent. The model's parts are copied. Sentences stay with the existing OpenVault Create call.
- **Hook.** `layout_blocks(kind)` is the list `create_context.layout_blocks` should return once DMS-CREATE-CONTEXT-01 lands. Off, that list is empty.
- **Blocks.** image beside a caption, image above a caption, two columns, a KPI strip, chart plus commentary, a full-width table, and a four-chart page. Excel keeps every row on Data and a formatted Summary sheet.
- **Tests.** `tests/test_create_style_v2.py` plus `tests/fixtures/create_style/golden.json`. Not PASS.

## 2026-11-28 - SCALE-01: one ask budget, one parse, bounded scans

- **Budget.** `DMS_SCALE_BUDGET` defaults off. Only the digit 1 turns it on. On, a model leg uses the time left on the ask deadline and is cancelled at that deadline. A suggestion call does not start once the budget is spent. Off, the leg timeout and the suggestion call stay as they were.
- **Parse.** The serving dialect is loaded at startup. A statement is parsed once per ask and cached by `(sql, dialect)`. Later gates copy that tree.
- **Lake.** `DMS_SCALE_LAKE` defaults off. Only the digit 1 turns it on. On, serving reads keep one read-only parent and a bounded cursor pool, and cursors set `memory_limit` (`DMS_LAKE_MEMORY_LIMIT`, default `1GB`) and `threads` (`DMS_LAKE_THREADS`, default 4). Off, the parent closes with the last cursor and those two settings are not applied, so another process can open the file. A 1GB cap can refuse a hash that previously ran; raise the env for that workload.
- **Budget tail.** With `DMS_SCALE_BUDGET` on, a model leg stops 2s plus the serving-lease reserve (0.55s) before the ask deadline. The suggestion call can still use the time that remains. `DMS_DEADLINE_ADAPTIVE` leaves the leg timeout alone.
- **Index.** A text column's distinct count is `approx_count_distinct`. A column that might still fit the cap is confirmed by an exact read of at most 501 values. A wide column is not hashed in full.
- **Smoke.** `scripts/verify/scale_smoke.py` times governed asks on a scratch DuckDB. CI runs it at 2000 rows. It does not open the demo warehouse.
## 2026-11-28 - DMS-GOV-01: manager governance console behind DMS_GOV_CONSOLE

- **Flag.** `DMS_GOV_CONSOLE` defaults off. Only the exact digit 1 turns it on. `true`, `yes`, `on`, and a padded ` 1 ` stay off. Off, `/v1/gov` is not mounted and the ask, ingest, and connect handlers return the same result they returned before.
- **Budgets.** A manager assigns each person a daily and monthly token or USD cap and ask, create, and connectors. The check runs before the model call. OpenVault has no per-user cap write (`GET /api/usage`, `GET /api/keys/quota`). DMS pre-checks and reads usage back. Routing stays in OpenVault. A USD-only cap stops the request when the events are unpriced. Token caps use `total_tokens`.
- **Spend and audit.** Per-user spend (tokens, cost, model) exports as CSV. Managers see who asked what, when, the SQL, the row count, the cost, and PII flags. Members get a refusal, not a blanked question. Display redaction is configurable.
- **Uploads.** Files and pasted text are scanned with vendored gitleaks rules (commit `5f6ec56`) and `dms_core.pii`. Policy is block, redact, or warn. The record is the uploader, the file hash, and the finding type. The secret value is not stored. Managers are alerted.
- **Studio.** The console renders only after `GET /v1/gov/session` answers and the actor is a manager.
- **Stub 52.** Not remeasured. The flag-off ask guard is a no-op. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-28 - DMS-CREATE-CONTEXT-01: chats, a questionnaire, or a project

- **Flag.** `DMS_CREATE_CONTEXT` defaults off. Only the digit 1 turns it on. Off, Create status stays `{"enabled": true}` when Create itself is on, and `/v1/studio/create/context` is not found.
- **Context.** The caller picks their own chats, a questionnaire (audience, goal, tone, length, data to include), or a saved project. A share lets another actor read that one item. The provider receives summaries, a schema and ontology map, and at most 8 result rows. An ungranted table is left out. `layout_blocks` stays empty until DMS-STYLE-V2-01 fills it.
- **Store.** Files under the existing Create store. No migration.

## 2026-11-28 - DMS-CREATE-01: Cursor v1, live cost

- **Cursor.** `POST /v1/agents` launches. `GET /v1/agents/{id}/runs/{runId}` polls until the run finishes. A repair is `POST /v1/agents/{id}/runs` on that agent. JSON artifacts download from the presigned URL with no API key. Each call waits 240 seconds and retries. No clock stops a run.
- **Cost.** No per-run token, step, or USD stop. The draft shows live cost. OpenVault 402 is the spend stop. Routing and the daily cap stay in OpenVault.
- **Slides.** A named slide range keeps the deck inside it. A chart group is not split onto slides that share a title. A narrative that describes a different layout is dropped. The cover rule sits under the measured title. A matplotlib legend sits outside the axis title, at 9pt.

## 2026-11-28 - DMS-CREATE-01: pages share one plan

- **Doc.** A heading starts below the previous block. A table header stays with its next row, above the footer.
- **Budget.** A named page count tells the model the section, chart, and table caps. One repair asks it to compact. The layout does not delete sections.
- **Slides.** pdf, html, and pptx use one page plan. Two charts share a page. A text-only first page is a cover. A text-only last page is a close. A half-width legend sits to the right of the axis title.

## 2026-11-28 - DMS-CREATE-01: charts sit under the heading

- **Doc.** Each chart is drawn under its own heading, at the bitmap's aspect. Rows are a table with a header. Headings are larger and bold. A section that does not fit is kept. After one condense, a doc that still overflows is not shown.
- **Slides.** Tick labels are 10pt. Data labels are at least 9pt. A slide holds two charts. The legend sits at the bottom.
- **Numbers.** The prompt and the rendered app write figures with thousands separators and no trailing `.0`.
- **Colour.** A generated palette colour is not both a near hue and a near RGB of one already chosen.

## 2026-11-28 - DMS-CREATE-01: slides stay on the page, type stays readable

- **Geometry.** Every text box is the slide width minus the margins. A long title grows (at most two lines) and the body starts below it.
- **Colour.** Pie wedges and extra series cycle a palette grown from the brand. Bar and column axes start at zero.
- **Type.** Body text does not go below 9pt. A one-page doc that still will not fit is trimmed, and the model is asked once to shorten it.
- **Doc.** A chart sits with its section. The table is the top rows, not every source row. Two tables with the same numbers collapse to one.
- **Deck.** An unreadable long deck is an outline, then groups of four slides. The prompt says every cited figure is copied from a result row.

## 2026-11-28 - DMS-CREATE-01: one page stays one page

- **Length.** A doc that asks for one page is one page, with charts scaled onto it. A named page count is that many pages. A deck is one page per slide.
- **Charts.** The model sets type, x, series, and labels. The file follows that spec. A long quarter-by-region table is drawn as one series per category. Axis numbers stay plain (`1,000,000`, not `1e6`).
- **Brand.** The logo and the title colour are drawn. PDF embeds the brand font (Calibri when that is the request). Slides have a footer, a slide number, data labels, and a fade.

## 2026-11-28 - DMS-CREATE-01: Cursor finishes once, derived numbers are computed

- **Cursor.** `POST /v0/agents` uses the 240 second timeout, then `GET /v0/agents/{id}` until FINISHED. The branch, the PR, and the artifact are what get judged. A miss does not launch a second agent.
- **Parse.** A wrapper whose `artifact`, `result`, `output`, or `summary` is the artifact is unwrapped. `{status:needs_review}` and `{tool:run_sql}` stay a shape miss.
- **Judge.** A difference of two result numbers traces, including a rounded one. A share is still checked only on the table the sentence names. A line-leading `2.` or `2)` is a list marker, not a figure. `$9.9M` and `5K` still have to match.

## 2026-11-28 - DMS-CREATE-01: schema in the prompt, files that keep the content

- **Prompt.** The plain system message states the JSON schema (kind, title, parts) and a short example. It does not say to call a tool. A parse or shape miss is one repair that sends the schema error back.
- **Files.** Pdf wraps and paginates, and chart images are matplotlib PNGs. Html is styled and formats numbers. Pptx draws every numeric series in the brand colours, with axis titles, five charts per slide and the rest on the next slide. Nothing is dropped in silence.
- **Judge.** A percent within one point of a multi-row ratio traces. K/M/B suffixes trace with rounding tolerance. A share claim is checked against the chart or SQL that sentence refers to. A one-row result is skipped. Chart rows are not cut at 40. A sliced part table says how many rows were shown.
- **Log.** `served_model` is kept. A served model from another family warns. `log.seconds` is the job, not the age of the session.

## 2026-11-28 - DMS-CREATE-01: plain OpenVault contract and real files

- **Contract.** OpenVault rejects `tools` and ignores a top-level `system`. The default body is a system message, a user message, and `max_tokens` (default 8000). `DMS_CREATE_OV_TOOLS` is the digit 1 only, and it is off. The timeout is 240 seconds. Spend reads top-level `est_cost_usd`.
- **Judge.** Thousands separators, currency, and percents trace as one number. A read-only multi-statement is repaired. A write still abstains. Each chart SQL is read-only, and a chart number must be in that chart's rows. A share claim has to match the computed shares.
- **Files.** Confirm writes pptx, pdf, and html. A doc whose request says one page is one page.

## 2026-11-28 - DMS-CREATE-01: OpenVault role is reason, slides skill is a deck

- **Role.** Prove-box OpenVault allows `sql`, `tool`, `reason`, `summarize`, `grain`, and `ontology`. Create sends `DMS_CREATE_OV_ROLE` (default `reason`). It does not send `create_generate`, `create_improve`, or `create_cursor_key`.
- **Cursor key.** `CURSOR_API_KEY`, or the DMS secret store when that env is unset. The key is not an OpenVault role and is not logged. Model routing stays in OpenVault.
- **Slides.** `create_skills/slides/SKILL.md` tells the provider pptx Skill to build the file: up to 5 labelled comparison charts on a slide, a human-language narrative, and numbers that trace to SQL.

## 2026-11-28 - DMS-CREATE-01: CI replays a recorded provider app

- **Fixture.** `tests/fixtures/create/provider_app.json` is the provider response CI replays through `generate`. Title Orders, cost 0.02. Not a live bill.
- **Budget.** The OpenVault daily cap is the budget. A 402 stops the run. `DMS_CREATE_MAX_TOKENS` and a tenant `max_steps` of 1 do not.

## 2026-11-28 - DMS-CREATE-01: a shown app scores at least the direct ask

- **Bar.** The Claude body is the direct ask (system prompt plus the same XML) plus tools and skills. A shown app is scored from `create_score.json` against those same words with the SQL and the citations removed. It is shown only when its points are at least that direct reading. A body that cites 18 from a granted row scores above a direct answer that cites 99999.
- **Studio.** The super guide is a field. A typed guide is saved on the tenant before the session opens.

## 2026-11-28 - DMS-CREATE-01: the provider generates, DMS governs

- **Harness.** `DMS_CREATE` stays off unless it is the digit 1. DMS does not build components. `dms_core.create_generator` is the shared adapter for this harness and the doc/slides writer. `claude_api` goes through OpenVault with a role, a system prompt, XML context, tool schemas, and adaptive thinking. `cursor_api` is `POST /v0/agents` with no model field. The Cursor key comes from OpenVault and is not stored.
- **Governance.** Tools (`run_sql`, `fetch_ontology`, `chart`, `render_doc`, `sign_request`, `save_artifact`) are JSON schemas with a per-tenant allowlist. Every call is validated, budgeted, and audited. Provider skills are `pptx`, `docx`, `xlsx`, and `pdf`, plus local `SKILL.md` folders picked by format. Prompts are versioned. Brand kit, templates, examples, and tool toggles are stored per tenant.
- **Edit.** A user picks a section and an instruction. The provider returns the change. Other sections stay. Every version is kept and can be restored. The judge checks the schema, the brand fields, numbers against SQL results, and secrets or PII, then asks the provider to repair once.
- **Measured.** Stub adapter: app title Orders, cost 0.02. Deck title Orders deck, cost 0.04. No live OpenVault key. Not a live bill. Not PASS.

## 2026-11-28 - DMS-CREATE-01: finish the app after one confirm

- **Build.** One cheap plan shows the estimate. The user confirms once. Every component is then built. A failed component is still retried once.
- **Stop.** The 8-step, 8000-token, and $1 caps are gone. OpenVault 402 stops the run. A runaway guard stops at 60 steps or `DMS_CREATE_MAX_USD` (default 10) and says so. Twice the estimate warns and the build continues. The outline is not shortened in silence.
- **Context.** The model gets the schema, SQL aggregates, and a sample of at most 20 rows. It does not get the raw table.
- **Measured.** Stub orders lake, no usage in the response: seconds=0.353159, tokens=null, cost=null. No live OpenVault key. Not a live bill. Not PASS.

## 2026-11-28 - DMS-CREATE-01: Create app behind a default-off flag

- **Flag.** `DMS_CREATE` defaults off. Only the digit 1 turns it on. Off, the status body is `{"enabled": false}` and the action routes are not mounted.
- **App only.** Studio shows Create app. Doc and slides are refused (`kind_required`). They belong to DMS-CREATE-02 in `packages/create_docs`.
- **Cost.** One `create_plan` call returns intent, an outline, and an estimate. The user confirms before any component is built. Each component is generated, checked, and kept. A failed component is retried once. The run stops on max steps (default 8), max tokens (default 8000), max USD (default 1.0), or OpenVault HTTP 402 `budget_exceeded`, and returns the pieces already checked. Tenant overrides live in `DMS_CREATE_BUDGETS`.
- **Meter.** Each streamed step carries tokens, USD, and steps. A missing count stays null. The log stores model, tokens, and cost only when the response included them.
- **Measured.** Stub orders lake, no usage in the response: seconds=0.299799, tokens=null, cost=null. Not a live OpenVault bill. grade52 was not re-run. Not PASS.
- **Base.** Rebased onto `fa0eeef` (#655). The READY-04 row below stays.
## 2026-11-28 - DMS-SIGN: load the signing key through the executor package

- **Import.** `load_sign_pems` used `dms_executor.manifest` directly. Import-linter only allows `dms_api.wiring` to import the `dms_executor` package. It now uses `dms_executor.ManifestMinter`, the same path as `load_vault_secret`.

## 2026-11-28 - DMS-SIGN: the single Alembic head is 0012_sign

- **CI.** `test_single_alembic_head` and the action-writeback demo expected `0011_space_bench`. The sign migration is the one head now. The single-head check stays.

## 2026-11-28 - DMS-SIGN: documents can be signed, disclosed, and stored

- **Flag.** `DMS_SIGN` is off unless the value is the digit 1. Off, `/v1/sign` is not mounted and the audit page renders no sign panel. On, typed, drawn, and uploaded signatures become a pyHanko PAdES. The tenant key comes from OpenVault (`signkey/{tenant}`, `signcert/{tenant}`). Tests use a self-signed cert that is not a production trust anchor.
- **Record.** Tables `sign_documents`, `sign_versions`, `sign_envelopes`, `sign_signers`, `sign_signatures`, `sign_audit_events`, `sign_disclosures`, `sign_access_log` (migration `0012_sign`). The hash chain is on `sign_audit_events` only. `ledger_ref` stays a pointer. `DMS_SIGN_LEDGER=1` writes a Cortex ledger pointer and does not copy the key.
- **Space.** `dms_core.signing.sdk.SigningClient` exposes `create_envelope`, `add_signer`, `sign`, `verify`, and `disclose`. Drafting never signs. A model actor is refused. This repo does not change Space.
- **Tests.** `tests/test_sign_01.py` signs a sample PDF and verifies intact, valid, trusted, and hash match. UI vitest covers the flag-off empty panel and the consent sentence.
## 2026-11-28 - FDE-KIT-01: launcher, engagement folder, report schema

- **Flag.** `DMS_FDE_KIT` defaults off. Only the digit `1` turns it on. Unset, `true`, `01`, and ` 1 ` exit 2 with `fde_kit_disabled` and write nothing. `list` works with the flag off.
- **Report.** `scripts/fde/report.py` is `netie.fde.report/1`. Markdown is rendered from the JSON. An empty check list is SKIPPED. A kit that raises is a FAIL check with the exception class.
- **Kits.** `run --stage all` calls `fde_pipeline` extract, profile, ontology, and pack. It does not copy those stages. Not PASS.

## 2026-11-28 - AI-FLOOR-01: direct floor record is not an envelope

- **Record.** `run_direct` returns `stopped`, not a served abstain dict. The dialect string is `SERVING_DIALECT`.

## 2026-11-28 - AI-FLOOR-01: seed a missing warehouse again

- **Seed.** `ensure_demo_warehouse` is the shared path again. A missing caller path, including a missing `DMS_WAREHOUSE_DB`, is seeded. The first call in a process still thin-reseeds. Library can open that file read-only.
- **Floor.** The ask uses `ask_lake`. An existing executing file is not reseeded. A missing custom path is not created by the floor.

## 2026-11-28 - AI-FLOOR-01: one run_sql call on the executing lake

- **Lake.** Schema and EXPLAIN use the file the query runs on. `ensure_demo_warehouse` creates a missing demo fixture and does not reseed an existing lake.
- **Loop.** `dms_executor.ai_floor.run_floor` is the provider tool loop. Tool name `run_sql` (`execute_sql` is the same call). A hit is one model call. A miss puts the failed SQL and the database error in the question, then `route_hint` escalate. The first failure is the abstain reason. The static schema prefix is the cache block and is not a POST field. Generate is capped at 8s, inside the ask deadline.
- **Live 7.** Not remeasured. The 3 binder abstains were EXPLAIN on the reseeded demo. The repair 422 was `sql_feedback` on the Insights body. The reported reason was the last `no_sql`. One generate used the 60s ceiling against a 33s deadline.

## 2026-11-28 - AI-FLOOR-01: seed the warehouse and keep the join columns

- **Warehouse.** Default live wiring leaves `Executor._warehouse` None. The floor now calls `ensure_demo_warehouse` before generate, same as the other lanes. Without that, every ask abstained `warehouse_missing`.
- **Schema.** The 480-token pack reserved measures and dropped the join columns, so ranking, freight, and monthly questions came back `no_sql`. The floor asks for a 4000-token schema that keeps those columns and the physical joins.
- **Stub 52.** `grade52 --main` at `2def3f4`. Off: correct=43 wrong=0 reconfirm=5 ai=0 rule=43. On: correct=0 wrong=0 reconfirm=52 ai=0 rule=0. Same split as `ce1cabd`. The stub still has no `query_sql`. median_ms=62. Not PASS.

## 2026-11-28 - AI-FLOOR-01: checked model SQL and live ask steps

- **Flag.** `DMS_AI_FLOOR` is off unless the value is the digit 1. Off, the ask is unchanged. On, fixed lanes are skipped. The model SQL is served only after grant, one read-only SELECT, EXPLAIN, and a column shape. One error is fed back, then `route_hint` escalate. No model id.
- **Stub 52.** `grade52 --main` at `ce1cabd`. Off: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. On: correct=0 wrong=0 reconfirm=52 ai=0 rule=0. `ai_floor` n=52 median_ms=61 max_ms=66 calls_max=3. The stub insights have no `query_sql`, so nothing is served. The median is that stub, not the live 15-18s. Not PASS.
- **Studio.** The existing ask SSE emits understand, find, fetch of a granted table, write, run, check, and escalate when that rung runs. The open step breathes. No timer advances a step.

## 2026-11-28 - Slim: suite on the rebase

- **Suite.** On the rebase onto `5b8da59`, `DMS_SKIP_CONTROL_PLANE_TESTS=1` and `DMS_DEMO_FALLBACK=0`: 5119 passed, 138 skipped, 34 xfailed. Control-plane tests skipped. Postgres was not started.

## 2026-11-28 - Slim: rebase onto 5b8da59

- **Base.** Rebased onto `5b8da59` (#656). READY-02 rows stay. That merge did not switch the ask path.
- **Stub.** Re-measured after the rebase, same line as `f40db70`: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. `DMS_RULES_LEGACY=0`: correct=0 wrong=0 reconfirm=34 abstain=10 refusal_ok=8 ai=0 rule=0.
- **Lines.** Versus `5b8da59`: product py 312/136885 to 309/136098. Text 1026/307206 to 905/303631. Cold start before 0.8219, 0.7586, 0.7671; after 0.7479, 0.7585, 0.7399. See `SLIM_INVENTORY.md`.

## 2026-11-28 - Slim: clean-tree stamp

- **Suite.** On `1203707`, the grade52 stamp tests that refused the dirty tree, plus `tests/test_rules_legacy_01.py`: 49 passed.
- **Stub.** `grade52 --main` at `1203707`: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. `DMS_RULES_LEGACY=0`: correct=0 wrong=0 reconfirm=34 abstain=10 refusal_ok=8 ai=0 rule=0.

## 2026-11-28 - Slim: DMS_RULES_LEGACY, attic for stale scripts and old findings

- **Switch.** `DMS_RULES_LEGACY` defaults on. Unset, or any token other than the digit `0`, keeps today's rule serves. Digit `0` holds the L1 phrase pack, ontology compile, and the question-word lanes. Grants, abstain, ontology, and a model SQL leg stay. `DMS_AI_FIRST` is not redefined.
- **52.** On origin/main `fa0eeef` and on this tree with the switch unset: `grade52 --main` correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. With `DMS_RULES_LEGACY=0`: correct=0 wrong=0 reconfirm=34 abstain=10 refusal_ok=8 ai=0 rule=0. Rule paths serve 43 of 52 today and 0 of 52 when the switch is off. Not PASS. Armed grade52 was not run.
- **Attic.** `git mv` of four stale scripts and 121 pre-November findings. Source SHA `fa0eeef7026e5c09c2ebffd7b573087bb41fc700`. See `attic/README.md` and `SLIM_INVENTORY.md`. Connectors, grants, governance, proof, ontology, Studio, auth, `SERVING_DIALECT`, `build_abstain`, import contracts, and the OpenVault client stayed.
- **Not moved.** READY-01 (AI-first SQL), READY-04 (onboarding), READY-02 (auth), and create app/doc/slides. This branch touches `generative_ask.py` and `__init__.py` only at the serve predicate. Rebased onto `5b8da59` (#656). The READY-02 rows stay.
- **Suite.** `DMS_SKIP_CONTROL_PLANE_TESTS=1` and `DMS_DEMO_FALLBACK=0`, tree still dirty: 5094 passed, 138 skipped, 34 xfailed, 8 failed, 4 errors. Every failure is `grade52` refusing uncommitted `apps/` or `packages/`. Control-plane tests were skipped. Postgres was not started.

## 2026-11-28 - READY-02: rebase onto fa0eeef

- **Base.** Rebased onto `fa0eeef` (#655). READY-04 flags stay default off. `DMS_SSO` stays default off. `POST /v1/auth/login` still calls `compliance_gate` before a session is minted.
- **Stub 52.** `grade52 --main` at `2982960`. correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. mode=stub-exec. stamp_contradiction=0. Unchanged. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-28 - READY-02: login calls the compliance gate

- **Gate.** `POST /v1/auth/login` calls `compliance_gate` before a session is minted. No Cortex is 403 `gate_unavailable`. The password is not sent to the gate and not copied into the refusal.
- **Ask path.** Unchanged. Stub 52 stays the `24f7abb` split: correct=43 wrong=0 reconfirm=5 ai=0 rule=43.

## 2026-11-28 - READY-02: rebase onto b1af74c

- **Base.** Rebased onto `b1af74c` (#622, #627, #600, #623). `STATUS.md` and the findings index keep those rows.
- **Flag.** `DMS_SSO` is exactly `1`. A padded ` 1 ` stays off.
- **Stub 52.** `grade52 --main` at `24f7abb`. correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. mode=stub-exec. stamp_contradiction=0. Unchanged. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-28 - READY-02: login, OIDC, and company scope behind DMS_SSO

- **Flag.** `DMS_SSO` defaults off. Only the exact digit 1 turns it on. A padded value such as ` 1 ` stays off. Off, auth routes are not mounted and the auth middleware is not added. Spaces, OpenAPI, and the audit export actor basis stay as they were.
- **Auth.** On, every GET except `/health` and the OIDC start and callback paths is 401. Roles are admin, steward, analyst, and viewer. Analyst may POST `/v1/chat`. Viewer is read-only. Identity headers stay a 400 (DR-0004). `POST /v1/auth/login` calls `compliance_gate` before a session is minted.
- **OIDC.** Google, Microsoft Entra, and a generic Okta issuer. The client secret is an OpenVault `cred_ref`. No secret is in the source or in the authorize URL.
- **Companies.** One install can hold more than one company. A user sees that company's spaces, library files, and ask-audit rows. The OpenVault service bearer still uses the deployment tenant.
- **Stub 52.** Re-measure on this rebase onto `fa0eeef`. The ask path was not switched. Armed grade52 and pack H were not run. Not PASS.
- **Not in this change.** SAML 2.0 and SCIM (#634) stay parked.

## 2026-11-28 - READY-04: a new company can connect, confirm, and count

- **Flags.** `DMS_READY_HEALTH`, `DMS_READY_TENANT`, `DMS_READY_GRANT`, `DMS_READY_JOINS`, `DMS_READY_GUIDE`, and `DMS_READY_DEMO` default off. Only the digit 1 turns each one on.
- **Off.** Health status stays `ok`. The data map has no `join_candidates` key. `/v1/ready` is not mounted. A missing user foreign key stays HTTP 500.
- **On.** Health is `degraded` when the store is not persistent. Creating the configured tenant inserts the steward user before the Space, so that foreign key is not a 500. Connect lists readable tables and grants only the read-only subset an admin confirms. Joins are inferred from a shared column name or from value inclusion, never from a word list, and a steward confirms them. Both-primary pairs are not candidates. Five questions come from OpenVault role `questions` (no model id, no cell values). One granted table returns its row count.
- **Demo.** `DMS_READY_DEMO` builds a synthetic sqlite database with no declared foreign key and walks the same confirm steps.
- **Studio.** The guide renders only after `GET /v1/ready/guide` answers. Flag off, the page is unchanged.
- **Stub 52.** `grade52 --main` at `ae429f2`, rebased onto `b1af74c`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. mode=stub-exec. Armed grade52 and pack H were not run. Not PASS.
- **Base.** Rebased onto `b1af74c`. `STATUS.md` and `docs/subagents_findings/INDEX.md` keep the main rows, including the tie-projection row, the deadline row, and the schema-gap row.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto a7c0ce4f

- **Base.** Rebased onto `a7c0ce4f` (#627, #600). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep the tie-projection row and this row. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder. Imports are unchanged.
- **Stub 52.** `grade52 --main` at `da8b2d9`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto f7063081

- **Base.** Rebased onto `f7063081` (#623). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep the deadline row and this row. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder. Imports are unchanged.
- **Stub 52.** `grade52 --main` at `a05dedc`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto 774da35a

- **Base.** Rebased onto `774da35a` (#599). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep the trust row, the reason-leak row, the Space catalog row, and this row. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder. Imports are unchanged.
- **Stub 52.** `grade52 --main` at `098f04a`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto dc4c40d

- **Base.** Rebased onto `dc4c40d` (#617, #614). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep the reason-leak row, the Space catalog row, and this row. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder. Imports are unchanged.
- **Stub 52.** `grade52 --main` at `cfb71a1`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto 47167428

- **Base.** Rebased onto `47167428` (#620, #602). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep the ask-back row, the compile-honour row, the join-gate row, and this row. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder. Imports are unchanged.
- **Stub 52.** `grade52 --main` at `e94f360`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto 05bcd414

- **Base.** Rebased onto `05bcd414` (#618, #619). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep the compile-honour row, the join-gate row, and this row. The ask wrapper keeps the honour reset and the schema session. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder. Imports are unchanged.
- **Stub 52.** `grade52 --main` at `a3b47aa`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-COMPILE-WRONG: rename the destructive refuse helper

- The helper is `_refuse_destructive`. A name containing `gate` is reserved for `packages/cortex_client`. The invariant `test_no_local_gate_policy_functions` failed on `_destructive_gate`. Behaviour is unchanged.

## 2026-11-28 - NL19-COMPILE-WRONG: honour-check a compiled measure before it is served

- **Flag.** `DMS_COMPILE_HONOUR_CHECK` defaults off. Only the digit 1 turns it on. Off, the compile serve, the prompt, and the route stay as they were.
- **Honour.** On, role `reason` judges grouping, filters, entity, aggregation, and time from the question, the compiled SQL, and SQL-tree semantics. A miss falls through to model SQL, then an ask-back. The E10/E12 shape-guard abstain on that path falls through the same way.
- **Destructive.** A typed non-SELECT statement, or a destructive verdict from role `reason`, refuses before compile. No keyword list. An unknown verdict is not a destructive abstain.
- **Stub 52.** `grade52 --main` at `12326dd`, base `3752fb4`. Flag off: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. Flag on: correct=23 wrong=0 reconfirm=25 ai=0 rule=23 L1=23. Rule-served did not grow. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto 3752fb4

- **Base.** Rebased onto `3752fb4` (#625). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep the join-gate row and this row. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder. Imports are unchanged.
- **Stub 52.** `grade52 --main` at `62c30ff`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto d9e8c45

- **Base.** Rebased onto `d9e8c45` (#626, #597, #624). The ask wrapper keeps the qualifier repair binding and the schema session. The clock resets once. `STATUS.md` and `docs/subagents_findings/INDEX.md` keep this row and the bird-harness row. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder.
- **Stub 52.** `grade52 --main` at `ed28833`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto 43e4724

- **Base.** Rebased onto `43e4724` (#608, #609). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep this row and the tenant, space-grant, and onto-space-scope rows. Join parse stays on `SERVING_DIALECT`. Abstain still goes through the existing builder. Imports are unchanged.
- **Stub 52.** `grade52 --main` at `b9ba22a`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: rebase onto 05bc1e7

- **Base.** Rebased onto `05bc1e7` (#610, #611). `STATUS.md` and `docs/subagents_findings/INDEX.md` keep both this row and the onto-space-scope row.
- **Stub 52.** `grade52 --main` at `fa8849f`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: join parse uses SERVING_DIALECT

- **Dialect.** `reads_two_base_tables` parses with `dialect or SERVING_DIALECT`. No `duckdb` literal. The grant-dialect scan stays as it was.
- **Base.** Rebased onto `cb64f4d`.
- **Stub 52.** `grade52 --main` at `ce6d54d`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-SCHEMA-ONTO-GAP: a missing measure reaches the AI SQL leg

- **Flag.** `DMS_MEASURE_FROM_SCHEMA` defaults off. Only the digit 1 turns it on. Off, the ask prompt, the envelope, and the served route stay as they were.
- **Compile gap.** On, `unknown_measure` and `missing_metric` ask the model for SQL. The call carries the granted schema and retrieved verified examples. The example is not executed. Existing gates stay, including ungranted and destructive SQL.
- **Join.** `no_path` and `missing_join` propose the model SQL on the existing join confirm card. A single-table reply asks back. It is not served.
- **Qualifier.** A dropped qualifier is one model check with role `reason`, then the same gates. A second miss asks back with the question. It is not a bare refusal.
- **Stub 52.** `grade52 --main` at `517fe0e`, base `515f7a5`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52 and the 41-id rerun were not run. Not PASS.

## 2026-11-28 - NL19-EXPLAIN-REPAIR: binder trace and budget repair

- **Flag.** `DMS_EXPLAIN_REPAIR_TRACE` defaults off. Only the digit 1 turns it on. Off, prompt bytes, the envelope, and the served route stay as they were.
- **Trace.** On, an EXPLAIN failure stores the failing SQL hash, the DuckDB class, the scrubbed message, and the repair count on the envelope debug field and the audit receipt. SQL text is not on that viewer surface. A non-viewer audit row keeps the SQL only when the statement is granted.
- **Repair.** The repair turn carries the binder error, the granted table.column types, low-cardinality enum values, and the ask-ladder rung. A personal-data column (`column_is_pii`) sends no values. Repairs stop when the insights call budget is spent or the SQL repeats. A repeat asks back with a suggested question. Ungranted and destructive SQL still abstain.
- **Stub 52.** `grade52 --main` at `2a9018a`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Rule-served did not grow. Armed grade52, pack H, and the 18-id rerun were not run. Not PASS.

## 2026-11-27 - SCALE-MISS-01: rename the SQL check, use the serving dialect

- **Boundary.** The nested helper is `_sql_checks`. The names gate, policy, authorize, and check_compliance stay reserved for cortex_client. The invariant file is unchanged.
- **Dialect.** Repair context uses `turn.dialect or SERVING_DIALECT`. The scale-miss module has no `duckdb` literal.
- **Base.** Rebased onto `d4e414c` (`duckdb>=1.0,<2`).
- **Stub 52.** `grade52 --main` at `363b1aa`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-27 - SCALE-MISS-01: budget ask-back, re-gate replacement SQL

- **Budget.** With `DMS_SCALE_MISS` on, an insights budget stop returns a stored partial or an ask-back. The card names what was understood, the SQL so far, and continue or narrow it. It does not abstain as a timeout. Flag off still abstains.
- **Gates.** Replacement and escalated SQL run the qualifier, currency, and numeric gates again before submit. A failed gate is not served.
- **Stub 52.** `grade52 --main` at `907d8f1`. Flag off and flag on: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. stamp_contradiction=0. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-27 - SCALE-MISS-01: generate first, repair EXPLAIN, ask back

- **Flag.** `DMS_SCALE_MISS` defaults off. Only the digit 1 turns it on. Off, clarify, the ladder reserve, the schema ladder, an empty SQL abstain, and a timeout abstain stay as they were.
- **Clock.** On, the first model call writes SQL before clarify and retrieval. Clarify does not run first. The ladder does not hold a call back for a suggestion that never runs. A step with 2 seconds or less left returns a stored partial or an ask-back. It does not abstain as a serving timeout.
- **Empty SQL.** A reply with no SQL gets one plan-then-SQL retry before any ask-back.
- **EXPLAIN.** The failure is fed back with ontology joins and a schema slice, then `route_hint=escalate`. OpenVault picks the route. DMS does not name a model. Ungranted, PII, hostile, and destructive SQL do not climb.
- **Compile.** Compile stays. It is replaced only when checked model SQL exists and the judge returns misfit. Any other verdict keeps the compile SQL.
- **Vague.** An existing vague question becomes an ask-back with 2 or 3 readings. It is not a refusal. No new phrase rule. The rule inventory does not grow.
- **Stub 52.** `grade52 --main` at `92cc991`, base `b84563f`. Flag off: correct=43 wrong=0 reconfirm=5 ai=0 rule=43 L1=23 compile=20. Flag on: the same counts. The stub returns no SQL, so compile is not replaced. That is above `DMS_RULES_OFF` 23/0/18. stamp_contradiction=0. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-27 - JOIN-HOLE-01 (P0): a CTE self-join takes the join gate

- **Hole.** `_JoinRule.check` returned before the join checks when the statement named at most one base table. A CTE name is not a base table, so a CTE joined to itself never reached the gate, and a fanned-out total was served under L2_VALIDATED.
- **Gate.** The early return is one base table with no join, counted from the sqlglot AST. A scalar subquery, a one-row constant beside the table, and `WITH RECURSIVE` that never names itself are that shape and still answer. A join, including a CTE joined to itself, and a scalar total multiplied by `COUNT(*)`, take the same checks (`cte_over_join`, `derived_table_over_join`, `set_operation`, or the link rules).
- **Ask-back.** `UNION ALL SELECT 0` on one table adds a 0 row, so the old total can be wrong. It is not a join and not an abstain: the envelope shows that SQL and asks back (`unverified_join:rowset_reconfirm`). A set operation that is joined to the table still fails closed. Statements that read two or more base tables are unchanged. Refs #527. Not a word rule. The adversary round is a different run.

## 2026-11-27 - PHONE-PATH-01 (#513) and the merge of origin/main into PR #510: stranger path asserted at 390x844, receipt lines, main's copy

- **Routing.** Answers to #513 under EPIC-008 (#8) and finishes the origin/main merge of #510 (#512). `claude/phone-path-01-513` was merged as authored, then fixed. Builders were Sonnet subagents; the checker was Opus.
- **#513 gate.** `e2e/phone-stranger-path.spec.ts` (10 tests) drives the real "+" chooser, a Space made through the UI, an unstubbed ask and the Chat, Library and Spaces scope screens; `tests/test_phone_path_01.py` runs `assert_envelope_valid` on the captured envelope and the picker pin. On a live-mode API with no OpenVault key: B1 pass, B2 pass as a rendered abstain (`ov_service_token_missing`, chip tone asserted), B3 red x3 (EPIC-003 F-TBD-24/25, left in place), B3 not-persisted notice pass, B4 UNVERIFIABLE (no model key), B5 pass x2. On a demo-mode API B2 is also red, by design.
- **Checker findings fixed.** A detail ending in "." rendered ".."; "!" and an ellipsis got a second mark; the visibility line had no live region (now `role="status"`); a 600-character detail with no spaces scrolled the Studio pane sideways (now wraps); bidi override characters passed through (stripped); a row with `ingested:true` and no table name read "Not ingested" (now `isRefused`); the receipt sat 2342px down after an upload and nothing scrolled to it (phone-only `scrollIntoView`); the specs missed chip tone, opacity, ink, summary ink, reason size, the batch route and the desktop Reason column. `e2e/phone-receipt-render.spec.ts` 34 tests (15 red on the old code); every mutation of the receipt classes, the Badge tone and the picker accept list is red. B5 pins the offered kinds to `.csv .xlsx .xlsm`. `tests/test_phone_path_01.py` capture check now refuses a string value, SQL reading a table the upload did not create, and abstention prose on a non-abstained envelope (each clause mutation red).
- **Merge of origin/main (5c173ce).** Seven conflicts in `apps/ui` plus CHANGELOG, resolved so main's features and copy stand and the phone work stays below `lg`: AnswerMessage keeps our layout and gains ClarifyCard, AccessCard, the question prop and the ResultView props; SimpleChart keeps the phone columns as `BarLineChart` and dispatches pie, stacked, multi-line and scatter first; OntologyPage uses `ontologyHonestCard` (phone card reads its title and hint); Library, Chat and Studio take main's words. main's new AdjustSqlPanel had white text on the accent fill: phone override added. Specs rebased on main's behaviour, not loosened: Ontology engine-down (honest card, no tiles or tabs) and a healthy-store stub for the tab gap test in `desktop-unchanged.spec.ts`; the Library scope strong ("Company"), the saved-database notice, "Spaces are not saved".
- **Tests (merged head).** Playwright 480 passed on `0a9fc03`, then 14 failed: 5 expected (B2 in demo mode, B3 x3, B4), 8 stale against main's copy (fixed above, 44 re-run green), and `library-receipt` (needs Cortex up; fails on origin/main too, for a stale label locator). vitest 212; `tsc` clean; `e2e:sw` 67; Python UI-source tests 57; `ruff` clean.
- **Desktop vs origin/main.** 30 page pairs (26 routes at 1280x800 and 1024x768 in both themes, plus 4 answers with charts): 0 differing pixels.
- **Not fixed, route to others.** (1) The `.tsv` reasons come from the API: a tab file with a header is told "Add a header row", and a tab file with commas in its cells gets `unsupported_kind` with the fix "Ready for bronze ingest as-is" (ingested false, `reasons[]` empty): apps/api or the executor. (2) `assert_envelope_valid` accepts a green badge on abstention prose, figures in abstained text and an uncited figure in an SQL answer (rule 10a): packages/executor. (3) The renderer drops a shorter figure that precedes a longer one; Chromium touch adjustment can open a figure from text beside it. (4) B4 and the non-abstain branch of B2 have never run: no OpenVault or model key here.

## 2026-11-27 - R1-EVAL-01: one eval report for the 52, pack H, BIRD, and an ambiguity pack

- **Harness.** `scripts/verify/eval_all.py --stub` writes `report.md` and `report.json`. It grades the 52 with `grade52 --main` and `--main --ai-first`. Pack H, BIRD execution accuracy, and OpenVault hop-stamp pin splits are `unmeasured (stub)`. `--armed` is the box run and refuses when Cortex settings are missing. No new serving flag.
- **CLARIFY.** grade52 records a CLARIFY bucket from the product route `needs_clarification` or a clarify block. It is a pass only when `founder_f2.yaml` says `expect: clarify_or_answer`. Question text is not read.
- **Gold.** `ops_spend_boundary` is a declared refusal in the pack data. A served row is `REFUSAL_WRONG`. It is no longer gold-broken.
- **Ambiguity pack.** 42 synthetic cases on the demo schema (ambiguous, answerable, unanswerable). Not copied from pack H.
- **BIRD.** Download stays outside the repo and is refused while `scripts/verify/bird_minidev_2026.sha256` says `UNPINNED`. No estimated EX.
- **Stub 52.** flag off: correct=43 WRONG=0 refusal_wrong=0 reconfirm=5 clarify=0 abstain=0 AI=0 rule=43 unattributed=0. flag on (existing AI-first stub): correct=0 WRONG=0 reconfirm=48 clarify=0 AI=0 rule=0. p50 unmeasured (stub). Not PASS.

## 2026-11-27 - R1-CLARIFY-01: drop the phrase label, build abstains in one place

- **Phrase label.** `phrase_gate_reason` matched question wording, so it is gone. With `DMS_AI_CLARIFY` on, a card comes from the model's reading list. A silent verdict still uses the existing early returns.
- **Builder.** Ladder abstains pass their named reason into `build_abstain`. No other call sets `abstain_reason`.

## 2026-11-27 - R1-CLARIFY-01: the model decides an ambiguous question

- **Flag.** `DMS_AI_CLARIFY` defaults off. Off, phrase gates and the ladder are unchanged. On, one OpenVault call with role `reason` returns answerable, ambiguous, or unanswerable. A verdict replaces the phrase gates. No verdict, or an invalid verdict, keeps them, so a silent stub cannot serve a trap.
- **Ask back.** Ambiguous returns `route=needs_clarification` with 2 to 4 readings. Each SQL preview passed the grant and read-only check and was not executed. `POST /v1/chat/clarify/pick` re-checks grants and asks the chosen reading. Ungranted is a refusal. Unanswerable is reconfirm `not_in_data`.
- **Grading.** R1-EVAL-01 (#572) already grades a clarify card. This change does not edit the harness.
- **52.** Stub numbers are in the PR. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-27 - DMS-AI-ABSTAIN-01: generative misses climb before they abstain

- **Flag.** `DMS_ASK_LADDER` defaults off. Off, phrase gates and a checker failure still stop where they did. On, a generative-stage miss climbs four rungs inside the existing insights cap: feed the error, empty result, or check failure back; retry with ontology joins, masked column samples, and retrieved verified examples; plan then solve; send `route_hint=escalate` so OpenVault picks a stronger route. One call stays unused for reconfirm. The armed AI-first profile turns the flag on and sets `DMS_INSIGHTS_CALL_CAP=4`.
- **Stop.** Ungranted tables, PII, and destructive or hostile SQL do not climb. Every other remaining abstain carries a named reason (`ladder_exhausted:<code>`, or the direct code) and is logged. Question text and SQL text stay out of that log.
- **Not a word rule.** The ladder does not add a phrase list. The old gates still classify vague, predictive, and year-2099 asks. With the flag on, those asks call the model; a miss abstains with that named code instead of a compiled figure.
- **52.** Flag-off stub counts are the recorded STATUS numbers (correct=43 wrong=0). This change does not remeasure them. Armed AI vs rules and WRONG were not measured here.

## 2026-11-27 - R1-RUNTIME-01: durable timeout, caller class, startup self-check

- **Flag.** `DMS_RUNTIME_SELFCHECK` defaults to off. Off, `/health` and answer envelopes gain no runtime key, and the served text, SQL, and route stay put. On, `/health` adds `runtime` (`insights_timeout_s`, `cortex_reachable`, `cortex_caller_kind`, `ov_reachable`). A loopback caller (the published demo viewer key) or an effective insights timeout under 30s stamps `runtime_degraded` and `banner_reason`. The UI copy ticket renders that reason.
- **Timeout.** The process default stays 8s. Compose and the Windows uvicorn fallback pin `DMS_INSIGHTS_TIMEOUT_S` to 60 unless the shell already set it. Startup logs the effective timeout and, when the flag is on and the runtime is degraded, one warning. Neither log line contains the key.
- **Not a word rule.** Caller class is the demo-viewer digest or the service-key prefix. Question text is not read. Stub `grade52 --main`, flag off and on: correct=43 wrong=0 reconfirm=5 refusal_wrong=0 abstain=0 ai=0 rule=43. Armed grade52 and pack H were not run. Not PASS.

## 2026-11-27 - R1-UI-COPY-01: plain page headers, no developer notes

- **Copy.** Page headers say what the page does in one sentence. Eyebrow codes, buyer-walk notes, script names, and the refuse demo are gone. The five starter questions stay.
- **Flag.** `DMS_RUNTIME_SELFCHECK` defaults off. Off, the offline banner is the previous sentence. On, it states the runtime problem in plain language. The ask path does not read the flag.
- **52.** Unmeasured (stub). No serving change. Not PASS.

## 2026-11-27 - R1-RULES-OUT-01: the question-word compiler does not submit

- **Miss.** With `DMS_RULES_OFF=1`, a generate miss that has a ranking plan reconfirms (`rules_off`) and does not submit. Multi-grain compile returns None on that flag. Flag off is unchanged.
- **Stub 52.** Two runs, same commit. Flag off: correct=43 wrong=0 refusal_wrong=0 reconfirm=5 ai=0 rule=43. Flag on: correct=23 wrong=0 refusal_wrong=0 reconfirm=20 abstain=3 ai=0 rule=23. The 23 are certified pack L1 (`demo_pack.py` `match_pack_phrase`). Compile served is 0. The stub's Insights payload is a miss (`model_calls=0`), so there is no AI SQL to run. Armed and pack H not run. Not PASS.

## 2026-11-27 - R1-RULES-OUT-01: question-word lanes behind DMS_RULES_OFF

- **Flag.** `DMS_RULES_OFF` defaults to off. Only the digit `1` turns it on. Off, prompt bytes, the envelope, and the served route stay the same. On, `answer_demo_question` returns None, `_is_predictive` and `is_uncertified_paraphrase` return False, and the bronze sheet lane names no table. `DMS_RULES_OFF` implies `DMS_NO_WORD_RULES`, so measure linking ranks instead of the keyword locker. `locked_measure` returns None.
- **Guard.** `scripts/verify/rule_inventory.py` lists every regex or `in` test that traces to a question argument (`file:line`). Today's 166 sites are the allowlist and the day-1 ceiling. A new key fails CI. The ceiling hash is pinned. Deletion of the lanes waits on the armed A/B.
- **Stub 52.** `grade52 --main`, two runs each, flag off and flag on, same commit. Flag off: correct=43 wrong=0 reconfirm=5 refusal_wrong=0 ai=0 rule=43. Flag on: correct=37 wrong=4 (printed wrong includes refusal_wrong) refusal_wrong=1 reconfirm=2 abstain=3 ai=0 rule=41. Clarify and p50 are not in this stub. Armed and pack H were not run. Not PASS.

## 2026-11-27 - WORD-RULES-OUT-01: rank measures instead of keyword locks

- **Flag.** `DMS_NO_WORD_RULES` defaults to 0. Off, `semantic_retrieve` still calls the keyword locker in `keyword_routes.py`. Prompt, envelope, and served route stay the same. On, measure linking uses `rank_texts` (embedder, else BM25) over the ontology name, description, and synonyms stored on the measure. Floor 0.5, top 3. A unique top score links that measure. A tie or nothing above the floor reconfirms `measure_tie` or `measure_unranked` and is not served.
- **Not a word rule.** The ranker does not test question text for a phrase. Synonyms are ontology data (`ontology_spine.yaml` for the demo, the measure payload for a Space). A renamed measure links from its own synonyms.
- **Not in this change.** The keyword module stays until the armed A/B. `DMS_NO_WORD_RULES` is not added to `ARMED_ALL_FLAGS_ON`. No live grade52 score.

## 2026-11-27 - COMPILE-CHECK-01: compile SQL must pass the AI-lane checker

- **Gate.** Rank-window, multi-grain, and one-grain compile call `ai_lane_sql_check` before submit. That is the extract loop's checker: the Space join rule, `def_validate` when its flag is on, grants, one SELECT, EXPLAIN, cited violations, and definition mismatch when grounded defs are on. No new flag. No new word or phrase rule.
- **Miss.** A failing compile SQL is not served and is not submitted. The question goes to the extract loop (generate from the ontology, schema, and retrieved examples, execute, check, schema repair and escalate when those flags are on). If that misses, the envelope abstains with no compile figure. The route can offer reconfirm. Ungranted, hostile, and non-SELECT stay direct abstains.
- **52 stub.** `grade52 --main` before (`f286c4a`) and after: correct=43 wrong=0 reconfirm=5, ai=0 rule=43 (L1=23 compile=20). The demo compile answers pass the checker, so the stub does not shrink. Pack H and armed grade52 were not run. Not PASS.

## 2026-11-27 - ADJUST-SQL-VQ-01: steward can adjust SQL and save a verified example

- **Flag.** `DMS_STUDIO_ADJUST` defaults to off. Only the digit `1` turns it on. Off, `/v1/studio/adjust` is not mounted and the answer view has no Adjust SQL control. On, a steward opens the served SQL, runs it, and can save it for that question.
- **Gates.** Run and save call `validate_compiled_sql` and `run_readonly`, the same grant, hostile, statement-count, and read-only checks as model SQL, then `fail_closed_mask_payload`. A refusal is that checker code. A non-steward is 403.
- **Store.** Save writes provenance `steward_adjusted` with the actor and a schema hash only when `DMS_VQ_RAG` is on, the same gate as save-on-Yes. Lookup skips that provenance, so `maybe_verified_ask` does not replay it. Few-shot retrieval is the only reader.
- **Not a word rule.** The SQL is checked by sqlglot and DuckDB. The question is the ask that produced the answer. Nothing scans question text.

## 2026-11-27 - UNICODE-IDENT-01: keep non-ASCII headers beside an ASCII id

- **Flag.** `DMS_UNICODE_IDENT` defaults to off. Only the digit `1` turns it on. Off, `ident_safe`, wire ids, bronze names, CSV headers, and schema prompts stay the previous fold. On, a name that still has a non-ASCII character lands as `<ascii stem or t>_<8 hex of sha256(the full source name)>`. The original is `source_name` on the registry row, the ingest receipt, and `schema_context`. Answer row headers use that source name.
- **Not a word rule.** The suffix is sha256 of the source string. ASCII names, including Malay `jumlah_jualan`, are unchanged. Nothing inspects question text. The model reads `source_name` and writes the ASCII reference.

## 2026-11-27 - STREAM-STAGES-01: live ask stages over SSE

- **Flag.** `DMS_ASK_STREAM` defaults to off. Off, `GET /v1/studio/ask/{id}/events` is not mounted and `POST /v1/chat/ask` is unchanged. On, the ladder stages already recorded (retrieve, plan, generate, validate, retry rung N, vote, reconfirm) are pushed as `{stage, t_ms, status}`. Studio shows elapsed seconds and Cancel. Cancel aborts the ask request, which is the existing client-disconnect path.
- **Not a word rule.** The stage token is the span or attempt field the ladder already stored (`retrieve_context`, `schema_context`, `insights_generate`, `validate_explain`, `sql_vote`, `second_reading`, `reconfirm_build`, `rung1`..`rung9`). Question text is not read. SQL, row values, and relation names are not fields on the event.
- **Not PASS.** Armed `grade52` and pack H were not run.

## 2026-11-27 - BENCH-MATRIX-01: dataset matrix runner, flag off

- **Flag.** `DMS_BENCH_MATRIX` defaults to off. Only the digit `1` turns it on. Off, `scripts/bench_matrix.py` sends no ask and writes no artifact. `--self-check` is a five-question synthetic SQLite instrument and does not call the live route.
- **Runner.** One command scores a named slice (BIRD Mini-Dev sqlite/mysql/pg, Spider 2.0-lite SQLite, AdventureWorks PG) through `POST /v1/chat/ask`. Datasets are loaded at run time and are not committed. The artifact records served correct, WRONG, reconfirm, abstain, the 95 percent upper bound on wrong-served, p50/p95 seconds, and OpenVault usage USD for the run label. `--header-lang zh|ms` re-ingests a CSV pack from an operator mapping file. An armed `grade52` or `ab_run.sh` refuses the start.
- **Not a word rule.** Question text is copied into the ask body. Header translation is a map from table and column names. Gold SQL is one read-only statement. Not PASS. No accuracy target.

## 2026-11-27 - AO-JSON-01: ontology compile can ask for a JSON schema

- **Flag.** `DMS_AO_RESPONSE_FORMAT` defaults to off. Only the digit `1` turns it on. Off, the OpenVault ontology body is still `role`, `messages`, and the pydantic class name, and a string reply is `json.loads` only. On, the body also sends `response_format` (`type` `json_schema`, name and schema from that class, no `strict`, no model id). A string that is not JSON gets one retry: drop one leading fence line and one trailing fence, then `json.loads` again.
- **Refusal.** Anything still unparseable, or JSON that does not match the class, is `ao_model_output_invalid`. A refused compile stores nothing.
- **Not a word rule.** The schema is `model_json_schema()` of the pydantic class. The retry is a string split on a fence, not a check of question text. OpenVault still picks the model.

## 2026-11-26 - SCHEMA-RETRY-01: repair a database error before reconfirm

- **Flag.** `DMS_SCHEMA_RETRY` defaults to 0. Off, an explain or execution failure still retries with the typed code only, and the prompt and envelope stay the same. On, the extract loop climbs three rungs inside the existing `AskCallBudget`: a parsed `repair_hint`, the granted schema slice (samples only when `DMS_SCHEMA_CONTEXT` is already on), then `route_hint=escalate`. The cap is not raised.
- **Not a word rule.** Parsers key off the engine exception class and vendor code (DuckDB, Postgres SQLSTATE, MySQL/MariaDB errno, SQLite, SQL Server). The identifier is kept only when the model's own SQL wrote it. Candidates are granted names ranked by edit distance and the existing trigram score.
- **Stop.** `definition_mismatch`, `pii`, `def_validate`, and `reserved_param:as_of` do not retry. A spent budget or a third failure reconfirms `schema_repair_exhausted:<kind>`. A 422 on the escalate role reconfirms the same way. DMS does not pick a model. An unknown dialect reconfirms `sql_dialect_unknown`. It is not parsed as the serving engine.

## 2026-11-26 - LATENCY-01: ask stage timings, lean cuts default off

- **Timings.** The ask clock always records stage spans, prompt size, and abandoned calls. `DMS_ASK_TIMINGS` defaults to 0. Off, the envelope has no `timings` key. The snapshot is published in-process for `grade52 --armed`. On, the same snapshot is also written on the envelope. It is not in the vendored OpenAPI pin.
- **Flag.** `DMS_ASK_LEAN` defaults to 0. Sub-flags `DMS_ASK_LEAN_CANCEL`, `DMS_ASK_LEAN_DEFER`, `DMS_ASK_LEAN_TRIM`, `DMS_ASK_LEAN_SINGLE` follow the master unless set. Cancel closes the HTTP client and POSTs `/v1/insights/cancel` (the companion route, not in the contract). Trim caps the catalog with `rank_texts`. Single holds one model POST unless `DMS_CLOOP_B` voting is on.
- **Defer.** The second reading stays on the answer path. Defer skips only the reconfirm suggestion model call. SQL and rows are unchanged.
- **Not a word rule.** Trim ranks chunks. It does not scan the question.

## 2026-11-26 - ONTO-GAPS-01: propose a missing measure, steward confirms it

- **Flag.** `DMS_ONTO_GAP_PROPOSE` defaults to 0 and also needs `DMS_ONTO_PG`. Off, the ask envelope, the prompt, and the served route are unchanged. On, an ask that reconfirms `unknown_measure` or `ungrounded_measure`, or whose SQL aggregate is not a declared measure, is logged. A background drain (or `scripts/onto/propose_gaps.py --since`) asks OpenVault role `ontology` for one measure. The ask does not wait.
- **Store.** A proposal that parses, names only granted columns, explains, and returns a finite number is stored with `store_proposal` as status `proposed` and `served` false. The same `onto_steward.py approve-version` path approves it. Yes on the reconfirm is not approval. OpenVault 422 records `gap_propose_unavailable` and leaves today's reconfirm in place.
- **Not a word rule.** The gap is a reason code or a sqlglot aggregate. The model returns structured JSON. Duplicate detection compares the normalized expression tree. After approval, GROUND-DEFS ranks the measure with the existing embedder or BM25.

## 2026-11-26 - GROUND-DEFS-01: governed definitions in the AI prompt

- **Flag.** `DMS_GROUND_DEFS` defaults to 0. Off, the Insights prompt is unchanged. On, the ask's own ontology (the demo ontology only on the demo path) is ranked with the verified-example embedder, or BM25 when that embedder is absent. Top 3 above a score floor go into the question as `governed definitions; use exactly` (name, grain, governed SQL, as_of anchor). Space-scoped verified examples from the `DMS_VQ_RAG` path sit in the same block.
- **Check.** When a grounded definition has a predicate, generated SQL must use that predicate on the measure's columns. The comparison is the normalized sqlglot tree. A mismatch reconfirms `definition_mismatch` and is not served. Yes re-asks. It does not run the mismatched SQL.
- **Not in this change.** The token locks in `semantic_retrieve` stay until WORD-RULES-OUT-01 (see PARKING_LOT). `DMS_SCHEMA_CONTEXT` is not added to the armed flag set.

## 2026-11-21 - Round 13 (PHONE-APP-01, #512): figure taps, hardened offline shell, four phone audit fixes

- **Routing.** Answers to #512 under EPIC-008 (#8): round 13 items A (offline shell), B (figure tap areas) and C (weekly measured audit, started again). Everything is below `lg` (`max-lg:`, `useIsLg()`) except `public/sw.js` and one `<meta name="dms-shell">` in `index.html`, which is invisible. Builders were Sonnet subagents with disjoint files; every builder was followed by an Opus checker.
- **B, IPHONE-TAP-01.** At 390x844 a tap on the lower rows of one figure's own digits opened the Sources of the figure on the next line (padded hit areas overlap; the later DOM node wins). `src/lib/tapPad.ts` sends a tap in a padded area to the nearest `.tap-pad`. `e2e/iphone-figure-taps.spec.ts` 18 tests at 390 and 320 (real taps, 2px sweeps, both themes). It first failed on a bad control point of its own at lg (the "plain sentence" point sat inside another figure's box); fixed. Without the import 5 tests fail. Checker mutations: 14, of which the original spec missed `near.focus()` removed and the horizontal term of the distance dropped; two new tests catch both. Equivalent mutations (the `detail` and `isTrusted` guards, lg guard, `getBoundingClientRect`) are explained by the checker and left.
- **A, offline shell (`public/sw.js`).** Three checker rounds. Found and fixed: a Vite-built portal page replaced the shell (now needs `<meta name="dms-shell" content="1">` and a module script from `/assets/*.js`, read by one linear scan that skips comments, CDATA and script, textarea and style bodies, refuses `..` and `%` in the entry); `/assets/` stored any 200 with no or a generic type (now an exact 24-entry media-type allowlist, JSON dropped, comma rejected); `/api`, `/v1`, `/health` spellings (`//api`, `/api;x`, backslash, `%2F`, 4x encoded, NUL) reached the shell offline (path decoded to a fixpoint, capped at 10, slashes and dots resolved, then tested; undecodable is never intercepted); one cache entry per query string (pathname key); regexes were quadratic (a 2MB `<!--` page took 191s; now a 64KB cap and a linear scan, every 63KB probe 4ms or less); test 4 flake (its assertion ran on a non-http page and was vacuous). The cache name is read from `sw.js` by the spec, not hard-coded. `e2e:sw` 14 to 67 tests. Builder mutations: 46, 45 red, 1 provably safe (stricter). A source-grep pin in `src/lib/sourcePanel.test.ts` that matched the old `sw.js` text was replaced by calls to the real helpers (3 mutations red). The marker guards against a gateway or portal, not a page forged to carry it.
- **C, four measured phone findings fixed** (`e2e/iphone-landscape-audit.spec.ts`, 29 tests, failing first, each fix mutation-checked). F1 Library tree was 8px tall in landscape (the 44px filter ate it): landscape below lg is now two columns, tree 14rem, one-line header; portrait tree max-height 40% with a 10.5rem floor (60% broke the table pin). F2 Chat landscape chrome: banner, composer and top bar tightened, the banner text unchanged and whole (rule 11); 54% of the height for the conversation at 844x390 and 667x375, 50% with the two-line DEMO FALLBACK banner, 42% at 568x320 (a floor, not a goal). F4 two placeholders cut at 320 shortened below lg (Spaces name, Studio SQL Tables; the second sits in a closed drawer, which the first spec missed). F5 "Session ses_..." hidden below lg, still shown at lg. **F3 (a 33px target) did not reproduce**: every control has a hit area of 44px or more; its likely origin was the F1 tree sliver.
- **Tests.** Playwright 439 of 441 on `2e80a80` (the suite then had 441 tests): 1 failed and 1 did not run, both `e2e/library-receipt.spec.ts`, which needs Cortex on :8010 (`gate_unavailable` 403; no Cortex runs here, so environmental, not validated against a baseline here); vitest 138; `tsc` clean; `e2e:sw` 67 of 67; Python UI-source tests 35 (four files found; the earlier "five, 38" could not be matched); `ruff` clean. Commits after `2e80a80` changed only `sw.js`, its spec and a vitest pin, which the browser suite does not load.
- **Independent checks.** Desktop identical to `origin/main` (checker 2): 34 page-pairs at 1280x800 and 1024x768 in both themes, 0 pixel and 0 computed-style differences except anti-aliasing in the scrubbed session-id line; new ARIA roles (ontology tabs, chart group and button) are non-visual and already listed as open defect 3 of #510.
- **Open, not fixed.** (1) A tap on plain sentence text beside a figure still opens a figure, because Chromium's touch adjustment moves the click point (it happens with `tapPad` off); inferred to matter on Android Chrome. (2) The answer renderer drops a shorter figure that precedes a longer one ("RM 5.00 in North and RM 1,234.56 in South" renders one button); answer-path rendering, so it is routed to the prd-agent, not fixed here. (3) At 568x320 the three bars take 132px of 320 and the Library tree shows one row. (4) The shell scan does not model title, noscript, template, xmp, plaintext, svg, attribute values, duplicate attributes or `nomodule`; stated in the code comment. (5) Caddy's path handling was not run.
- **Not verified.** A real iPhone or any WebKit (#512 A10 stays open: a physical device over HTTPS with a real certificate); iOS Dynamic Type; the keyboard; Cache Storage quota failure in a worker; a very long Space name; desktop `/admin`. The demo banner size (rule 11) is a founder call.

## 2026-11-19 - IPHONE-ROTATE-01, IPHONE-LINE-01 and a desktop leak (PHONE-APP-01, #512): composer re-measures on rotation, line chart passes through its dots, overscroll lock is a phone rule

- **Routing.** Answers to #512 under EPIC-008 (#8): daily-round item g (composer on rotation), item h (line chart on a phone, covered with a mocked answer), and a desktop leak found by the weekly correctness review. All phone-only except the leak fix, which makes desktop match main again.
- **Composer.** The phone composer measured its height only when the draft, the lg flag or `asking` changed. A rotation (390 to 844 wide, both below lg) changes how the same text wraps and left the old height: text clipped in a short box, or a four-line box for a two-line draft. A `ResizeObserver` on the field now re-measures when its width changes, one frame later (a re-measure inside the observer's own callback raised "ResizeObserver loop completed with undelivered notifications" on every rotation; found by the checker). Measured before: 5 of 7 rotation tests failed.
- **Line chart.** Past about 6 points the phone line chart's polyline svg was as wide as the visible box while the 3rem columns overflowed it, so the line was squeezed into the first screenful and missed its own dots (a wrong trend shape). Found by the weekly review (inferred), then reproduced: 4 of 6 geometry tests failed (7, 12 and 30 points, and the svg-span test). Fix: the line's row is `max(100%, count*3rem)` wide. Bars are untouched. Checker: max dot-to-vertex offset 0.01px over 2 to 1000 points, negatives, graphite, 320 wide and a rotation.
- **Desktop leak.** `body { overscroll-behavior: none }` was global, so desktop lost its swipe-back/overscroll gesture. Now inside the below-lg media query. Checker compared 3050 elements in 16 combinations (1280 and 1024, both modes, 4 routes) against the parent commit: the only difference was the body overscroll longhands (none to auto). The `#root` safe-area padding stays global on purpose (env() is 0 off notched devices).
- **Tests.** Playwright 394 of 394 (377 plus 17: `iphone-composer-rotate.spec.ts` 10, `iphone-line-geometry.spec.ts` 6, `iphone-install.spec.ts` 1), none skipped; vitest 138; `tsc` clean; `e2e:sw` 8 of 8; five Python UI-source files 38; `ruff` clean. Every new test fails without its fix (rotation 5 of 7 on the first pass, geometry 4 of 6, overscroll 1, loop error 1). 5 mutations of the gap tests (observer attached at lg, cap 130, effect without `isLg`, overscroll rule at 1279px, no frame deferral) are all RED.
- **Independent check** (a different agent, on `24cbaf8`): desktop identical (above); 7 mutations, 4 RED and 3 UNCAUGHT (width guard, which is only an optimisation; line row width on bars, no visible difference; empty text sets a height, not visible at 320 to 844), plus 2 gaps it found that the new tests now pin (observer left attached at lg loses a dragged resize-y height; the 148px cap was never asserted to be reached; the lg boundary at 1023/1024). IME, newline, `asking` placeholder swap, soft-keyboard height-only resize (0 observer callbacks): held.
- **Weekly review (check 3 of 3)** of `git diff origin/main...HEAD -- apps/ui`, read-only, no P0. **Open, not fixed:** (1) CI runs only 3 vitest files and the Python layout test; no `tsc`, no Playwright, no `e2e:sw`, so the service-worker never-cache list and most phone pins can regress with CI green. (2) `public/sw.js` stores any ok non-redirected HTML navigation as the shell: a captive-portal or SSO page would replace it for offline launches (verified by reading). (3) `.tap-pad::after` hit areas of two figures on adjacent wrapped lines overlap, so a tap at the lower edge of one may open the other (inferred). (4) Phone first-column labels truncate to 45vw, so "Kuala Lumpur Branch North" and "Kuala Lumpur Branch South" can read the same (product decision, rule 13). (5) Corrections to "desktop identical": Ontology tabs are `role=tab` at every width without a tabpanel, the New menu closes on Escape and outside click at lg, Enter does not send during IME composition, "Show me why" uses `aria-disabled`, desktop SVG bars are buttons with a readout, the answer actions gain `contents` wrappers, `fetchOntology` marks a partial bundle `ok:false`, and the nav and dock collapse state survives a trip through phone width. (6) Smaller: the scroll-to-answer effect also fires on `askError` and `askQueueDepth`; `SpaceOntologyCard` can show "Invalid Date"; six `waitForTimeout` in the service-worker suite.
- **Weekly checks 1 and 2 not run this round** (a measured audit at five sizes in both modes, and a pixel comparison of every route against an `origin/main` build): they need the stack, which the checker held. Next round.
- **Not verified.** A real iPhone or any WebKit (visualViewport on rotation, a real IME, dynamic type); CPU cost of the observer beyond callback counts; the bar-chart `scrollWidth` with and without the row width (reasoned only).

## 2026-11-18 - IPHONE-CONTRAST-01 and IPHONE-INSTALL-01 (PHONE-APP-01, #512): dark-theme contrast on a phone, separate maskable icons, theme-color follows the mode

- **Routing.** Answers to #512 under EPIC-008 (#8): daily-round items d and f. Everything is below `lg` except the `theme-color` meta tag.
- **Measured first.** A computed-style audit (composited backgrounds, opacity, disabled exempt) over 10 routes, phone and lg, both modes. Enabled-text failures on a phone, all graphite: Studio "+" 1.34:1 (white on #00ff87), Library selected-row count and bullet 3.43:1, Studio refusal reason 3.9:1. Cream had none. `--color-ink-muted` #888 on the dark panel passes (5.33:1), so the planned token change was not needed. The checker then found four more on first interaction: a selected chart row, bar and line axis label (3.43:1 each, muted on accent-soft) and placeholders (cream 3.12:1, graphite 4.48:1).
- **Change.** `text-white` on the accent fill gets `max-lg:text-[var(--color-on-accent)]` in 6 places (SqlSourcePanel, studio/ChatTurn x2, StudioPage x3); `max-lg:text-[var(--color-ink)]` on muted text that sits on a selected or soft row (Library, Studio refusal, `SimpleChart` value and axis label); one phone-only `::placeholder` rule in `index.css`. Cream is unchanged for the accent text (`--color-on-accent` is white there). Manifest: `any` and `maskable` are separate entries at 192 and 512 (same PNGs; the glyph already sits inside the safe zone, measured: radius 0.30 of width against a 0.40 limit). `<meta name="theme-color">` is set from `--color-panel` when the mode changes.
- **Tests.** Playwright 377 of 377 (347 baseline plus 30: `iphone-contrast.spec.ts` 27, `iphone-install.spec.ts` 3), none skipped; vitest 138 (`onAccentText.test.ts`, a source grep); `tsc` clean; `e2e:sw` 8 of 8; the five Python UI-source files 38; `ruff` clean. On the old code the new specs fail: 5 of 24 on the first commit, 3 chart and 6 placeholder tests on the fix commit. The audit has a self-test that it reports an enabled low-contrast paragraph, button and placeholder and not a disabled button; a route with fewer than 8 text elements fails.
- **Independent check** (a different agent, on `5f5e351`): desktop identical (16 page-states at 1280 and 1024, both modes, computed colour, border, outline, opacity, shadow and rect: 0 differences except the graphite `theme-color` meta; the production CSS differs by exactly 3 rules inside the below-lg media query). 8 mutations: 6 RED, 2 UNCAUGHT (the audit's enabled-control exemption, now caught by the enabled-button self-test; the maskable limit 0.4 to 0.5, equivalent today because the glyph is at 0.30). All 6 `text-white` places confirmed at 390px: graphite `rgb(5,5,5)` on `rgb(0,255,135)`, cream white, desktop white. The checker found 4 blind spots and 5 weak guards; all fixed here except the two below.
- **Open defects.** (1) First paint: a saved Operate mode shows cream (page and the new meta) for about 100 to 250 ms at 4x CPU throttle until React mounts; an inline script in `index.html` would fix both, and also changes desktop first paint, so it waits for a decision. (2) `text-white` on the accent fill is still white on neon on the **desktop** dark theme in 5 buttons (not changed: desktop must stay identical; decision for the product owner). (3) The audit reads `color`, not SVG `fill`; no SVG text renders at phone width today. (4) The onAccentText pin is a one-line grep (a multi-line className or a second `text-white` on a line with an override passes). (5) The audit covers states reachable on first load plus a selected chart item; hover and focus sweeps found nothing but are not in the suite. (6) Manifest `sizes` are not compared with the PNG's real size (they are 192 and 512).
- **Not verified.** A real iPhone or any WebKit; whether an installed iOS app ever reads `theme-color` (the static `apple-mobile-web-app-status-bar-style` is "default"); real Android maskable cropping; contrast of text drawn on images or canvases; any state behind an uploaded file in Studio.

## 2026-11-17 - IPHONE-A11Y-05 (PHONE-APP-01, #512): focus follows the equivalent control for every control when crossing lg

- **Routing.** Answers to #512 under EPIC-008 (#8). Closes the open defects of A11Y-04 (controls dropping to `body`, third crossing, stale last-focused control).
- **Change.** `src/lib/useFocusHandoff.ts` only; no component, class or lg DOM change. After the existing owner resolvers, a generic fallback finds the control from what the lost one was: same `data-testid`, else same role and accessible name, else same `aria-controls`, else (nav links only) same `href`; same landmark preferred, else the first control in the nearest surviving landmark, else the composer. It never hands focus to a node that is inert, `aria-hidden`, `hidden`, `visibility:hidden`, disabled or in a closed `<details>`. Chart bars are now tracked. A control the person left on purpose (click on blank space, `blur()`, window blur) or the app hid is forgotten, so a later crossing leaves them where they are.
- **Found by the checker, fixed.** The first version called `Element.checkVisibility` unguarded. Safari before 17.4 lacks it, so on those iPhones the call threw inside the hand-off frame and focus stayed on `body`, owners included. Now guarded with a computed `visibility` fallback (which does not see a closed `<details>`; `laidOut` is the only guard there on old Safari, untested).
- **Tests.** Playwright 347 of 347 (306 baseline plus 41: `iphone-focus-matrix.spec.ts` 35, `iphone-focus-hardening.spec.ts` 6), none skipped; vitest 137; `tsc` clean; `e2e:sw` 8 of 8; the five Python files that read UI source 38; `ruff` clean. The matrix is built from the DOM (every tab-order control in 11 Chat-page states, 1280 to 800, 1024 to 390, 390 to 1280, 390 to 1024, 800 to 1280). Before the fix it found 266 failing control-crossings (106 distinct control and state pairs, nearly all "focus fell to body"); after it, 0, with an empty EXEMPT list and one documented IDENTITY_EXEMPT entry (see open defects). No existing assertion edited.
- **Mutations.** Builder: 14, of which 13 caught; one (TopBar owner removed) is redundant because the `aria-controls` tier reaches the same button. Checker (a different agent, on `773dab9`): 9 more, 4 of 9 caught; the 4 real gaps (disabled twin, landmark preference vs a decoy placed after the real control, tier order, the "focus already on a real control" guard) are now pinned by the hardening spec, each RED under its own mutation (6 of 6) and green on the restored file. One mutation (landmark fallback picks the last hit) is equivalent.
- **Independent check** (verdict VERIFIED WITH EXCEPTIONS): desktop DOM unchanged (`desktop-unchanged` 7 of 7, no component diff), listener order (the module's `change` listener runs first of 15), 23 probes on Library, Audit, Studio, Spaces, Amend, Trust, Runs, Admin, typed text and caret kept, composer kept, details-open case.
- **Open defects.** (1) The drawer's Role select has a twin in the lg top bar, but the LeftNav owner sends focus to the first nav link (pinned by an older test). (2) The matrix oracle shares the product's role and name logic, so tier priority is untested there; 80 of 542 control-crossings (15%) have no equivalent, so only "not body, usable" is asserted for them. (3) Only Chat-page states are enumerated. (4) On /ontology, narrowing from lg unmounts the filter input and its typed text is lost (app behaviour, not this change). (5) The 50-loop tests assert only the final state.
- **Still not verified.** A real iPhone or any WebKit (the stale rule assumes `matchMedia().matches` flips before Chrome's focus fix-up blur; Safari timing untested), VoiceOver, the iOS soft keyboard, Vite HMR adding a second listener (dev only), an open native select popup.

## 2026-11-16 - IPHONE-A11Y-04 (PHONE-APP-01, #512): focus follows the equivalent control when crossing lg, aria-expanded pinned

- **Routing.** Answers to #512 under EPIC-008 (#8). Closes defect 1 and 2 of A11Y-03's open list.
- **Focus on crossing lg.** Crossing swaps whole subtrees (phone drawer `div[dialog] > nav` against the lone lg `nav`, the Sources dock against the composer's Sources button), so the focused control was destroyed and focus fell to `body`. New `src/lib/useFocusHandoff.ts`: a module-level `change` listener on the shared lg media query (registered at import, so it runs before React's subscribers) snapshots the focused or last-focused control, a `requestAnimationFrame` restore asks the owner (LeftNav, SourcePanel, the TopBar toggle) for the equivalent control and focuses it only if the lost one is gone and focus fell to `body`. A survivor, a focused composer included, is never moved. Phone drawer link to the same href at lg (or the first link); lg nav link to the same tab or More pages; dock "Collapse sources" to the composer's Sources button. The lg DOM is unchanged.
- **aria-expanded.** The tab bar's More pages button and the top bar's nav toggle are asserted against the real open state at start, when open, and after Escape, a link tap and a backdrop tap (cream and graphite at lg). Inverting, hard-coding or removing either now turns a test red.
- **Tests.** Playwright 306 of 306 (285 baseline plus 21: `e2e/iphone-focus-cross.spec.ts` 17, `iphone-a11y-02.spec.ts` section D 4), none skipped; vitest 137; `tsc` clean; `e2e:sw` 8 of 8; the five Python files that read UI source pass (38). No existing assertion changed. CI on `bf0bb1f`: no check failed or running.
- **Independent check** (a different agent, on `bf0bb1f`, verdict VERIFIED WITH EXCEPTIONS): desktop identical in 32 combinations (dev and production build, outerHTML, computed styles, pixels), production CSS byte identical, one chunk, no dynamic imports. Listener ordering could not be broken (static imports, StrictMode, three dev hot-reload cycles, production preview: the 17 focus-cross tests pass). 25 mutations: 15 red, 5 not caught (never forgetting `last`, dropping the `isConnected` check on `last`, removing the "never move focus off a real control" guard, dropping `cancelAnimationFrame`, a duplicate resolver which is equivalent), 2 spec-weakness notes. The checker once left `TabBar.tsx` inverted (its runner did not cover that file); it restored it and the blob equals `HEAD`.
- **Open defects, most serious first.** (1) Still lands on `body` after a crossing: the phone tab-bar links and More pages button when widening (all pairs, both themes); the top-bar Role select, Manage Spaces, the scope chip and the dismiss backdrops when narrowing. A third crossing of a repeated round trip (drawer link, 1280, 390, 1280) also ends on `body`. (2) Every answer control is destroyed on a crossing and not handed off (confidence badge, SQL, Download CSV or Excel, Share answer, Show me why, chart bars, details summary): AnswerMessage, SimpleChart and AnswerRowsTable swap on `useIsLg` and none registers a resolver. The fix covers the nav, Sources and the toggle only; the root-cause class is "a per-owner repair leaves unlisted owners broken" (Cortex finding addendum 2026-11-16). (3) A stale last-focused control can pull focus (reproduced only by hiding a focused control by script). (4) Three test gaps: no spec for "clicked blank space, then crossing, nothing stolen"; stale `last`; the "unowned control" test asserts negatives only so `body` passes.
- **Still not verified.** A real iPhone or any WebKit, a real window blur, the iOS soft keyboard (a programmatic `focus()` from a frame callback should not raise it, inferred), VoiceOver. The comparison against the previous head covered the chat page only.

## 2026-11-15 - IPHONE-A11Y-03 (PHONE-APP-01, #512): no flash on crossing lg, nav dialog wraps a nav landmark, seven test gaps closed

- **Routing.** Answers to #512 under EPIC-008 (#8). Closes the open defects of A11Y-02.
- **Flash.** Narrowing from `lg` rendered the Sources sheet (and the nav in Operate mode) as a modal dialog with `inert` for one commit and blurred the composer. Cause (inferred): width and "open" were kept in two subscribers of one media query. Fix: independent states (`dockOpen`, `sheetOpen`, `navLgCollapsed`, `navDrawerOpen`), each reader derives the effective value from its own `useIsLg()`; the reseed-during-render from A11Y-02 is gone. Over 150 fast 1280 to 800 round trips the checker saw 0 dialog or inert frames, 0 mutations, 0 composer blurs (the previous head: 62 to 73 blurs, 310 to 511 mutations). Filed in Cortex `docs/subagents_findings`.
- **Nav markup.** Below `lg` the drawer is `<div role=dialog aria-modal aria-label="Primary navigation">` around `<nav aria-label="Primary">`. At `lg` the DOM is unchanged (24 desktop scenarios, `outerHTML` identical after normalising the session id).
- **Behaviour change, product owner to confirm.** A dock or nav rail collapsed at desktop width now stays collapsed after a trip through phone width, for Sources and the nav (before: every crossing reset it). Fresh loads match the previous defaults in both modes. Nothing new is persisted.
- **Tests.** `e2e/iphone-a11y-02.spec.ts`, 18 tests: per-frame sampler (rAF plus MutationObserver) on four crossings, dock and nav memory, exact desktop nav name, phone dialog structure, "Show me why" busy guard / `aria-disabled` / dimmed style, sheet inert off the Chat route, opener removed while open, invoker inside the container (through `e2e/harness/modalFocusHarness.tsx`, dev server only, not in the production bundle). Playwright 285 of 285 (267 baseline plus 18), none skipped; `tsc` clean; vitest 137. One vitest assertion changed (`sourcesStartOpen` is no longer used by `AppContext`; it now pins the two states and the exported hook), and so did its Python mirror in `tests/test_studio_mobile_layout.py`.
- **CI miss.** `89be214` failed `lint-type-test`: that Python mirror still required `sourcesStartOpen`, and nobody ran the Python layout files after the change. Fixed in `7f8d97b` with the same intent; CI on `7f8d97b` had no failed check.
- **Independent check** (a different agent, on `7f8d97b`, verdict VERIFIED WITH EXCEPTIONS): 27 mutations of source and 3 of the sampler; the new spec is red on the previous head in 7 of 18 tests. The harness is not in `vite build` output.
- **Open defects.** (1) Regression: widening past `lg` with the nav drawer open (or narrowing with the dock's "Collapse sources" focused) unmounts the focused control, because the dialog `div` and the `nav` are different elements, and focus ends on `body` (before: it stayed on the link). (2) `aria-expanded` on the tab bar and top bar is pinned by no test (inverting either is uncaught). (3) The vitest pin is a source-text grep: a reader that ignores width keeps vitest green; only Playwright catches it. (4) Tailwind scans `e2e/iphone-a11y-02.spec.ts`, so the production CSS gains one unused `.blur` rule (+212 bytes). (5) The new spec has one `waitForTimeout(400)` (negative assertion); `e2e/` is outside the tsconfig include, so the spec and harness are not type-checked. (6) `setProductMode` now resets the lg rail state even at phone width.
- **Still not verified.** A real iPhone or any WebKit, VoiceOver, soft-keyboard behaviour on iPadOS, a true single-commit transient (`setViewportSize` delivers each resize alone).

## 2026-11-14 - IPHONE-A11Y-02 (PHONE-APP-01, #512): nav drawer is a modal dialog, narrowing keeps Sources closed, focus returns to the opener

- **Routing.** Answers to #512 under EPIC-008 (#8). Closes three defects found by the A11Y-01 checker.
- **Nav drawer.** Below `lg` the open drawer is `role=dialog`, `aria-modal`, named "Primary navigation"; the top bar, main and tab bar are inert while it or the Sources sheet is open. At `lg` the nav keeps `aria-label="Primary"` and no role.
- **Narrowing.** `AppProvider` re-seeds the Sources panel when `useIsLg()` flips (closed below `lg`, open at `lg`), so 1280 to 800 no longer opens the sheet over a composer draft. Product call to confirm: growing back to `lg` re-opens the dock even if the user had collapsed it.
- **Focus return.** `useModalFocus` returns focus to the control that had it when the overlay opened (the "Show me why" button), falling back to the old selector. "Show me why" uses `aria-disabled` plus a click guard instead of `disabled`, because Chrome drops focus from a disabled button.
- **Tests.** Builder: Playwright 267 of 267, `tsc` clean, vitest 137. One existing test changed: the stray-focus test removes `inert` from the header first (it models a browser that ignores inert); the checker judged this legitimate. CI on `bd76919`: no check failed or running (no browser tests in CI).
- **Independent check** (a different agent, on `bd76919`, verdict VERIFIED WITH EXCEPTIONS): Playwright 267 of 267, no skips; desktop `outerHTML` equal to `a48ffd9` except the "Show me why" class string (`disabled:opacity-50` became `aria-disabled:opacity-50`) in answered states; `useModalFocus` does not re-run or steal focus while open (checked in drawer and sheet); Esc, backdrop and close button return focus to the opener for sheet and drawer.
- **Correction.** The code comment claimed no committed render ever shows the sheet open at phone width. False: on 1280 to 800 and 1024 to 390 one transient commit renders the dialog, sets inert and moves focus to "Collapse sources" for a frame, then reverts. No painted dialog in a per-frame sample, but the composer loses focus for a frame. Cause is inferred (child media-query listeners run before the provider's). The comment is corrected. On iPadOS a focus blur may dismiss the soft keyboard: not checked.
- **Mutations.** 20 run: 13 red, 7 not caught. Open gates: "Show me why" busy guard, `aria-disabled` and its styling (nothing tests them); desktop nav label (a mutation to "Primary navigation" at every width passes, because role name matching is by substring); Sources sheet inert on a non-chat route; opener removed while open; invoker inside the container.
- **Open, not fixed.** `role=dialog` on `<nav>` is not a permitted ARIA role for `nav` (inferred, no axe in the repo); a `<div role=dialog>` around the `<nav>` is the safer markup, and while the drawer is open no navigation landmark remains. The transient flash above. After picking a nav link focus stays on "More pages" (not diffed against before). No busy cue besides text and `aria-disabled` (no live region). Collapsing the dock is lost on any round trip through phone width.
- **Still not verified.** A real iPhone or any WebKit, VoiceOver or NVDA, a live Cortex answer on the phone layout.

## 2026-11-14 - IPHONE-A11Y-01 (PHONE-APP-01, #512): phone answer DOM order equals visual order, Tab trap hardened

- **Routing.** Answers to #512 under EPIC-008 (#8), as PWA-04 and PWA-05. Not a founder override.
- **Answer order.** Below `lg` each block of an answer is built once and placed once by `useIsLg()`, so DOM order is the drawn order (no `max-lg:order-*`). Before, every checked case had 1 or 2 adjacent DOM-versus-visual inversions; now 0 in 26 cases each at 390x844, 320x568 and 844x390 (5 each at 375x667, 430x932).
- **Tool strip.** `role=group` named "Answer tools", a right-edge fade while chips are hidden (`data-more`). All 11 chips at least 44px by 59px, contrast 5.6:1 or better.
- **Trim (product decision for the founder).** An abstained answer with no rows drops the SQL, Excel, BI stubs, Check accuracy and Sources chips when they have nothing behind them. Share answer, Trust runs and the audit link stay. Real loss: the Excel cover sheet (receipt, text, `sql_used`, `ask_mode`) has no other phone path.
- **Tab trap.** `useModalFocus` recomputes the stops on every key, skips disabled, inert, hidden, zero-size and `tabindex=-1` controls, treats a radio group as one stop, pulls stray focus back in, and with zero stops keeps focus where it is.
- **Independent check** (a different agent, on `3c8aab1`, verdict VERIFIED WITH EXCEPTIONS): `tsc` clean, vitest 137, two Python layout files 15, `ruff` clean, full Playwright 258 of 258 twice, none skipped. Tab and Shift+Tab 40 times each in a 30-source sheet, the empty sheet and the drawer: focus never left. CI on `3c8aab1`: four checks green (CI runs no browser tests).
- **Correction.** "lg DOM exactly as origin/main" is false. Against `HEAD~1` the lg DOM is identical after stripping dead `max-lg:*` class tokens (116 of 116 captures; computed styles equal). Against `main` it differs because of earlier branch commits (`data-testid` on the article, `display:contents` wrappers, `tap-pad`, rewritten chart and table components).
- **Mutations.** 18 single-line mutations run: 11 turned a test red (M14, no forward wrap, only its first failures were confirmed) and 7 did not (trim applied with rows; phone swap of abstain note and answer text; phone panels before the strip; alt/ctrl/meta guard removed; stop list cached on first press; strip role and label dropped; no ResizeObserver). Those seven gates are open. Stop-list caching at open was not run.
- **Open defects, not fixed here.** (1) The nav drawer is a bare `<nav>` with no `role=dialog` or `aria-modal`, and the top bar is not inert. (2) Narrowing from lg to 800 opens the Sources sheet uninvited and moves focus into it. (3) After Esc, focus returns to the top-bar Sources button, not the "Show me why" button that opened the sheet. (4) Crossing `lg` remounts the answer: Details closes, focus on a tool falls to body.
- **Still not verified.** A real iPhone or any WebKit. A live model answer on the phone layout. Browser suites are not in CI.

## 2026-11-13 - CI: the pytest shard gate was made to fail on purpose, and one hole was closed (F-TBD-42)

- **Red test.** A probe test that always fails was pushed to the branch (`252827d`). Its shard concluded `failure`, the other two shards ran to `success`, and `lint-type-test` concluded `failure` (not skipped), printing `protected-paths=success contract-pin=success pytest=failure`.
- **Hole found.** A probe file with a syntax error showed that `scripts/ci_pytest_shard.sh files` exited 0 and left the file out of its shard: bash drops `-e` inside `$(...)`. `verify` already failed, so `lint-type-test` would have been red, but the shard itself was not. Fixed with `inherit_errexit` (`8810387`). On the probe head (`3a9c7ca`) all three shards and `lint-type-test` concluded `failure`.
- **Cause in the log.** The shard failed with exit 2 and no reason. The script now prints pytest's collection error and one error line (`37a24f4`).
- **Probes removed.** `git ls-files tests | grep zz_ci_gate` prints nothing.

## 2026-11-13 - CI: pytest runs as three shards, the 30 minute cap is unchanged (F-TBD-42)

- **Measured.** On four PR heads (#510, #519, #521, #522) pytest was 96 to 97 percent of `lint-type-test`: 22.0 to 26.6 min of a 22.9 to 27.7 min job. Everything else (install, ruff, mypy, import linter, scoring, UI) was 42 to 61 s. The same suite varied by about 4.5 min between runners.
- **Change.** `.github/workflows/ci.yml` only, plus `scripts/ci_pytest_shard.sh`. pytest moves to a matrix job, `pytest (shard K of 3)`, one pytest process per runner, each under the same 30 minute cap. Each shard takes every third test file from pytest's own collection order. No test, fixture, assertion or product file changed. Nothing is deselected.
- **Gate.** `lint-type-test` keeps its name. It fails unless `protected-paths`, `contract-pin` and every shard are green, and on every run it checks that the three shards collect exactly the ids `pytest tests/` collects, each once. The check was shown to fail on a dropped file and on a doubled file.
- **Proof.** At `ebe65cc`: `pytest tests/` collects 3900 ids and the shards collect the same 3900 (1441 + 1231 + 1228). CI on the branch: 3791 passed, 75 skipped, 34 xfailed summed over the shards, the same as the single job. Locally, per test id, the three shards gave the same outcome as one single-process run for 3899 of 3900 ids; the other one, `tests/test_conn_pool_01.py::test_serving_abstain_tickets_follow_the_flag`, is timing-sensitive on the slow local box (it failed in the single run and passed in the shard run) and passes in CI in both layouts.
- **Timing.** First CI run of the branch: shards 5 min 7 s, 8 min 13 s, 12 min 8 s; `lint-type-test` 1 min 21 s; workflow start to finish 13 min 40 s. One run, so runner variance is not measured for the new layout.
- **Not done.** No fixture-scope change and no `pytest-xdist`: 49 test files reach the app without their own `DMS_WAREHOUSE_DB` and share the default DuckDB file, so one pytest process per machine still holds. `tests/test_conn_pool_01.py` is about a fifth of pytest time and now sets the longest shard.

## 2026-11-13 - IPHONE-PWA-05 (PHONE-APP-01, #512): one-row phone composer, service-worker suite

- **Routing.** Same as PWA-04: this answers to #512 under EPIC-008 (#8). The commit messages of `cdff5c9`, `fb1dc40` and `03c59be` say "Founder override, not in the PRD ledger"; that wording is stale and wrong.
- **Composer.** Below `lg` the Chat composer had a separate row for the scope chip and the Sources button. Both opened the same sheet, and the chip repeated the Space name the top bar already shows. The phone row is now: text field, one Sources control (icon plus the count of sources in scope, the full scope text in its accessible name), Ask. The chip renders only at `lg`. Measured: thread 578 to 630px at 390x844 (fixed chrome 31.5% to 25.4%), 401 to 453px at 375x667 (39.9% to 32.1%); field 231px wide at 375; a 60-character question takes 3 lines, was 4. The demo and offline banners are untouched (rule 11).
- **Independent check** (a different agent, on `fb1dc40`, verdict VERIFIED WITH EXCEPTIONS): desktop identical to a build of `main` at 1024, 1100, 1280 and 1500 in both modes (boxes, fonts, colours, accessible names, pixel diff 0 on re-capture); seven phone sizes from 320x568 to 844x390 with every control inside the viewport and every hit area at least 44px; two full Playwright runs with no test changing outcome. It found four defects and seven mutations no test caught.
- **Defects it found, fixed in `03c59be`.** While an answer is pending, Ask widens to Queue and the long placeholder was cut mid-phrase on every phone under about 460px (the test checked height only): the pending placeholder below `lg` is now "Next question…". At 320px the idle placeholder wrapped and clipped: below 360px it is "Ask a question…". The Sources control reserved no width for its count, so the field jumped 6px on load. After a Space switch the previous Space's source count stayed under the new Space's name for about 3 s, on `main`'s desktop chip too: the count is now keyed by Space.
- **Gates.** `e2e/iphone-chrome.spec.ts`, 94 tests: placeholder fit by canvas measure for idle and pending at five widths in both modes, unknown count shows no number, 3-digit count fits, control order, icon size, hit areas for all three controls, desktop name and word at 1280 and 1024, landscape in both modes, composer block at most 64px, sheet open hides the control, a Space switch never shows the old count. The builder turned each red with a mutation; four further mutations of a third run (null count shown as 0, long pending placeholder, count not keyed by Space, reserved width removed) turned 10, 10, 2 and 10 tests red.
- **Service worker.** `npm run e2e:sw` builds the production bundle outside the repo, serves it with `vite preview` (SPA fallback, the condition behind the earlier cache bug) and runs 8 tests against the real `public/sw.js`: registration, a missing asset is never cached, offline reload renders the shell, an uncached file URL offline is a network error, no `/api`, `/v1` or `/health` response is cached, a stale asset is pruned, non-ok, non-HTML and redirected responses are not stored, an older build's cache is dropped on activate. 17 mutations of the built worker each turned a test red; one more (handling non-GET requests) changes nothing a user can observe and has no test. No defect found in `sw.js`.
- **Tests.** e2e 191 of 191 across 12 specs, none skipped (Cortex up); `e2e:sw` 8 of 8; vitest 137; `tsc` clean; the two Python layout files 15 passed. One run during the fixes had `studio-mobile.spec.ts:285` fail once and pass on five reruns; not reproduced since.
- **Still not verified.** A real iPhone or any WebKit: every measurement, including placeholder fit, is Chromium. A live model answer on the phone layout. Neither browser suite runs in CI. A redirected navigation response cannot be produced in the service-worker test. Not fixed: the desktop chip shows "0 sources" while the count is unknown (as on `main`); the Sources sheet is `aria-modal` but does not trap Tab (as before this change). Not PASS.

## 2026-11-13 - IPHONE-PWA-04 (PHONE-APP-01, #512): independent verification of #510, five weak gates closed

- **Routing.** No longer an override. PRD agent verdict F-TBD-19 (provisional, not yet in PRD-001): the phone work belongs to EPIC-008 (#8), which the founder reopened on 2026-11-12. Ticket #512 PHONE-APP-01 is the one PR #510 answers to. #513 PHONE-PATH-01 (upload, grounded ask and truthful scope on a phone) is not covered by #510.
- **Independent run** (a different agent, on `5272972`, verdict VERIFIED WITH EXCEPTIONS): e2e 92 of 92 twice with no test changing outcome; vitest 136; `tsc` clean; the two Python layout files 15 passed. Desktop compared against a build of `main` at 1280x800 and 1024x768, both modes, 9 routes plus chat after three questions: pixel diff 0 except one frame caught mid smooth-scroll, identical once settled. Phone at 390x844 and 375x667 by its own script: 0 controls under 44px, 0 text under 12px, 0 overflow, answer sentence on screen after each question. Offline cache on a production build: all four checks held. No product defect found.
- **What it refuted.** Nine single-line mutations of its own choosing: four turned a test red, five did not. The PWA-03 entry's "17 mutations ... each turned a test red" is true of those 17 and said nothing about these five.
- **Gates closed in this entry** (each of the five now turns a test red): the script breakpoint (`LG_MIN_WIDTH_PX`) disagreeing with the stylesheet's `lg` between 1024 and 1099px; desktop scrolling to an answer's top instead of the thread's end (the old test's title claimed this and asserted something else; it is now two tests); the IME `keyCode === 229` guard on its own; the Sources sheet's minimum height; the shell's safe-area padding (a source pin, because emulation reports no inset).
- **Also.** Demo banner contrast is asserted in the graphite theme too. README said the home-screen label is "DMS"; it is "netie DMS" (`apple-mobile-web-app-title`).
- **Correction to PWA-03's headline.** "e2e 92 of 92" includes `library-receipt.spec.ts`, which needs a Cortex engine on :8010 for the compliance gate.
- **Tests.** e2e 97 of 97 across 11 specs, none skipped (Cortex up); vitest 137; `tsc` clean; the two Python layout files 15 passed.
- **Still not verified.** A real iPhone (#512 A10). A live model answer on the phone layout. `public/sw.js` has no automated test: the evidence is two hand-run checks on a build, mine and the verifier's. A populated Ontology page (Cortex answers 404 for it). `theme-color` is the cream colour only, so the installed app's chrome is not themed in Operate mode. Not PASS.

## 2026-11-12 - IPHONE-PWA-03: independent checks, desktop restored, offline cache fixed

- **Routing.** Same founder override. Not in the feedback ledger.
- **Why.** Rounds 1 and 2 passed their own tests. This round ran two build-then-verify chains and four read-only checks (a measured audit at four phone sizes, a comparison of every desktop route against a build of `main`, a review of the branch diff, a live Cortex bring-up). Both verifiers returned FAIL and every check found defects.
- **Correction to PWA-01 and PWA-02.** Those entries say desktop is unchanged. It was not: 7 visible changes at 1280px. All are restored: the scope chip width, the derived-ontology card (now below `lg` only), the Ontology unavailable state and tab spacing, metric row height, the table pager height, the ranked chart's row font. `e2e/desktop-unchanged.spec.ts` and three reference-value chart tests pin them.
- **CI.** `f12b58f` failed `lint-type-test`: `tests/test_studio_mobile_layout.py` mirrors the vitest layout pins and still pinned the old phone layout. Fixed in `9051848`. The Python suite had not been run because no Python file changed; that reasoning was wrong.
- **Offline shell.** `sw.js` cached the SPA fallback (200 `text/html`) under a missing asset's URL for good, never pruned old builds, and served the shell for a file URL offline. Fixed and checked on a production build against the old one. A redirected response is never stored as the shell.
- **Phone, behaviour.** A finished answer scrolls to its top, not its end. Tapping a figure opens Sources. Sources stays reachable in landscape. The Sources sheet and the drawer move focus in, close on Escape, return focus and make the page behind inert. More is the active tab on a page that is not a tab. The New menu has 44px rows and closes on Escape or an outside tap (all widths). An IME candidate confirmed with Enter does not send. Demo banner contrast in cream below `lg` is 5.8:1 (was 3.94:1).
- **Phone, layout.** No text under 12px. iOS Safari gets a one-time install hint. Follow-up questions are one swipeable row. The hamburger is desktop only. Small phones show suggestions without scrolling.
- **Tables.** Below `lg` the first data column stays in view (capped at 45vw), a fade shows while columns are hidden, the pager is 44px with "Rows a to b of n".
- **Charts.** Below `lg` a tapped bar shows its label and exact value under the chart; one-row answers draw no chart; negative bars are hatched; more than 8 categories scroll inside the box. All widths: bars are focusable buttons labelled "label: value".
- **Other lane's spec.** `e2e/library-receipt.spec.ts` had two ambiguous `getByLabel("Space")` locators (present on `main`, never reached without Cortex). Made exact.
- **Tests.** e2e 92 of 92 across 11 specs, none skipped; vitest 136; `tsc`, build, `ruff` clean; `tests/test_studio_mobile_layout.py` and `test_walk_buyer_studio.py` 15 passed. 17 mutations on the new phone and desktop assertions and 4 spot-checked table and chart mutations each turned a test red. `library-receipt` passed 2 of 2 with a local Cortex (core profile, dev mode) on :8010.
- **Not verified.** No real iPhone. No live model answer: live ask mode with no OpenVault returns an honest ABSTAIN (`insights_bearer_missing`, no values). The offline check is a script run by hand on a build, not yet a test. The full Python suite was run by CI on `01d282a` (green), not on the final commit. Not PASS.
- **Found, not fixed.** The Ontology page proxies to Cortex `GET /dms/ontology`, which this Cortex answers 404 (and tests that it does), so the page always shows unavailable. On desktop `main` draws a 1036px chart for a one-value answer. The first two suggested questions abstain in demo mode.

## 2026-11-12 - IPHONE-PWA-02: one-handed phone use, answer first, ontology on a phone

- **Routing.** Same founder override as IPHONE-PWA-01. Not in the feedback ledger.
- **Tab bar.** Below `lg` a bottom tab bar holds Chat, Library, Spaces, Trust (Ask mode) or Chat, Library, Studio, Ontology, More (Operate mode). More opens the existing drawer. The drawer closes on Escape and its rows are 44px.
- **Answer first.** On a phone the badge row stays on top, then the sentence with the figure, table and chart. The eleven tool links moved under the answer as one swipeable row of 44px chips. Whatever a tool opens (SQL, check note, drill rows) appears under that row. Desktop order is unchanged.
- **Targets.** Below `lg` every button, select, text field and `summary` in a page is at least 44px tall. Inline controls inside a sentence keep their text size and pad the hit area with `::after` (`.tap-pad`).
- **Sources.** Below `lg` the Sources panel is a bottom sheet (40% to 75% of the height) with its close control in reach. It was a right-hand drawer.
- **Composer.** One line on a phone, grows to about five. The in-thread demo notice is hidden below `lg`; the permanent banner and the per-answer `demo` tag stay.
- **Ontology.** Below `lg` the Map tab is a list plus a neighbourhood view (tap an object, see its links, tap a link to move). The 42rem SVG stays at `lg`. An unreachable engine shows one honest panel with the API hint, not an empty list. Tabs are one scrolling row.
- **Derived ontology.** Spaces shows a read-only card of what ingest derived for the active Space, from the existing `GET /v1/spaces/{id}/ontology`: objects, links, `unverified` tags and the violation text. It never says certified and never calls the derive route. Measures are stated as steward-declared.
- **Fix.** `SpacesPage` kept an "aborted" error from a superseded sources fetch and showed it in place of the list.
- **Test pins changed.** `sourcePanel.test.ts` pinned the right-hand drawer width; it now pins the bottom sheet.
- **Tests.** New `e2e/iphone-onehand.spec.ts` (9) and `e2e/iphone-ontology.spec.ts` (5). One-hand: 7 of 9 failed before the change; the 2 tab-bar tests were written after the bar. Ontology: 5 mutations each failed their test; the `derived:false` test was not mutation-checked. After: 41 of 41 across seven e2e specs, vitest 135 passed, `tsc --noEmit` and build clean. Same stack as IPHONE-PWA-01 (demo ask mode, no Cortex, Chromium emulation). The ontology screens were tested against stubbed API responses in the backend's shape, not a live derived ontology. No real iPhone. Not PASS.

## 2026-11-12 - IPHONE-PWA-01: the UI installs to an iPhone home screen

- **Routing.** Built on a founder override in session. Not routed through the `prd-agent` or the feedback ledger (neither was reachable). Needs a ledger entry.
- **Install.** `apps/ui/public/manifest.json` (standalone), 180 / 192 / 512 px icons, iOS home-screen meta tags, `viewport-fit=cover` with safe-area padding. No native binary, no new dependency.
- **Offline shell.** `apps/ui/public/sw.js` caches the app shell and hashed `/assets/*` only. `/api`, `/v1` and `/health` are never intercepted, so no answer is served from a cache. Production builds only.
- **Rule 11 fix.** Below `lg` the Sources opener was fixed under the top bar and covered the right third of the demo banner. It now sits in the chat composer row. The 8rem right gutter that made room for it is gone.
- **Phone layout.** Top-bar controls are 44px. Text fields are 16px below `lg`. Library stacks the tree above the detail. Page padding is 16px.
- **Tests.** New `apps/ui/e2e/iphone-pwa.spec.ts` (8 tests at 390x844). It failed 7 of 8 before the change, and the eighth failed once it waited for the banner. After: 27 of 27 across the five e2e specs that need only the API, vitest 130 passed, `tsc --noEmit` clean. Stack was DMS API in `DMS_ASK_MODE=demo` without Cortex, OpenVault or Postgres, in Chromium iPhone emulation. `e2e/library-receipt.spec.ts` (1 test) failed at its ingest setup with `403 gate_unavailable` because Cortex was not running. The Python suite was not run (no Python file changed). No real iPhone and no live Cortex ask were tested. Not PASS.

## 2026-10-31 - ACT-02 fix 5: a reused entry id is never voided

- **Reused entry id.** When Cortex returns an entry id that already backs an earlier, committed decision (`LedgerEntryReused`), apply and decline no longer append `action.*.void` naming that id (it put "did not commit" on the ledger over a real decision). They answer 409 `ledger_entry_reused` with `reused_entry_id` and `voided: false`, roll back, and append nothing. The entry Cortex really wrote for the refused attempt cannot be named, so it is disclosed as an orphan. Other refusals after the append (`receipt_mismatch`) still void the entry they name. DR-0008 item 4 updated (still Proposed).

## 2026-10-30 - ACT-02 fix 4: a verbatim approval_ref carries no NRIC or card

- **approval_ref.** Since fix 3 keeps the ref verbatim, a ticket-shaped ref that embeds an NRIC (`CHG-900101-14-5678`, `NRIC900101145678`, even after a letter prefix) or a Luhn-valid card number (`REF-4111-1111-1111-1111`) is refused with 400 `approval_ref_invalid` before any write, instead of reaching the immutable ledger as given. Ordinary numeric tickets (`CHG-2026-1030-4417`, `INC-60123456789`) are kept. No new refusal code. DR-0008 item 8 updated (still Proposed).

## 2026-10-30 - ACT-02 fix 3: identifiers are kept verbatim, one actor spelling, a dead record is voided

- **Evidence ids.** The PII masker no longer runs over the evidence keys `audit_id` and `reverts_decision_id` (it rewrote about 3% of UUID4 and 7% of 64-hex ids, so the pinned `evidence_audit_id` pointed at nothing and the proposal could never be applied). They are kept verbatim and shape-checked; a non-id value is refused at propose (400 `evidence_id_invalid`, a new refusal code).
- **approval_ref.** Validated by shape and kept verbatim instead of PII-masked, so `CHG-2026-1030-4417` and `CHG-2026-1031-9999` stay distinct on the ledger, in the confirmation row and in the decision row. One ASCII ticket token of 3-200 characters with a letter; an email, a spaced narrative, a bare NRIC/phone/card number or a secret is refused (400 `approval_ref_invalid`, a new refusal code) before any write.
- **Actor.** The configured actor is parsed with `uuid.UUID`; the shipped default is refused in any spelling (hyphenless, braced, `urn:uuid:`), and the canonical form is what the gate, the ledger actor, `created_by`, the confirmation row and the decision row receive. The core `_require_actor` canonicalises the same way.
- **Record failure.** A non-refusal failure inside `record_decision` after the Cortex append (the database dies) now voids the known entry (`action.*.void`, `reason: record_failed`) and answers 503 `record_failed_after_append` with the entry id, instead of a 500 that left an unvoided `verified: true` entry.
- **Docs.** DR-0008 updated (still Proposed).

## 2026-10-30 - ACT-01 fix 2: who approved is bound at apply, evidence is what was pinned

- **Binding.** Apply and decline write their actor and masked `approval_ref` (and a decline's masked `decline_reason`) to the new append-only `dms.action_confirmations` row for the version, in the same transaction. `record_decision` reads them back and refuses a caller record that names another ref or actor (`ReceiptMismatch` on `approval_ref` / `actor_id`); the decision row stores the bound values.
- **Evidence.** The receipt's evidence must equal what propose pinned (plus the bound `decline_reason` on a decline). A key added at record time, `audit_id` included, is refused (`ReceiptMismatch` on `evidence`). Propose refuses evidence that pins `decline_reason`. `decline_action_version` takes `reason=`.
- **Refused record.** Apply and decline hold a savepoint until `record_decision` stores the decision; any refusal rolls it back, so a caller that commits anyway keeps no write, no status flip and no binding.
- **Masking.** Integers in evidence are masked by their text. A key value that reads as PII or is longer than 200 characters is refused at propose (`key_value_invalid`, a new refusal code). An actor that is not a user id and reads as PII is refused (`ActorRequired`). A reason that masks past 500 characters is refused at propose.
- **Docs.** DR-0008 items 6-9 updated (still Proposed).

## 2026-10-30 - ACT-02: the route demo has no shared-server default

- **Demo.** `act_02_route_demo.py` no longer defaults to `127.0.0.1:5432`; it refuses (exit 2) unless `ACT02_DEMO_URL` is set, as `act_01_writeback_demo.py` already does. The demo creates, migrates and drops a database and grants cluster-wide roles, so it must name a scratch server.

## 2026-10-30 - ACT-02: carries the ACT-01 receipt fix to the routes

- **Refusals.** `actor_required` (403), `receipt_mismatch` (409, with `field`) and `ledger_entry_reused` (409) are mapped. A receipt refused after the Cortex append appends an `action.apply.void` / `action.decline.void` and rolls the write back.
- **PII.** The decline's ledger payload carries the masked `approval_ref` and reason, as the receipt does.

## 2026-10-30 - ACT-01 fix: the receipt is rebuilt from the database, not trusted

- **Receipt.** `record_decision` rebuilds every receipt field from the stored version, its pins and the writeback row the version last wrote, and refuses a caller record that differs (`ReceiptMismatch`). A forged `applied` for a pending version, and a real apply recorded as `declined`, are refused; the real receipt can still be written. The Space is the proposal's own (`space_id`, if passed, must match). One Cortex entry id backs one pointer (`LedgerEntryReused`).
- **Pins.** `dms.action_proposals` also pins the one version id and the whole-diff sha256. `create_proposal_version` refuses a second version on an action proposal (`ActionVersionFixed`). Apply recomputes the expected hashes, summary and cited `audit_id` from the spec and refuses a diff that disagrees, so a stale proposal cannot be re-armed.
- **PII.** Evidence, `approval_ref` and reason are secret-scrubbed and PII-masked (the `0005_ask_audit` masker) before they reach the append-only row.
- **Identity.** Apply and decline refuse a blank, `None` or shipped-default actor (`ActorRequired`); `action_decisions.actor_id` records it. DR-0004 Option A, no dual-control claim.
- **Inputs.** Decline checks `approval_ref` before it flips the status. `approval_ref` needs 3 visible characters (code and table CHECK). Values are ASCII digits, at most 40 significant digits. The VerifyFailed branch is tested. The demo needs an explicit `ACT01_DEMO_URL`.
- **Not fixed.** The advisory-lock unlock on an aborted transaction (pre-existing `advisory_lock.py`, shared with main's confirm) is left for its own ticket.

## 2026-10-30 - ACT-02: governed action routes behind DMS_ACTIONS

- **Flag.** `DMS_ACTIONS` defaults 0; only `1` is on. Off, nothing under `/v1/amend/actions` matches: every method and body (malformed JSON included) gets main's 404 bytes, and `/openapi.json` hashes the same as origin/main `58fcaa5` (`scripts/verify/act_flag_off_parity.py`). No route is in the schema with the flag on either. `app.py`, `settings.py`, `chat.py` and MCP `TOOLS` are untouched.
- **Routes.** types, proposals (list, propose, apply, decline), objects, decisions (list, get, revert). Each calls `compliance_gate` (`action.*`) in its own body; mutations then require the steward grant and refuse the shipped default actor. List GETs require `space_id`.
- **Proof.** Propose refuses a key that does not match the source encoding (`BETA` -> 422 with candidate `SKU-BETA`) and evidence that is not a validated, executed, row-returning answer that read `inventory` (E9). Apply checks the ledger chain first, then in one transaction re-checks evidence, writes, re-reads, appends `action.apply` to Cortex and stores the pointer. A failed append writes nothing. A failed commit after the append makes a best-effort `action.apply.void` and answers 503 `commit_failed_after_append`. The receipt says `separation_of_duties.proven: false` and `source_system_changed: false`. Revert is a new proposal that still needs an apply.
- **Held files.** `wiring.py` (+1 function at the end) and `dms_executor/__init__.py` (+1 import line, needed so the import-linter exemption covers the new resolver).
- **Decision.** DR-0008 gains an ACT-02 addendum and is still Proposed; it needs the founder stamp.
- **Tests.** At `de09cd0`, Postgres 16 (scratch container), one file per process: `tests/test_act_02_flag_off.py` 10 passed, `tests/control_plane/test_act_02_routes.py` 11 passed, every other `tests/control_plane` file and every `tests/invariants` file passed, `ruff`, `mypy` (5 CI packages) and `lint-imports` clean. `act_02_route_demo.py` printed `ACT-02 PROOF OK @de09cd0d` against an in-process fake ledger (live Cortex not exercised). The full suite was not run. Not PASS.

## 2026-10-29 - ACT-01: governed action core behind DMS_ACTIONS

- **Flag.** `DMS_ACTIONS` defaults 0; only `1` is on. No route. Nothing on main calls the new code. With the flag off, propose, apply, decline and record refuse with `ActionsDisabled`.
- **Schema.** Alembic `0009_action_writeback` on `0008_ontology_approval_ref`: `dms.action_proposals`, `dms.action_writeback` (DMS-owned; no DELETE grant), `dms.action_decisions` (append-only: SELECT and INSERT only). RLS ENABLE + FORCE. No cross-schema FK.
- **Action.** One code-declared type, `inventory.set_reorder_level`. Writes the writeback table only, never a source system or an Excel file. Every apply needs a steward `approval_ref`. The plain amend confirm refuses an action version (`ActionRequiresApply`).
- **Proof.** Apply checks token and pinned spec digest, checks the before-state hash (ABA-safe), writes, re-reads and verifies the after-state hash. Refusals roll back to a savepoint. The decision points at `dms.ledger_ref`; the Cortex append is ACT-02.
- **Decision.** DR-0008 is Proposed and needs the founder stamp. DR-0007 is reserved for the #440 / #461 DR-0006 renumber.
- **Tests.** At `641bce4`, Postgres 16 (scratch container): the ticket command (`tests/test_act_01_spec.py`, `tests/control_plane/test_act_01_writeback.py`, `test_proposals.py`, `test_amend_receipt.py`, `tests/invariants`) was `137 passed`. One file per process, the same files plus `test_amend_space_scope.py`, `test_rls.py`, `test_verify_ledger.py` and `test_ask_audit_pg.py` all passed. `scripts/verify/act_01_writeback_demo.py` printed `ACT-01 PROOF OK @641bce4c`. The full suite was not run. Not PASS.

## 2026-10-30 - WIRE-19: contract 1.9.0 client, `document` and `reconfirm` badges

- **Defect.** The client generated from 1.5.0 had no `Badge.document` (Cortex 1.7.0). `Provenance.from_dict` raised ValueError, so a Cortex document answer reached the customer as HTTP 502 `submit_failed` (demo numbers with `DMS_DEMO_FALLBACK=1`). A Cortex `reconfirm` parsed, but DMS dropped its `{why, closest_question}` and showed "a confidence level this build does not recognise" with no Yes.
- **Client.** `contract/openapi-1.9.0.json` + `.sha256` copied from Cortex main `aae3cbc` by `scripts/sync_contract.py --version 1.9.0`. `generated/` regenerated with openapi-python-client 0.27.1, not edited. Testvectors byte-identical. CI contract-pin and health report 1.9.0. The pip floor stays `cortex-contract>=1.2.0,<2` (hard rule 2); CI builds the 1.9.0 wheel from Cortex.
- **Document.** Maps to the doc-RAG lane's amber `L2_VALIDATED`, never L0/L1. Route `document`, `sql_used` the no-SQL stub, the cited document cards kept (container = file), `drillthrough_token` null. E7 lets document cards go without a token only on route `document` with no executed SQL and no rows; a table card still needs one. An uncited figure still abstains (E9). UI Details copy says the documents answered.
- **Reconfirm.** ABSTAIN with no values, sources or token. The envelope offer carries Cortex's `why` and `closest_question`. Yes re-asks the closest question with `plan_sql_confirm=yes`. No sends the original question with `plan_sql_confirm=no` (Cortex logs the ticket) and always shows "not found in the database", even if Cortex returns an answer.
- **Tests.** `tests/test_cortex_19_badges.py`: 7 of 10 fail on `58fcaa5` (spec missing, Badge raises, document ask 502, reconfirm offer empty, Yes/No not sent to Cortex) and pass here. No DMS fixture encoded confirm-no as `session`; none changed.

## 2026-10-28 - DEF-VALIDATE-02: plain aggregates are not measure drift

- **Flag.** `DMS_DEF_VALIDATE` stays default 0. The change runs only when it is on.
- **Measures.** `COUNT(*)` and `COUNT`/`SUM`/`AVG`/`MIN`/`MAX` of one approved attribute or key, at a grain reached only through approved links, pass. Provenance is `derived:<agg>(<table>.<col>)`. The decision is the sqlglot tree.
- **Drift.** An alias that redefines an approved measure name, an aggregate over a column outside the ontology, and a nested or mixed-grain aggregate still reconfirm `measure_drift`.
- **Grant.** `ungranted` stays a direct abstain when the grant check fails. A granted table or column missing from the approved ontology reconfirms `not_in_ontology`. That code's disposition is `offer`. The envelope `code` is the identifier `not_in_ontology`, so #477 can park the SQL and Yes can stamp `yes:definition:not_in_ontology`.
- **Stack.** Rebased onto main `6bbc372e` (#480 GRADE-AO-01). PR base is `main`. Pin `279cbd85` was not edited.
- **WRONG risk.** More answers are served when the flag is on. The armed 52 run is the judge. This change does not run it.
- **Suite.** Clean tree `f5a8707`: `3633 passed, 44 skipped, 33 xfailed`, exit 0, 1433.83s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. n=348 not run. Not PASS. The docs commit that records this is later than `f5a8707`.

## 2026-10-28 - GRADE-AO-01: compile, steward-approve, grade the persisted store

- **Compile.** `scripts/verify/onto_compile.py` needs `DATABASE_URL`, `DMS_AO_COMPILE=1`, and `DMS_ONTO_PG=1`. It stores a proposed version and does not approve. A missing tenant row is inserted. No demo ontology payload.
- **Steward.** `onto_steward.py approve-version` is the only scripted approval. It requires `--approval-ref`, refuses an empty actor and the settings default actor, stores the ref in provenance, and logs the action. `grade52` never calls it.
- **Grade.** `grade52 --armed` with `DMS_ONTO_FROM_DATA=1` reads approved items from the Postgres store before the first question. Zero approved objects exits with `no approved ontology version`. `--all-flags` applies `ARMED_ALL_FLAGS_ON`, including `DMS_RECONFIRM_RUN_HELD=1`. Plain `--armed` leaves those flags off.
- **Stack.** Rebased onto main `df1f37f5` (#477). Pin `279cbd85` was not edited.
- **Suite.** Clean tree `b445494`: `3617 passed, 44 skipped, 33 xfailed`, exit 0, 1427.52s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. Postgres 16.15, alembic `0008_ontology_approval_ref`: `tests/test_grade_ao_01.py` `tests/test_onto_pg_01.py` `tests/test_onto_data_01.py` `tests/test_ao_key_01.py` with `DMS_ONTO_PG=1` were `26 passed, 0 skipped`. n=348 not run. Not PASS.

## 2026-10-28 - RECONFIRM-YES-01 rebased onto main 5980eef8

- **Base.** #479 is merged (`5980eef8`, ONTO-PG-01). The RECONFIRM-YES commits replayed onto that tip. No code conflict.
- **Suite.** Clean tree `e7028c7`: `3609 passed, 43 skipped, 33 xfailed`, exit 0, 1248.81s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. n=348 not run. Not PASS.

## 2026-10-28 - RECONFIRM-YES-01 rebased onto main 9abbe9b6

- **Base.** #476 is merged (`9abbe9b6`, AO-KEY-01). The two RECONFIRM-YES commits replayed onto that tip. No code conflict.
- **Suite.** Clean tree `9666b0f`: `3603 passed, 41 skipped, 33 xfailed`, exit 0, 1246.22s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. n=348 not run. Not PASS.

## 2026-10-28 - RECONFIRM-YES-01: Yes runs the held SQL, Chat shows the card

- **Flag.** `DMS_RECONFIRM_RUN_HELD` defaults to 0. Off, Yes still re-asks the suggested question.
- **Hold.** A def_validate reconfirm stores the SQL, the grantable set, the definition, and the reason code on the pending entry. Rows and secrets are not stored.
- **Yes.** With the flag on, Yes re-runs the grant check and the read-only check, then executes that SQL once. The answer sets `reconfirm_accepted` and provenance `yes:definition:<code>`, then `maybe_save_checked_sql`. An ungranted SQL at Yes time abstains. No still answers `not found in the database`.
- **Chat.** The reconfirm card (reason, definition, Yes, No) renders above Details. Ids: `chat-reconfirm-yes`, `chat-reconfirm-no`. Studio ids stay on the result view.
- **Suite.** Clean tree `9cbcb15`: `3600 passed, 41 skipped, 33 xfailed`, exit 0, 1291.33s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. n=348 not run. Not PASS.

## 2026-10-28 - DEF-VALIDATE-01: check generated SQL against the ontology store

- **Gate.** `DMS_DEF_VALIDATE` defaults to 0. On, AI-generated SQL is checked with sqlglot against `Ontology.from_store`: tables, columns, join edges, and measure expressions. The join read uses the vendored auto-ontology extractor.
- **Outcomes.** A pass executes. An undeclared join, a measure expression that is not approved, or a revoked item returns the #464 reconfirm envelope and shows the definition used. A PII-tagged column or an ungranted column abstains.
- **Provenance.** Every answer on this path carries the ontology version id and the item ids.
- **Stack.** Rebased onto main `ba9afb3d` (#475). PR base is `main`. Pin `279cbd85` was not edited.
- **Suite.** Clean tree `28935a2`: `1 failed, 3594 passed, 41 skipped, 33 xfailed`, exit 1, 1493s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. The failure is `test_sixty_ungranted_names_scrub_under_200ms` at 0.241s. That test alone passed. n=348 not run. Not PASS.

## 2026-10-28 - GRAIN-AI-01: question-to-grain reading, flag off

- **Flag.** `DMS_GRAIN_AI` defaults to 0. Off, `detect_supply_chain_grains` and `SUPPLY_CHAIN_GRAINS` stay the ask path.
- **On.** Grain candidates are approved items from `Ontology.from_store`. Two OpenVault readings (role alias `grain`, no model id) return grains and evidence spans. Low confidence or a split returns the #464 reconfirm envelope. No word list.
- **Plug.** `load_understand_question` calls `ai_first.understand_question` on this base (main `5522d7a`). The thin stand-in remains the ImportError fallback. `reading` stays None until the model sends a sentence.
- **Stack.** Rebased onto main `5522d7a` after #473 squash-merged. The ONTO-DATA commits are not on this branch. Pin `279cbd85` was not edited.
- **Suite.** Clean tree `60192e3`: `3589 passed, 41 skipped, 33 xfailed`, exit 0, 1252.29s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. n=348 not run. Not PASS.

## 2026-10-28 - ONTO-DATA-01 rebased onto main 8dd1e80

- **Base.** #471 is merged (`8dd1e80f`). The two ONTO-DATA commits replayed onto that tip. `STATUS.md` was the only conflict.
- **Suite.** Clean tree `967c6cb`: `3583 passed, 41 skipped, 33 xfailed`, exit 0, 1271s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. n=348 not run. Not PASS.
- **Stacked writers.** GRAIN-AI-01 (`cursor/grain-ai-01-e63b`, `194e26b`) and DEF-VALIDATE-01 (`cursor/def-validate-01-6520`, `3e01caa`) still sit on the pre-rebase tip `28824f9`. They should rebase onto this branch.

## 2026-10-28 - ONTO-DATA-01: ontology as revocable data

- **Store.** Alembic `0007_ontology_data` (revision 0003 is already `document_chunks`) adds `dms.ontology_versions` and `dms.ontology_items`. Kind is object, link, measure, grain, or pii. Status is proposed, approved, or revoked. Payload is JSON. Source, provenance, created_by, approved_by, and ts are on each item.
- **Routes.** `POST /v1/ontology/data/compile` stores the AO-VENDOR-01 `compile_source` proposal as proposed. `GET /v1/ontology/data/diff` compares that proposal with approved items. Approve and revoke are per item. A caller without the steward grant gets 403.
- **Serve.** `Ontology.from_store` serves approved items only. `DMS_ONTO_FROM_DATA` defaults to 0. On, the ask does not call `demo_ontology` or read `SUPPLY_CHAIN_GRAINS`. Off, existing ontology tests stay on the same path.
- **Stack.** Built on #471 (`cursor/ao-vendor-01-8b00`). Rebase onto main `c7d29ed2` after #471 merges. `DMS_AI_FIRST` stays default off. Pin `279cbd85` was not edited.
- **Suite.** Clean tree `c7921b2`: `3565 passed, 41 skipped, 33 xfailed`, exit 0, 1276s. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. n=348 not run. Not PASS.

## 2026-10-28 - AO-VENDOR-01: vendored auto-ontology compile, flag off

- **Pin.** NVIDIA `auto-ontology` `eb8dd0621d07db3033fe3fddc68f62ff72614610` copied under `packages/ao_vendor`. Apache-2.0. No git dependency. UI, auth, Helm, MCP, and apache/ossie are not included. Changes are in `packages/ao_vendor/MODIFICATIONS.md`.
- **Compile.** `DMS_AO_COMPILE` defaults to 0. On, `compile_source` returns an `OntologyProposal` with status `proposed` and `served` false. The LLM call is OpenVault FreeRoute, role alias `ontology`, and does not name a model. Prove pin `279cbd85` was not edited.
- **Suite.** Clean tree `8deab9a`: `3559 passed, 41 skipped, 33 xfailed`, exit 0. `DMS_SKIP_CONTROL_PLANE_TESTS=1`, `DMS_DEMO_FALLBACK=0`. n=348 not run. Not PASS.

## 2026-10-28 - WRONG-TRAP-01 rebased onto c7d29ed

- **Compile.** A compile serve abstains `ungrounded_measure:<name>` when that measure exists and the question does not name it. A binder lock, a rank window the binder already resolved, or a token in the measure name still compiles. A grain word that is only in the description does not. `DMS_AI_FIRST` stays off. On, an ungrounded multi-grain compile is not recorded as an example.
- **Stamps.** Every compile origin drops served model credit. A model-SQL abstain with an empty origin gets `plan_origin=generate_sql`.
- **grade52.** Grader 4. Printed `wrong` includes `refusal_wrong`. `not_scored` lists pin_mismatch ids. The tries line names `omitted_pin_mismatch`.
- **Suite.** `DMS_SKIP_CONTROL_PLANE_TESTS=1 DMS_DEMO_FALLBACK=0`: 3573 passed, 41 skipped, 33 xfailed. Exit 0.
- **Stub.** `grade52.py --main` at `7392972`: 52 correct=43 wrong=0 reconfirm=5, paths ai=0 rule=43 L1=23 compile=20, stamp_contradiction=0, metric ai_share=0/43 wrong=0. `--ai-first`: correct=0 wrong=0 reconfirm=48, ai_share=0/0. Label, not a score. Armed 52 was not re-run. Not PASS.

## 2026-10-28 - AI-SQL-SHIFT stub lines on the rebase

- **Flag off.** `grade52 --main` at `36f7bca`: 52 correct=43 wrong=0 reconfirm=5, paths ai=0 rule=43 L1=23 compile=20, metric ai_share=0/43 wrong=0. refusal_ok=3, refusal_wrong=0, gold_broken=1. Label, not a score.
- **Flag on.** `grade52 --main --ai-first`: 52 correct=0 wrong=0 reconfirm=48, paths ai=0 rule=0, metric ai_share=0/0 wrong=0. refusal_ok=3, refusal_wrong=0, gold_broken=1. `0/0` is not a share. Not PASS.
- **Suite.** `DMS_SKIP_CONTROL_PLANE_TESTS=1 DMS_DEMO_FALLBACK=0`: 3565 passed, 41 skipped, 33 xfailed. n=348 not run.

## 2026-10-28 - AI-SQL-SHIFT stage 1 rebased onto main

- **Flag.** `DMS_AI_FIRST` stays default off. Off, the ask path matches main: VQ-RAG (`embedder=`), the live harness (`demo_gate=`, pacer), and the DuckDB 2.0 stated-value probe.
- **On.** A granted L1 phrase and a compile that would have been submitted are prompt examples. They are not submitted and not served. Ungranted, hostile, and other direct refusals stay direct. A contract SQL that would have been served is not the answer.
- **Understanding.** `understand_question` in `dms_executor.ai_first` is the step a later GRAIN-AI ticket calls. It joins active examples onto the question and leaves `reading` empty. No word list. No model name.
- **Pin.** Cortex scan sha `279cbd85` is unchanged. Example rows are not an Insights body field. `model` and `strict` stay stripped.
- **Not this change.** The flag is not default on. No UI card. No durable example store. Not a live-model score. Not PASS.

## 2026-10-18 - SQL-VOTE: merge main after #421

- **Base.** #421 is on main (`89aea317`). This branch merges main's tip `d1f8eeb` (that commit plus #452). `serve_gap` grant checks stay. Equal rows, one call cap, and `build_abstain` stay. Not PASS.

## 2026-10-18 - SQL-VOTE: equal rows, one call cap, abstain through the builder

- **Agreement.** Equal rows from two different instructions agree. The SQL does not have to match. Both statements must pass `validate_compiled_sql`, and each must read at least one granted table. `SELECT 3` does not agree.
- **Cap.** The first reading, the second reading, and every retry share one `insights_call_cap`. A later call is not sent once the cap is spent.
- **Abstain.** Comparison rows that do not run go through `build_abstain`. Not a raw abstain dict.
- **Base.** DMS #421 is still open. This branch stays on `cursor/grant-struct-01`, not main. Not PASS.

## 2026-10-18 - SQL-VOTE: plan-then-solve, not a reading=2 suffix

- **Framing.** Reading 1 asks for one SELECT. Reading 2 asks for a JSON plan of tables, joins, measure, and filters from the ontology, then for SQL that follows that plan. A short suffix is not a second instruction. The insights body still sends `model_preference=free+normal` and has no temperature or seed, so no second model is set.
- **Retry.** The second reading feeds back a pre-run refusal, an EXPLAIN failure, and an empty result. The next SQL still goes through `validate_compiled_sql`. Hostile SQL is not fed back.
- **Stub.** `scripts/score_sql_vote.py --self-check` covers 10 pre-run refusals, 7 EXPLAIN failures, and 4 empty results, all marked recovered. That is not the held-out split.
- **Harness.** `scripts/verify/sql_vote_heldout.py --live` compares n=348 against main when the Mini-Dev DBs and the route env vars are set. They are not set here. Not PASS.

## 2026-10-18 - SQL-VOTE: second reading retries, equivalent SQL can agree

- **Base.** DMS #421 is open. This change sits on `cursor/grant-struct-01`, not on main.
- **Second reading.** A served model SQL is not the answer until a second reading, with a different prompt hash, returns the same rows. That reading uses the extract loop's retry budget (`MAX_SQL_RETRIES`, `insights_call_cap`) and `validate_compiled_sql`. A retry does not skip the checker.
- **Agreement.** Normalized identical SQL plus equal rows counts, when the prompts differ. The same prompt does not count.
- **Split.** Disagreement is a reconfirm: why, closest question, and Yes. It does not serve the number and it does not ledger it.
- **Measure.** Held-out n=348 was not run here. No BIRD databases and no model route. `scripts/score_sql_vote.py --self-check` is a four-row stub. Not PASS.

## 2026-10-18 - PAYLOAD-MASK-FLAG-01: AskPayloadColumn.masked (Refs dms#456)

- **Flag.** `stamp_ask_payload` sets `masked` on every column of a `dms_payload`. The value is a bool. Masked, PII, unread, and unknown columns are true. False only for a column DMS has positively cleared (boolean name that is not PII; numeric or date name the mask treats as non-personal, with values read and not PII; text only with an ontology `non_personal` tag and values that are not PII).
- **Wire.** `CortexClient.ask` keeps a bool and turns a missing flag, a string, or a number into true. Sample keys are dropped. An ask with no payload is the same body as before.
- **Older Cortex.** Contract 1.7 `AskPayloadColumn` has no `masked` field and ignores unknown keys, so the bool does not 422. `/health` does not advertise the contract version, so the field is sent. It pairs with Cortex#386. Not PASS.

## 2026-10-05 - DEMO-HOST-01: Studio origin is studio.netie.ai (Refs dms#163)

- **Cause.** Section 2.1 still sent the 2-min walk to the 2026-09-13 trycloudflare host. Epic #8 records the durable origin as `https://studio.netie.ai`. That temp host is rotate-risk, not the walk.
- **Docs.** `docs/DEMO_RUNBOOK.md` prove URL is `https://studio.netie.ai/studio`. API on prove stays `127.0.0.1:8090`. No `0.0.0.0/0`. DR-0004 Option A unchanged. SQL panel name matches `SqlSourcePanel` (SQL Server / MySQL / PostgreSQL).
- **Probe.** GET-only 2026-10-05: `/`, `/studio`, `/api/health` all 200. Health: postgres, persistent, `ask_mode=live`, `demo_fallback=false`. No upload, no ask. Not DEMO-HOST-02 PASS. Not EPIC-008 COMPLETE. #163 stays OPEN.
- **UI.** Re-checked `StudioPage`, `SqlSourcePanel`, `apps/ui/src/lib/api.ts`. Browser calls same-origin `/api`. No string claims the product is laptop-only. Studio lede now names PostgreSQL so it matches the SQL panel the walk points at. No bind change.
- **Not this ticket:** public `:8090`, standing the tunnel, lake / `LIVE_KEY_ID` / OV e2-micro, `scripts/score_curated.py`, `generative_ask.py`, `/ask`, `packages/cortex_client/**`, `contract/openapi*`. Merge only after #337.

## 2026-10-05 - PROVE-SUBMIT-01: Formal owner is vault / OV mint 401 (Refs dms#359 #360)

- **Live.** Finance `cq_sku_count` on prove returns DMS HTTP 200 with assumptions `exact match ok`, `Cortex SQL fail`, `no generative fallback`. That `Cortex SQL fail` string is the observed label. It is misleading: `POST /v1/contract/submit` was never called. `audit_id` is `ans_curated_step`. `sql_used` is null. Same observed label for stock-value and capacity utilisation. Ledger not reached. Nothing PASS. Live still BLOCKED. #359 stays OPEN.
- **Prior claim.** Merged #360 named the owner as Cortex pin `279cbd85` submit/bind. That claim is incorrect. The mapper dropped a non-submit path. Do not paper over with DMS SQL.
- **Owner.** Lead Formal: vault / OpenVault mint. Live prove (Cortex Build): OV mint `POST :18080/keys/services` returned HTTP 401 `openvault_unauthenticated`. Owner stamp = vault (Cortex #301 HttpGuard admin clash / OV #126). After OV auth lands, re-capture on Cortex #301. Keep abstain honesty. No DMS patch. No lake reseed. No tip deploy.

## 2026-10-05 - CURATED-NO-SILENT-FALLBACK-01: name the failed curated step (Refs dms#356)

- **Step 1.** A curated l0 ask that is still absent from the exact pack (base metrics plus the #355 score-pack allowlist) abstains with `exact-match miss: pack-metric miss`, not a generic GEN-01 sentence. `cq_sku_count` stays on that allowlist. A confident generative answer is left as-is. `None` from generative still reaches the contract ask.
- **Later steps.** Phrase match plus grants / Cortex SQL / ledger failure is a named ABSTAIN (`grants fail`, `Cortex SQL fail`, `ledger fail`) and does not continue.
- **Scorer.** Offline `score_curated` reads `Executor.grantable_tables` on the A/B warehouse. It does not read the `DEMO_SPACE_GRANTS` dict.
- **Gate.** Does not close #356 or #257. Not COMPLETE. No live scored round.

## 2026-10-05 - PROVE-CURATED-DIAG-01: score-pack exact allowlist (Refs dms#355)

- **Ticket.** [PROVE-CURATED-DIAG-01 #355](https://github.com/Netie-AI/dms/issues/355) under [EPIC-A1 #257](https://github.com/Netie-AI/dms/issues/257). Does not close either. Does not stamp COMPLETE. Does not close #337.
- **Cause.** Prove: `cq_sku_count` misses at exact match. Cortex certified SQL is in the score fixture. `PACK_METRICS` on `4525b4c` is the original ten and does not include that id. `lookup_pack_metric` returns None. `_verified_queries` is not seeded. Finance grants for `inventory` are not the miss.
- **Change.** `SCORE_PACK_EXACT_IDS` is the only extra registry: `cq_sku_count`, `cq_sales_top3_volume`, `cq_sku_count_by_category`, `cq_supplier_ranking`, `trap_categoty`. `lookup_pack_metric` searches the ten base metrics plus that allowlist. `PACK_METRICS` stays the ten. Climb rise and synonym rows are not metrics. `cq_sales_top5_value` and `cq_chemicals_list` stay on the contract-ask path. Not a verified-query seed. Not a grant write.
- **Gate.** `tests/test_curated_pack_01.py` is red without the allowlist (`cq_sku_count` lookup is None on the ten) and green with it. Offline `--ab` on this head: exact 0/23/29/0/0, generative 0/26/11/15/0 (ok/layer/abstain/wrong/oracle_error), INVALID 0, n 52. Exact wrong is 0. That is a fixture run, not a prove PASS. Generative WRONG stays the existing pin.

## 2026-10-05 - PIN-NOMODEL-01: L2 input is the Platform scan, not the score report (Refs dms#317)

- **Input.** `recorded_cortex_l2` reads `$DMS_SCORE_DIR/cortex_l2_scan.json` only. Platform's redeploy wrapper is the writer. The scorer does not read `cortex_l2` from `score_curated.json`, which `live()` overwrites. The scan names `cortex_l2`, `cortex_sha`, `scanned_at`, `service_started_at`, `service_started_now`, `cortex_unit`, and `cortex_unit_now`. `cortex_sha` must be `279cbd85`. A missing scan is `missing`. A bad sha, a missing timestamp, or any other value is `unknown`.
- **Service start.** Choice A. The wrapper writes the scan and then runs `live()` in one step. `service_started_now` is the start time it wrote for this run. `live()` compares that to `service_started_at`, and `cortex_unit_now` must equal `cortex_unit`. DMS does not call a service manager. Not choice B: Cortex `279cbd85` `GET /health` (`CortexOS/api/app.py:143-145`) returns only `status` and `pack`. `resolve_live_engine_clock` uses that call for the engine date. An unreadable start time, a start time that differs, or a unit that does not match is `unknown`, and unstamped `rules`/`curated` stay INVALID.
- **Report.** The score report records the `cortex_l2` used, `cortex_l2_scan_sha256` of the scan bytes, and `cortex_service_start_source` (`cortex_l2_scan.json:service_started_now`). The scorer does not write the scan file.
- **Gate.** No live scored round. 52-pack counts unchanged.

## 2026-10-05 - PIN-NOMODEL-01: score unstamped rules only when the record says L2 off (Refs dms#317)

- **Rule.** A recorded zero on `rules` or `curated` with `served_attribution` `none` and no `served_provider` or `served_model` is scored on its rows only when the round record's `cortex_l2` is `off`. `on`, `missing`, and `unknown` are INVALID `pin_mismatch`. The pin does not read `DMS_L2_*`. Platform's redeploy scan writes the field. Cortex `279cbd85` stamps Insights at `CortexOS/insights/routes.py:90-120`. CERTIFIED "no model called" is `:29` and `:117-118`. Contract `/ask` hands off at `CortexOS/api/contract_routes.py:238`. `attempt_l2` is `answer_engine.py:1832-1835`, and `dms/l2_generation.py:181-184` is gated by `DMS_L2_*` at `l2_generation.py:103`.
- **Lane.** `live_ask` sets `lane` from the executor route (`packages/executor/dms_executor/__init__.py:516-520`). A payload `lane` or `plan_source` is not the pin lane. `NO_MODEL_LANES` stays empty. `sheet_lane` raises only for a model lane.
- **Gate.** No live scored round. The 52-pack counts are unchanged.

## 2026-10-05 - PIN-NOMODEL-01: Cortex lanes use the stamp check (Refs dms#317)

- **Correction.** Epic comments 5940019953, 5940040724, 5947946216. Head `a2c23853` is not the rule. A recorded zero on `rules` or `curated` only means the answer is not no-model. The pin then checks `served_provider` and `served_model`. A match is scored on the rows. Missing or unmatched stamps are INVALID `pin_mismatch`. `NO_MODEL_LANES` stays empty: both handlers submit through Cortex.
- **Gate.** The matching-stamps case passes on `7a8d6c11`. No live scored round. `score_curated.py` is untouched.

## 2026-10-01 - PIN-NOMODEL-01: a Cortex lane is not no-model (Refs dms#317)

- **Amendment.** Epic comment 5939668193. `model_calls` counts only model posts from DMS's own client. `rules` and `curated` come off `NO_MODEL_LANES`: `maybe_verified_ask` and `maybe_pack_ask` submit and append through Cortex. The shared list is empty. A zero on `CORTEX_LANES` is INVALID `pin_mismatch:<lane>`, kept in n.
- **Gate.** `tests/test_pin_nomodel_01.py` covers that case through `live()` and fails on `7a8d6c11` on its own assert. A structural test fails if a listed lane's handler imports or calls `cortex_client`. No live scored round. `score_curated.py` is untouched. 52-pack counts stay.

## 2026-10-01 - PIN-NOMODEL-01: pin only when the answer called a model (Refs dms#317)

- **Ticket.** Follow-up under [dms#317](https://github.com/Netie-AI/dms/issues/317). Does not close the issue. Does not stamp COMPLETE.
- **Rule.** The strict pin applies only when the answer's `model_calls` counter is missing or not zero. A recorded zero on lane `rules` or `curated` (one list, `dms_core.ask.NO_MODEL_LANES`, imported by `bronze_sheet_ask` and `strict_pin`) is scored on its rows and is not attributed to the pin. Zero calls with any `served_*` field, or lane `generative`, is INVALID `pin_mismatch`. No lane is INVALID `lane_unknown`. Both stay in n.
- **Counter.** The client increments at the generate POST (`note_model_call` in `packages/cortex_client/cortex_client/compute.py`). `Executor.live_ask` writes that int onto the answer. Not usage and not a clock.
- **Gate.** `tests/test_pin_nomodel_01.py` fails on `7a8d6c11` on its own assert. No live scored round. `score_curated.py` is untouched.

## 2026-10-01 - PIN-STRIP-01: preflight matches served ids exactly (Refs dms#317)

- **Ticket.** Follow-up under [dms#317](https://github.com/Netie-AI/dms/issues/317). Does not close the issue. Does not stamp COMPLETE.
- **Record.** (1) The body-only gate with the bare id `gemma-4-31b-it:free` recorded at the old line 43 is superseded. (2) On c1461134 the scored envelope check (`envelope_mismatch`) reads only the envelope's served_provider and served_model, not the headers, and matches when they are exactly the pin, including the full id `google/gemma-4-31b-it:free`. (3) Preflight requires the body and the headers both present and equal. (4) Preflight matches exactly only from PR #334 onward.
- **Gate.** A padded body `served_model` next to exact headers fails on `f0e6c61f` on its own assert (`tests/test_pin_strip_01.py`). No live scored round.

## 2026-10-01 - BRONZE-WAREHOUSE-01: executor file is the bronze grant

- **Test only.** No product code. `tests/test_bronze_warehouse_01.py` asks from Finance through `live_ask` on one split layout. The bronze table is registered in the ingest file. The serving file is separate. A matched table that is not in that executor's `grantable_tables` abstains `ungranted_table:<table>`.
- **Refs.** Follow-up to merged PR #333 under [dms#303](https://github.com/Netie-AI/dms/issues/303). Does not close the issue.

## 2026-10-01 - BRONZE-GRANT-01: cross-space bronze ask abstains

- **Gate.** A bronze table registered to one Space is `ungranted_table:<table>` when asked from another. `live()` records that ABSTAIN. The case stays in n.
- **Pack.** The 52-case offline pack does not take the matched-but-ungranted abstain path (0 of 52).

## 2026-10-01 - BRONZE-GRANT-01: bronze-sheet lane uses the grounded grant check

- **Gap.** `maybe_bronze_sheet_ask` read `bronze.*` with no Space or grant. A column-shape match was not a grant.
- **Gate.** `_live_ask` reuses `table_is_granted` on `ingested_bronze_tables` intersected with `grantable_tables` (dms#284). No Space is ABSTAIN `no_space`. A table outside that set is ABSTAIN `ungranted_table:<table>`. No second grant function. `score_curated.py` and `strict_pin.py` untouched.

## 2026-10-01 - MASK-VALUES-01: empty log keeps a /health clock (#303)

- **Ticket.** Same follow-up under [dms#303](https://github.com/Netie-AI/dms/issues/303). Does not close the issue. Does not stamp COMPLETE.
- **Change.** When the scorer's connection log is empty, a case clock stays literal only if both dates and both zones equal that round's /health start or end. `round_spans_midnight` is the other keep. Anything else is masked and INVALID, kept in n. A recorded `_publish_engine_clock` read still keeps only an equal clock. Carrying the read over the wire is a later ticket.
- **Gate.** `tests/test_mask_clock_04.py` fails on `c0ca540a` on its own assert, n=52.

## 2026-10-01 - MASK-VALUES-01: no connection read is a missing read (#303)

- **Ticket.** Same follow-up under [dms#303](https://github.com/Netie-AI/dms/issues/303). Does not close the issue. Does not stamp COMPLETE.
- **Change.** A case clock with no connection read is masked. Shape is not a keep by itself. An existing `engine_timezone_*` or `round_spans_midnight` reason stays, and the round still records `engine_clock_masked`. A missing end `/health` records both `round_end_unread` and `engine_clock_masked`.
- **Gate.** `tests/test_mask_clock_03.py` fails on `86b7771a` on its own assert. The two ENGINE-DATE-02 `round_end_unread` lists are the only existing assertion edit, approved in ruling 4.

## 2026-10-01 - MASK-VALUES-01: case clock must equal its connection read (#303)

- **Ticket.** Same follow-up under [dms#303](https://github.com/Netie-AI/dms/issues/303). Does not close the issue. Does not stamp COMPLETE.
- **Change.** A case clock stays literal only when its date and zone equal that case's own connection read (`_read_con_clock` in `packages/executor/dms_executor/demo_warehouse.py`). The other keep is the existing next-day end, `round_spans_midnight`. A planted date, any other mismatch, or a missing read is masked. That case is INVALID `engine_clock_masked` and stays in n. A case that never connected still uses the four-field shape keep, so ENGINE-DATE-02 clocks that equal their own read stay, including `test_live_sql_nosql_sql_records_keep_own_clocks`.
- **Gate.** `tests/test_mask_clock_02.py` fails on the ruling-2 shape keep (effabd24) on its own assert, n=52. No live scored round.

## 2026-10-01 - MASK-VALUES-01: clock keep is the round /health read (#303)

- **Ticket.** Same follow-up under [dms#303](https://github.com/Netie-AI/dms/issues/303). Does not close the issue. Does not stamp COMPLETE.
- **Change.** Top-level `engine_as_of`, `engine_as_of_after`, `engine_timezone`, and `engine_timezone_after` stay literal only when they equal that round's /health reads. A missing end read masks any clock that is not an ENGINE-DATE-02 case clock and records both `engine_clock_masked` and `round_end_unread`. A matched next-day end uses the existing `round_spans_midnight` reason (`scripts/score_curated.py` `_mark_round_health_midnight`). A mask token is not a date match. The same key nested in `values` stays on the values scan.
- **Gate.** `tests/test_mask_clock_01.py` (a) (b) (c) fail on `87a94978` on their own assert, n=52. No live scored round.

## 2026-10-01 - MASK-VALUES-01: mask values and unknown envelope keys (#303)

- **Ticket.** Follow-up under [dms#303](https://github.com/Netie-AI/dms/issues/303). Does not close the issue. Does not stamp COMPLETE.
- **Change.** `mask_payload` masks a whole-value date in `values`. Any envelope key not on `SAFE_ENVELOPE_KEYS` is scanned like answer text, including nested dicts and lists, and a whole-value date there is masked. A scanner error blanks that key. The served constructor and the case-record copy both use it. Rows keep the lineage rule. Engine clocks stay literal.
- **Gate.** `tests/test_mask_values_01.py` fails on `87a94978` on its own assert. 52-pack unchanged. No live scored round.

## 2026-10-01 - dms#317 Part A: nvidia pin is refused at setup

- **Contract.** Allowed models stay the catalog strings. OpenRouter `google/gemma-4-31b-it:free` (providers.py 150 and 156). Google `gemini-3.5-flash` (205, 212, 220). Groq `openai/gpt-oss-120b` (176 and 182).
- **Gate.** `DMS_STRICT_PROVIDER=nvidia` is `pin_caller_error:nvidia` before any vault call. n=0. Zero case calls.

## 2026-10-01 - dms#317 Part A: allowed pins drop nvidia

- **Contract.** Allowed pins are `groq`, `google`, and `openrouter`. `nvidia` stays a mismatch under the groq pin. It returns only in the NIM lane's own ticket.
- **Gate.** `test_live_fa01_pin_match_is_correct` is headers plus body for both. Google model is `providers.py` line 205 `gemini-3.5-flash`. OpenRouter model is line 150 `google/gemma-4-31b-it:free`. CORRECT, no `pin_*` reason, `baseline_eligible`.

## 2026-10-01 - dms#317 Part A: a pin match needs headers and body

- **Contract.** The live vault sends served ids in both places. A 200 is the pin only when both are present and they agree with the pin. Header names still match in any case. Values stay exact.
- **Gate.** Body without headers, headers without body, and header `groq` with body `together` are INVALID `pin_mismatch`, kept in n. ABSTAIN `pin_unavailable` is only a refusal with neither. A preflight with a partial served set stops at n=0 before any case call.

## 2026-10-01 - dms#317 Part A: header names fold, served values do not

- **Contract.** A live hop on `0d0ef3f0` sent lowercase `x-openvault-served-provider=groq`, `x-openvault-served-model=openai/gpt-oss-120b`, `x-openvault-served-local=false`, and the same ids in the body. Header names match in any case. Values stay exact.
- **Gate.** Canonical and lowercase header names with the body present are CORRECT, no `pin_*` reason, `baseline_eligible`. Served `Groq` under the `groq` pin is INVALID `pin_mismatch:Groq/openai/gpt-oss-120b`, kept in n. A 503 `no_hop` with no served headers and no served body fields is ABSTAIN `pin_unavailable`, never `pin_mismatch`.

## 2026-10-01 - dms#317 Part A: served headers are on the 0d0ef3f0 response

- **Contract.** OpenVault #81 `0d0ef3f0` `local_hop.py` lines 48-50 name `X-OpenVault-Served-Provider`, `X-OpenVault-Served-Model`, and `X-OpenVault-Served-Local`. `served_response_headers` fills them. `app.py` `_chat_result_headers` attaches that dict.
- **Gate.** A matched pin is CORRECT for the body alone and for the body plus those headers. No `pin_*` reason. `baseline_eligible` is true. `together` and `nvidia` mismatches cover both shapes. Body-versus-header disagreement is that vault pair.

## 2026-10-01 - dms#317 Part A: together is a pin mismatch, not an allowed pin

- **Contract.** OpenVault #81 `0d0ef3f0` `providers.py` line 287 is `id="together",`. It is not in the allowed pin list.
- **Gate.** A body of `together` / `openai/gpt-oss-120b` under the groq pin, with no headers, is INVALID `pin_mismatch:together/openai/gpt-oss-120b`, kept in n. Both body values are on the case record. On parent `87a94978` that case is WRONG.

## 2026-10-01 - dms#317 Part A: rebase onto ENGINE-DATE-02

- **Base.** Rebased onto main `87a94978` (#325). `baseline_eligibility` keeps `round_end_unread` and `pin_preflight_unavailable`. Neither test was removed. Per-answer clock records and the `tests/test_score_mask_01.py` health stub stay as merged.
- **Gate.** Pin-rule tests fail on `87a94978` on their own asserts (`assert (None == 52)` for `n_planned`). Positive checks pass on this head.

## 2026-10-01 - dms#317 Part A: provider ids add google and openrouter

- **Contract.** OpenVault #81 `0d0ef3f0` `providers.py` line 131 is `id="openrouter",` and line 188 is `id="google",`. Same fixed list as groq and nvidia. Compared with `==`. No case fold.
- **Gate.** A body pin of `google` / `gemini-3.5-flash`, and of `openrouter` / `gemma-4-31b-it:free`, with no headers, scores CORRECT with no `pin_*` reason. No other provider id was added.

## 2026-10-01 - dms#317 Part A: provider ids are groq and nvidia

- **Contract.** OpenVault #81 `0d0ef3f0` `providers.py` line 160 is `id="groq",` and line 247 is `id="nvidia",`. Compared with `==` against that fixed list. No case fold. A 200 from that commit puts `served_provider` and `served_model` in the JSON body. It does not send `X-OpenVault-Served-*` headers. A missing header is not `pin_mismatch`.
- **Forward-compatible.** Body-versus-header disagreement tests stay. Those headers are not from #81.
- **Gate.** The positive check is body `groq` / `openai/gpt-oss-120b` with no headers, CORRECT, `baseline_eligible`. NIM provider `nvidia` with that model is INVALID.

## 2026-10-01 - dms#317 Part A: pin match requires provider and model

- **Gate.** A vault 200 is the pin only when `served_provider` and `served_model` both match. A different or missing provider, from the body or `X-OpenVault-Served-*`, is INVALID `pin_mismatch:<provider>/<model>`, kept in n. Both sides are stored on the case record. Preflight uses the same check. OpenVault #81 `0d0ef3f0`.
- **Tests.** `nvidia_nim` serving `openai/gpt-oss-120b` under the groq pin is INVALID. A missing provider is INVALID. On `4d61a83c` the nvidia case is WRONG, so the INVALID assertion fails there.

## 2026-10-01 - dms#317 Part A: a matched pin can score CORRECT

- **Gate.** A `live()` case whose body and `X-OpenVault-Served-*` both name `openai/gpt-oss-120b`, and whose row matches the oracle, is CORRECT (verdict `OK`) with no `pin_*` reason. `baseline_eligible` is true when `DMS_CASE_RECORD_DIR` is an absolute path outside the repo. A whole round with that pin on every case keeps the parent CORRECT count, with no extra ABSTAIN or INVALID. These two checks pass on the head. They do not have to fail on `22deaa35`.
- **Contract.** OpenVault #81 `0d0ef3f0`. Fixture and mocks only. Case-record files from the tests are deleted.

## 2026-10-01 - dms#317 Part A: round summary carries n_planned

- **Summary.** Every live round (`live`, `climb`, `climb_ab_live`, `prove_path_live`, `grid_score_hook`) writes `n_planned` next to `n`. It is the pack size (52), including a preflight round whose `n` is 0 and a round that scores.
- **Gate.** `test_live_preflight_pin_unavailable_is_invalid_n0` asserts `n_planned == 52` and `n == 0`. On main `22deaa3` that assert is the failure.

## 2026-10-01 - dms#317 Part A: pin preflight is one baseline reason

- **Gate.** `baseline_eligibility` takes `pin_preflight_unavailable`. A blocked preflight whose reason starts with `pin_unavailable:` appends that reason and `baseline_eligible` is false. An in-round 503 `quota_exhausted` stays ABSTAIN `pin_unavailable:<provider>/<model>` with `pin_reason=quota_exhausted` and `rate_limit` 0. It does not append the preflight reason. HTTP 429 remains the only `RATE_LIMIT`.
- **Record.** When body and header served ids disagree, the per-case JSONL keeps both pairs (`served_*_body`, `served_*_header`). The record's `served_model` stays `unknown`.
- **Contract.** OpenVault #81 `0d0ef3f0`.

## 2026-10-01 - dms#317 Part A: pin fixture scores, neither served side wins

- **Why the old fixture abstained.** The ask mock used `badge: ABSTAIN` and `abstained: true`. `is_confident` is false, so `judge_detailed` returns ABSTAIN after the oracle runs and never compares rows. A parent result of ABSTAIN==INVALID does not prove the pin. The mock is now `L0_CERTIFIED` with one row against empty gold, so the parent judge returns WRONG (`rows_mismatch`). Refuse and abstain expects with that badge are WRONG via `_judge_badge`.
- **Served ids.** When body `served_model` / `served_provider` and `X-OpenVault-Served-*` are both present and they differ, the case is INVALID `pin_mismatch` with both pairs, kept in n. Neither side is chosen. One side present uses that side. OpenVault #81 `0d0ef3f0`.
- **Gate.** `tests/test_strict_pin_01.py`. The body-wins test was this PR's own test; it is now the disagree test. A second test has the body on the pin and the header on another model.

## 2026-10-01 - dms#317 Part A: parent failures are the pin rule

- **Ticket.** Same draft as the section below. OpenVault #81 `0d0ef3f0` is the field contract (`strict` boolean, `X-OpenVault-Strict`, 503 `pin_unavailable`, `served_provider` / `served_model`).
- **Gate.** `tests/test_strict_pin_01.py` reads engine date `2024-06-15` and scores the pack (judge returns ABSTAIN, not ORACLE_ERROR). On `a63988b2` each test fails on that pin assertion. 27 failed, 0 passed.

## 2026-10-01 - dms#317 Part A: strict model pin on the generate path

- **Ticket.** [dms#317](https://github.com/Netie-AI/dms/issues/317) Part A. Draft. Does not stamp COMPLETE. Does not close the issue. OpenVault #81 `0d0ef3f0` is the field contract. No live Groq call.
- **Change.** Generate posts send JSON `strict: true` and `X-OpenVault-Strict: true` with `model` from `DMS_STRICT_MODEL` (default `openai/gpt-oss-120b`) and provider from `DMS_STRICT_PROVIDER` (default `groq`). Empty, `auto`, `default`, and bare `gpt-oss-120b` are not sent. A 503 `pin_unavailable` is ABSTAIN `pin_unavailable:<provider>/<model>` with the vault `reason` on `pin_reason`. It stays in n. No retry and no model switch. `quota_exhausted` is not RATE_LIMIT. A missing or different `served_model` (body or `X-OpenVault-Served-Model`) is INVALID `pin_mismatch:<served_provider>/<served_model>` and stays in n. One pinned call before the round: if it is not the pin, n=0 and the round is INVALID.
- **Gate.** `tests/test_strict_pin_01.py` through `live()`. Fails on `a63988b2`. No existing test edited.
- **Counts.** Offline 52-pack unchanged: exact 0/16/36/0/0, generative 0/26/11/15/0, INVALID 0.
- **Not this ticket:** timeout (Part B), `submit_failed` (Part C), `pii.py`, judge, oracle SQL, the label set, protected paths.

## 2026-10-01 - ENGINE-DATE-02: clock clear without the score-mask reset (#308)

- **Ticket.** Same follow-up under [dms#308](https://github.com/Netie-AI/dms/issues/308). Does not close the issue. PR #325 stays a draft.
- **Change.** A case record's `engine_date` is that answer's clock, or none when the answer ran no SQL. `execute_sql` publishes the process clock only for an answer (`product` or `answer_clock`). The #323 `clear_engine_clock()` setup in `tests/test_score_mask_01.py` is removed. `test_live_sql_nosql_sql_records_keep_own_clocks` is one `live()` round with no reset between SQL, no-SQL, and a second SQL.
- **Gate.** That test failed on `22deaa35` on its own assert. `n` was 52. The first record's `engine_date` was the round date `2024-01-01`, not the SQL clock `2024-05-01`. The no-SQL record carried `2024-01-01`, not none.

## 2026-10-01 - ENGINE-DATE-02: clock source, second health read, any-case $AS_OF (#308)

- **Ticket.** Follow-up under [dms#308](https://github.com/Netie-AI/dms/issues/308). Does not close the issue. Does not stamp COMPLETE. No Cortex change. Engine date stays on DMS `/health` reads.
- **Change.** Each case record line has `clock_source` `case` or `round_health`. The dms#299 grid column is `round_health`. The pending engine clock is cleared after every answer, including no-SQL, and stays on that answer. `$AS_OF` in any letter case is ABSTAIN `reserved_param:as_of`. A missing timezone reading is INVALID `engine_timezone_unread` and stays in n. After the last case, a second GET `/health`: a different date makes every `round_health` case INVALID `round_spans_midnight` (stays in n); a failed or empty end read is INVALID `round_end_unread` and `baseline_eligibility` lists it. UNCONFIRMED is not a live outcome.
- **Gate.** `tests/test_engine_date_02.py` goes through `live()`. On `22deaa35` each new test failed on its own assert. 52-pack unchanged.

## 2026-10-01 - SCORE-MASK-01: one baseline eligibility function (#299)

- **Ticket.** Same follow-up under [dms#299](https://github.com/Netie-AI/dms/issues/299). Does not close the issue. Does not stamp COMPLETE. `.gitignore` unchanged.
- **Gate.** `baseline_eligibility` is the only place that sets `baseline_eligible`. The summary list is `baseline_ineligible_reasons`. Empty list means true. Reasons in this function: `record_path_scratch`, `record_path_in_repo`, `record_write_failed`, `record_unidentified`, and the round's INVALID reason. `pin_unavailable` and `round_end_unread` are not in it yet. The no-date live test clears a leaked engine clock before it asserts no ask.

## 2026-10-01 - SCORE-MASK-01: record dir baseline gate (#299)

- **Ticket.** Same follow-up under [dms#299](https://github.com/Netie-AI/dms/issues/299). Does not close the issue. Does not stamp COMPLETE. No existing test edited. `.gitignore` unchanged.
- **Gate.** `live()` reads `DMS_CASE_RECORD_DIR` and prints the absolute path of the file it wrote. Unset stays `.tmp/score_cases/` and the summary has `record_path_scratch` with `baseline_eligible: false`. A relative dir, or an absolute dir inside the work tree, has `record_path_in_repo` and is not eligible. An absolute dir outside the work tree is eligible. Counts stay. Unread engine date stays n=0.

## 2026-10-01 - SCORE-MASK-01: record gate items 6 and 7 (#299)

- **Ticket.** Same follow-up under [dms#299](https://github.com/Netie-AI/dms/issues/299). Does not close the issue. Does not stamp COMPLETE. No existing test edited.
- **Gate.** A `live()` round that serves a known date of birth and email writes no raw copy of either value. The test reads every file the round added or changed (the case record, the score file, logs, temp). Default records go in `.tmp/score_cases/`. Gitignore names that directory only. 52-pack unchanged. Unread engine date stays n=0.

## 2026-10-01 - SCORE-MASK-01: record gate items 2 to 5 (#299)

- **Ticket.** Same follow-up under [dms#299](https://github.com/Netie-AI/dms/issues/299). Does not close the issue. Does not stamp COMPLETE. No existing test edited.
- **Gate.** `mask_payload` again leaves each record line unchanged and the line holds no clear value. Line count is n and file outcome counts match the round, with at least one INVALID, one ABSTAIN, and one WRONG. An unreadable commit is `record_unidentified`. A failed write or flush is `record_write_failed`. Each new test goes through `live()` and fails on `a63988b2` on that assert. 52-pack unchanged. Unread engine date stays n=0.

## 2026-10-01 - SCORE-MASK-01: parent failures are the rule, not n=0 (#299)

- **Ticket.** Same follow-up under [dms#299](https://github.com/Netie-AI/dms/issues/299). Does not close the issue. Does not stamp COMPLETE.
- **Fixture.** `live()` tests that judge publish `_ENGINE_CLOCK` (same before and after). On `a63988b2` the round is readable and the cases score. Assertions are unchanged. The no-date test does not publish a clock.
- **Gate.** On `a63988b2` each rule test fails on its own assert: masked compare is WRONG not `masked_compare:<col>`; ask failure is WRONG not RATE_LIMIT or `ask_error:<type>`; the case record path is missing. 52-pack unchanged. Unread engine date stays round INVALID n=0.

## 2026-10-01 - SCORE-MASK-01: per-case JSONL on every live round (#299)

- **Ticket.** Same follow-up under [dms#299](https://github.com/Netie-AI/dms/issues/299). Does not close the issue. Does not stamp COMPLETE. Rebased onto ENGINE-DATE-01 `a63988b2`.
- **Record.** `live()` writes `score_cases_<run_id>_<commit_sha>.jsonl`. Directory is `DMS_SCORE_CASE_DIR`, else `DMS_SCORE_DIR`, else `.tmp/`. One line per case in n, including INVALID and ABSTAIN: id, outcome, reason, served_provider, served_model, served envelope, served rows, oracle verdict, engine date. The copy goes through the existing masker. The live report field `case_record` is that path (the dms#299 grid row). A round with no file is INVALID and the counts stay. A missing engine date is still round INVALID n=0.
- **Gate.** `test_live_case_record_lines_match_n_and_stay_masked` and `test_live_round_without_case_record_is_invalid` go through `live()` and fail on `a63988b2`.

## 2026-10-01 - SCORE-MASK-01: masked compare is INVALID, ask failure is not WRONG (#299)

- **Ticket.** Follow-up under [dms#299](https://github.com/Netie-AI/dms/issues/299). Epic ruling `issuecomment-5930136078`. Does not close the issue. Does not stamp COMPLETE.
- **Change.** `score_pack_live` judges served rows. A `DMSMASK_` token in a column the oracle compares is `INVALID` `masked_compare:<col>`, kept in n, never CORRECT or WRONG. `overmask_star:dms#284` counts those INVALID answers whose SQL uses `*` or `UNION` and a masked typed date. It is a count, not an outcome. No envelope: HTTP 429 is `RATE_LIMIT`; any other ask failure is `ABSTAIN(ask_error:<type>)`. The scorer does not ask for unmasked rows. Rebased onto ENGINE-DATE-01 `a63988b2`: a missing engine date is still round INVALID n=0; a case date or timezone mismatch stays INVALID in n.
- **Gate.** `tests/test_score_mask_01.py` calls `live()` with mocked HTTP. Those gate tests fail on `a63988b2`. `--ab` stays exact 0/16/36/0/0 and generative 0/26/11/15/0 (OK/LAYER/ABSTAIN/WRONG/ORACLE_ERROR), INVALID 0, n 52.
- **Not this ticket:** `pii.py`, envelope masking, oracles, gold labels, `tests/test_pii_*`, `tests/invariants/`, `.importlinter`.

## 2026-10-01 - ENGINE-DATE-01: one INVALID test per A/B lane (#308)

- **Ticket.** Same draft [PR #321](https://github.com/Netie-AI/dms/pull/321). Stays a draft. No 52-pack drift.
- **Lanes.** `climb_ab_live` and `prove_path_live` each call `score_live_entry` twice. New tests: generative lane of `climb_ab_live`, exact lane of `prove_path_live`. Both fail on `dd4162ec`. The exact prove lane is written to `score_gen_path_prove_exact_cases.json` and fails the round when `exact_invalid` is not 0.
- **Not a sixth.** The grid runner is `grid_score_hook` (`scripts/score_curated.py`). `scripts/score_grid.py` is not in git. Bare `--ab` is `ab_offline`, not a live caller. `--climb --ab` is `climb_ab_live`, already one of the five.
- **Timezone.** `_case_invalid_reason` is inside `score_pack_live`, which every live entry reaches through `score_live_entry`.

## 2026-10-01 - ENGINE-DATE-01: five live scorers, no sixth (#308)

- **Ticket.** Same draft [PR #321](https://github.com/Netie-AI/dms/pull/321) / [dms#308](https://github.com/Netie-AI/dms/issues/308). Stays a draft. No scorer change. Counts stay exact 0/16/36/0/0 and generative 0/26/11/15/0, INVALID 0, n 52.
- **Finding.** Live curated rounds are `live`, `climb`, `climb_ab_live`, `prove_path_live`, and `grid_score_hook`. `--prove-path --url` and `--prove-path --climb` both call `prove_path_live`. The dms#299 runner `scripts/score_grid.py` is not in git history. `score_bird.live` and `score_answers` score other packs and do not call `score_pack_live`.
- **Not this ticket:** building GRID-RUN-01; protected paths.

## 2026-10-01 - ENGINE-DATE-01: rebase onto OVERMASK-01 (#308)

- **Ticket.** Same draft [PR #321](https://github.com/Netie-AI/dms/pull/321) / [dms#308](https://github.com/Netie-AI/dms/issues/308). Stays a draft. Does not stamp COMPLETE. Does not close the issue.
- **Change.** Rebased onto main `dd4162ec` (OVERMASK-01 #322). Conflict was changelog and status only. No test was weakened. `pii.py` still untouched by this PR.
- **Counts.** `python scripts/score_curated.py --ab` on this head: exact 0/16/36/0/0, generative 0/26/11/15/0 (ok/layer/abstain/wrong/oracle_error), INVALID 0, n 52, n_without_invalid 52. Exit 1 is the existing generative WRONG pin.
- **Gate.** `tests/test_engine_date_01.py` on parent `dd4162ec`: 22 failed, 0 passed. On this head: 22 passed.
- **Not this ticket:** dms#284 live schema; the full dms#299 grid runner; protected paths.

## 2026-10-01 - ENGINE-DATE-01 gate: sqlglot placeholder, per-entry INVALID (#308)

- **Ticket.** Same draft PR as the section below ([#321](https://github.com/Netie-AI/dms/pull/321), [dms#308](https://github.com/Netie-AI/dms/issues/308)). Stays a draft. Does not rebase (OVERMASK-01 is not on main). Does not touch `pii.py`. Does not stamp COMPLETE. Does not close the issue. CI fixtures, not live.
- **Change.** Serving `execute_sql` auto-binds `$as_of` only when sqlglot's tokenizer sees a real placeholder (a `$` parameter token immediately followed by a var token `as_of`). A `$` inside a string, an identifier, or a comment is not a placeholder and is not bound. Product refusal uses the same detector. Oracle `bind_oracle_params` and the scorer bind the same way. The 52-pack table and the dms#299 grid hook already print `n`, `n_without_invalid`, and `invalid`.
- **Gate.** `tests/test_engine_date_01.py`. Literal and comment SQL through `Executor.answer_user_sql` and `session_followup.run_followup_sql`. A `$` string beside a real `$as_of`. One midnight INVALID test each for `live`, `climb`, `climb_ab_live`, `prove_path_live`, and `grid_score_hook`. Whole file on `6da6e44`: 22 failed, 0 passed. On this head: 22 passed. No existing test edited. No skip, xfail, or importorskip.
- **Counts.** Offline 52-pack unchanged: exact 0/16/36/0/0, generative 0/26/11/15/0, INVALID 0.
- **Not this ticket:** rebase onto OVERMASK-01; `pii.py`; protected paths; the full dms#299 grid runner.

## 2026-10-01 - ENGINE-DATE-01: live engine date, reserved $as_of (#308)

- **Ticket.** [ORACLE-FIX-02 #308](https://github.com/Netie-AI/dms/issues/308) follow-up. Does not stamp COMPLETE. Does not merge. Does not close the issue. CI fixtures, not live.
- **Change.** Every live entry point (`live`, `climb`, `climb_ab_live` exact and generative, `prove_path_live` generative and exact, `grid_score_hook`) opens the round from the answer-engine date. Missing date is `engine_date_unread`: n=0, no asks, `passed` false, `round_label` INVALID. A per-ask before/after mismatch is `engine_date_mismatch`. A timezone mismatch is `engine_timezone_mismatch`. Those cases stay in n, tally INVALID, and are never WRONG. INVALID>0 cannot PASS. Product SQL with a real `$as_of` placeholder abstains as `reserved_param:as_of` and does not run. `$as_of` inside a string or comment is not a placeholder. Oracle and scorer calls still bind `$as_of`.
- **Gate.** `tests/test_engine_date_01.py`. 16 failed, 0 passed on `6da6e44`. 16 passed on this head. No existing test edited. No skip, xfail, or importorskip.
- **Counts.** Offline 52-pack before and after, ok/layer/abstain/wrong/oracle_error: exact 0/16/36/0/0, generative 0/26/11/15/0, INVALID 0. Same on `6da6e44` and on `ca34419`.
- **Not this ticket:** `pii.py` (OVERMASK-01, rebase before merge and re-run the counts); judge comparison; oracle SQL; labels; pins; dms#317 timeout; dms#305 served_*; the full dms#299 grid runner; protected paths.

## 2026-10-01 - OVERMASK-01: served-path star test, live schema leftovers (#318)

- **Ticket.** [PII-MASK-02 #318](https://github.com/Netie-AI/dms/issues/318) Verify and Gating on PR #322. Does not stamp COMPLETE. Does not merge. Does not close the issue.
- **Change.** `test_select_star_transactions_through_envelope` calls `build_answer_envelope` with `column_schema`. `SELECT *` over transactions keeps `created_at` and `ts` visible. That test fails on `de4c6df`. No live entry point passes a connection schema. Typed dates behind a star on those paths stay masked. That is a dms#284 leftover, not a fix in this PR.
- **Not this ticket:** wiring a schema into live ask; `load_active` intersected with grants (dms#284); COMPLETE; merge.

## 2026-10-01 - OVERMASK-01: qualify stars before lineage (#318)

- **Ticket.** [PII-MASK-02 #318](https://github.com/Netie-AI/dms/issues/318) Gating and Epic ruling on PR #322, plus the PRD synthetic-schema case. Does not stamp COMPLETE. Does not merge. Does not close the issue.
- **Change.** `served_column_sources` runs sqlglot qualify before lineage when the caller passes the connection schema on `build_answer_envelope` (`column_schema`). `SELECT *`, `t.*`, a star CTE, and UNION branches then trace to real source columns. No schema, a schema qualify cannot use, or a column that is still untraced: that column stays masked. This does not load a schema and does not read `DEMO_TABLES`. No ask path supplies a schema today, so production stars stay masked. A clock time is not a DOB shape by itself; a birth cue still masks it.
- **Gate.** Checker re-run: 258 PASS / 27 FAIL / 285. Untraced-default: 0. Parent `cdd3ae2a` 169 PASS stay PASS. `tests/test_pii_mask_02.py` matches `ca34419d`.
- **Not this ticket:** a schema loader; `load_active` intersected with grants (dms#284); Presidio; dms#304 deny file; COMPLETE; merge.

## 2026-10-01 - OVERMASK-01: gating, free-text dates stay masked (#318)

- **Ticket.** [PII-MASK-02 #318](https://github.com/Netie-AI/dms/issues/318) Gating ruling on PR #322. Does not stamp COMPLETE. Does not merge. Does not close the issue.
- **Change.** A whole-value date in a free-text cell stays masked with no cue. A person or birth table does the same when the column is not a typed date (`enrolled` on `patient`). Typed date and timestamp columns, and answer prose, still need a birth cue. `sql_currency.py` keeps sqlglot: it is the only importer, the envelope loads `served_column_sources` lazily, and a parse failure, UNION, or `SELECT *` leaves the column untraced so it stays masked. `tests/test_pii_mask_02.py` matches `ca34419d`.
- **Gate.** Checker re-run: 258 PASS / 27 FAIL / 285. Untraced-default: 0. Parent `cdd3ae2a` 169 PASS stay PASS.
- **Not this ticket:** Presidio; dms#304 deny file; COMPLETE; merge.

## 2026-10-01 - OVERMASK-01: passport split by lineage source (#318)

- **Ticket.** [PII-MASK-02 #318](https://github.com/Netie-AI/dms/issues/318) correction on PR #322. Does not stamp COMPLETE. Does not merge. Does not close the issue.
- **Change.** A passport-shaped value in a data cell stays masked without a cue, unless sqlglot lineage proves every source column is a non-PII code (`sku`, `code`, `ref`, `order_id`). The served alias is not proof. Answer prose still needs a passport cue. An untraceable column gets no exemption. Lineage stays in the ask envelope. `sql_currency.py` is unchanged versus `ca34419d`.
- **Gate.** Checker re-run: 258 PASS / 27 FAIL / 285. The 11 `passport_generic_like_low` cells stay PASS. Parent `cdd3ae2a` 169 PASS stay PASS. Untraced-default columns on that re-run: 0, not added to the pass count.
- **Not this ticket:** Presidio; dms#304 deny file; COMPLETE; merge.

## 2026-10-01 - OVERMASK-01: birth and passport cues, lineage fail-closed (#318)

- **Ticket.** [PII-MASK-02 #318](https://github.com/Netie-AI/dms/issues/318) follow-up. Does not stamp COMPLETE. Does not merge. Does not close the issue.
- **Change.** A date is a DOB only with a birth cue (column, table, nearby prose, or a sqlglot source column). A passport-shaped code needs a nearby passport cue. Served SQL that cannot name a source column masks that date column. No SQL keeps the cue rule. `scripts/pii_mask_check.py` is untouched.
- **Gate.** Checker re-run: 247 PASS / 38 FAIL / 285. The 11 new FAILs are `passport_generic_like_low` cells whose synthetic text is `note A12345678 end` (no passport cue). Parent `cdd3ae2a` 169 PASS stay PASS. Untraced-default columns on that re-run: 0, not added to the pass count. 52-pack offline: exact 0/16/36/0/0, generative 0/26/11/15/0 (OK/LAYER/ABSTAIN/WRONG/ORACLE_ERROR).
- **Not this ticket:** Presidio; dms#304 deny file; COMPLETE; merge.

## 2026-10-01 - PII-MASK-02: drop checker EXCLUDE relabel (#318)

- **Ticket.** [PII-MASK-02 #318](https://github.com/Netie-AI/dms/issues/318) Epic ruling on PR #320. dms#318 stays open. Does not stamp COMPLETE. Does not merge.
- **Change.** This PR does not modify `scripts/pii_mask_check.py` versus its merge base. dms#304 has not merged, so that base is `6da6e44` and the checker is untouched. Honest three-path table: **258 PASS, 27 FAIL, 285**. The 27 are `person_name_shape_low` on `drivers.nationality`, `member.position`, `patient.diagnosis`, `users.location`, `schools.city`, `schools.county`, `schools.district`, `schools.doctype`, `schools.edopsname`, `schools.eilname`, `schools.mailcity`, `schools.school`, `schools.soctype`.
- **Still open.** Those 27 go to dms#304's deny/preflight file, owned by the dms#304 writer. Value-based detection of medical, location, nationality, role, and place-name columns is the remaining dms#318 work. `pii.py` widen-only is unchanged.
- **Not this ticket:** editing `scripts/pii_mask_check.py`; `table_allowlist.yaml`; `scripts/score_bird.py`; lifting BIRD or dms#284; COMPLETE; merge.

## 2026-10-01 - PII-MASK-02: close dms#303 three-path FAILs, widen-only (#318)

- **Ticket.** [PII-MASK-02 #318](https://github.com/Netie-AI/dms/issues/318) under dms#303. Does not stamp COMPLETE. Does not merge. Does not lift the BIRD block or dms#284's live block. CI fixtures, not live.
- **Change.** WIDEN-ONLY vs `cdd3ae2a`. `dms_core/pii.py` also masks free-text person names (Title-Case pattern on free-text columns; person-name columns including `admfname` / `admlname`), Malaysian landlines `0[3-9]`, passport-shaped values, street-address columns and `123 Fake Street` / `Place XX` values, account numbers inside text and URL query strings, DOB dates for every 4-digit year, and a whole-value date on a column that is not an event date or calendar grain. Scan fixture unchanged (counts only; sha256 `878f664d1d920bee99b3859285dd669b86edc16945288a5251c2fa66fae0c330`).
- **Gate.** `tests/test_pii_mask_02.py`. Synthetic values only. 11 new tests fail on `cdd3ae2a`; `test_old_matches_still_mask`, `test_non_pii_stays_visible`, and `test_scan_sha_unchanged` pass there. `tests/test_pii_01.py` and `tests/test_pii_mask_check_01.py` are not edited. No skip/xfail. No scorer, oracle, label, pin, or protected-path edits.
- **Not this ticket:** BIRD allowlist (`tests/fixtures/bird_minidev/table_allowlist.yaml`, `scripts/score_bird.py`); lifting BIRD or dms#284; Cortex #268; COMPLETE; merge.

## 2026-10-01 - ORACLE-FIX-02 gating: live missing engine date is INVALID (#308)

- **Ticket.** [ORACLE-FIX-02 #308](https://github.com/Netie-AI/dms/issues/308) / PR #310. Gating conditions before merge. Does not stamp COMPLETE. Does not merge. CI fixtures, not live.
- **Change.** A live round with no recorded answer-engine `CURRENT_DATE` is `INVALID` and is not judged. It never falls back to `--oracle-db` `CURRENT_DATE`. Offline `bind_oracle_params` / `execute_sql` auto-fill remains the same DuckDB file `submit()` uses. `rows_mismatch_reason` and `judge_detailed` comparison unchanged.
- **Gate.** `tests/test_oracle_fix_02.py::test_live_round_without_engine_date_is_invalid_not_judged`. Two-date and midnight tests stay. `test_oracle_fix_01.py` not edited this round.
- **Not this ticket:** other oracles; COMPLETE; merge.

## 2026-10-01 - SERVED-ATTR-01: per-call served attribution on every ask envelope (#305)

- **Ticket.** [SERVED-ATTR-01 #305](https://github.com/Netie-AI/dms/issues/305) under dms#231. Does not close tickets. Not COMPLETE. No live figures.
- **Change.** Every ask envelope from `Executor.live_ask` carries `served_attribution`: `reported` (Cortex sent `served_provider` and `served_model` for every generate leg), `missing` (a generate call may have reached a model and attribution is absent or null, including one unattributed retry or a timeout leg already on the payload), `none` (no model call: pre-gate abstain, certified hit, bearer refuse with zero HTTP calls, or a climb Cortex reports as UNARMED/NO_KEY/REFUSED_AUTH). `generate_legs[].served_provider`/`served_model` are copied per leg as received. The contract-ask fallback after a generative miss keeps the setup fields and `generate_legs`. Nothing is inferred from logs, config or SQL.
- **Diagnostic.** `DMS_SERVED_ATTR_DIAG=1` (off by default; swap: a prove run turns it on) adds `served_payload_keys` = top-level key names of the Insights payload and their count, never values.
- **Gate.** `tests/test_served_attr_01.py`, 17 tests on the envelope (`assert_envelope_valid`, rows, text), three through `POST /v1/chat/ask`. On parent `cdd3ae2`: 16 failed, 1 passed. The pass is `test_diag_flag_off_by_default_records_nothing` (the flag stays off). The 16 fail on `served_attribution` / `served_provider` / `served_payload_keys` missing, or on a per-leg shape the parent does not copy. No existing test edited, no skip/xfail. Ranking answers on this parent include a second cell next to `WH-C`; those four tests assert `WH-C` is in the row and the text. The generate-SQL path still pins the one-column row.
- **Not this ticket:** Cortex code (Cortex#269); the grid runner's INVALID label (dms#299); client timeout values and the ranking-after-timeout answer path (dms#317).

## 2026-09-25 - ORACLE-FIX-02 amendment 2: engine date bookends, round INVALID (#308)

- **Ticket.** [ORACLE-FIX-02 #308](https://github.com/Netie-AI/dms/issues/308) comment 5832321962 (20:24 MYT). Adds to the bind-date work. Does not stamp COMPLETE. Does not merge. CI fixtures, not live.
- **Change.** Each scoring round reads `CURRENT_DATE` + `TimeZone` from the answer engine, never `datetime.now()`. Offline A/B / prove: `connect_file` on the submit DuckDB, `SELECT CURRENT_DATE` on that connection before execute, bookend before/after the round, bind `$as_of` to the before date. Live HTTP cannot share the remote engine session; bookends use `--oracle-db` DuckDB `CURRENT_DATE`, never the harness clock. Timezone is stored on the score report. If before != after, the round is labelled `INVALID` at the run layer and is not printed as WRONG. Judge verdicts (`OK`/`WRONG`/`ORACLE_ERROR`/`ABSTAIN`/`LAYER`) and `oracle_row_match` comparison are unchanged.
- **Gate.** `tests/test_oracle_fix_02.py::test_round_invalid_when_engine_date_crosses_midnight` (mismatched pair -> INVALID, not WRONG; matching pair not INVALID). Two-date bind test unchanged. `test_oracle_fix_01.py` not edited this round.
- **Not this ticket:** other oracles; comparator edits; COMPLETE; merge.

## 2026-09-25 - PII-MASK-CHECK-01: free-text PII + NANP/intl phones (#303)

- **Ticket.** [PII-MASK-CHECK-01 #303](https://github.com/Netie-AI/dms/issues/303) under dms#272 / parked EPIC-BANK-01 #267. Does not stamp COMPLETE. Does not merge. CI fixtures, not live. Does not lift Platform's BIRD exclusion.
- **Change.** WIDEN-ONLY. `dms_core/pii.py` searches inside free text (not only fullmatch) for email, phone, card and date-of-birth shapes, and adds NANP/US plus spaced international phone shapes. A free-text column with any hit is dropped from retrieve sampling; export masks the match (or the cell). DOB column names (`birth_date` / `dob` / `birthday`) are classified before the `date$` metric skip. Scan fixture: `tests/fixtures/pii_hold/flagged_columns.csv` (counts only; source sha256 `878f664d1d920bee99b3859285dd669b86edc16945288a5251c2fa66fae0c330`). Checker: `scripts/pii_mask_check.py`.
- **Gate.** `tests/test_pii_mask_check_01.py`. Synthetic values only (`example.invalid`, `555-01xx`, `4111...`). Fails on parent `0c81026` and prove `3f0353a6` (pii.py identical). Existing `tests/test_pii_01.py` unchanged. No skip/xfail. No BIRD database. Fake transport only.
- **Not this ticket:** lifting the BIRD exclusion (needs every row PASS, a different-run Verify YES, and Gating GREEN); Cortex #268; live prove; COMPLETE; merge.

## 2026-09-25 - ORACLE-FIX-02: cq_audit_overdue binds the run date (#308)

- **Ticket.** [ORACLE-FIX-02 #308](https://github.com/Netie-AI/dms/issues/308) under dms#231 / EPIC-020 / dms#178. Does not stamp COMPLETE. Does not merge. CI fixtures, not live.
- **Cause (recorded first).** dms#292 `run_oracle_select` on `cq_audit_overdue`: seeded `demo_warehouse.py` lake returns err=None (`suppliers.last_audit_date` DATE exists). SCORE-ROWS-01 / `score_curated --self-check` harness lake (`sales` / `sku_sales` only) returns `CatalogException:Catalog Error: Table with name suppliers does not exist!`. The remaining defect on the seed is `CURRENT_DATE` (expected rows follow the wall clock).
- **Change.** `cq_audit_overdue` oracle SQL binds `$as_of` in place of `CURRENT_DATE`. 90-day rule matches DMS `audit_overdue` in `packages/executor/dms_executor/ontology.py:2036-2044` (`CAST(f.last_audit_date AS DATE) < CURRENT_DATE - INTERVAL 90 DAY`). Seed dates unchanged. Harness passes the recorded engine date into the oracle; comparison logic in `oracle_row_match.py` and labels in `score_curated.py` are untouched. 1b records this merge as the oracle-file commit; nothing already run is relabelled.
- **Gate.** `tests/test_oracle_fix_02.py::test_cq_audit_overdue_bound_as_of_two_dates` (seed-derived rows at two as-of dates). Two tightenings in `tests/test_oracle_fix_01.py`: (a) remove `cq_audit_overdue` from `_OWN_ORACLE_ERROR`; (b) zero-row check covers every oracle whose `expect` is an answer. Refuse/abstain stay exempt by `expect`. `trap_high_risk_pending` out of scope. No skip/xfail.
- **Not this ticket:** other oracles; live prove; COMPLETE; merge; Phase 1 re-label.

## 2026-09-25 - ONTO-STORE-01: durable versioned ontology store (#279)

- **Ticket.** [ONTO-STORE-01 #279](https://github.com/Netie-AI/dms/issues/279) under CONNECT-ASK-01 #277 / EPIC-020 #178. Does not close tickets. Not COMPLETE. No live figures.
- **Change.** Alembic `0004_ontology_store` after `0001`-`0003`: `ontology_version` (space, source identity kind+host+database+schema, schema fingerprint, status proposed|active|superseded, created_by, created_at); `onto_object_type`; `onto_property` (PK flag); `onto_link` (from/to types, FK columns, declared one-to-one|one-to-many, measured cardinality from `verify()`); `onto_measure` (column, aggregate, grain); every element state proposed|confirmed|rejected; `onto_object`; `onto_link_instance`; `onto_audit` (who, action type, inputs, result, when). Thin repository in `dms_core.control_plane.onto_store`: load active, load by version, list versions. The only write is reconnect: same identity+fingerprint returns the same version id; a changed fingerprint inserts a new proposed version and one audit row; the old active row is not updated. First snapshot bootstraps `active`. Confirm/reject is the next ticket.
- **Guards.** Extract-only (DR-0005). No credentials, connection strings, or passwords in any column. No Cortex/LLM/network. Fingerprint is a sha256 of sorted tables/columns/types/PKs/FKs (stable under column-order changes).
- **Gate.** `tests/test_onto_store_01.py` (no skip / xfail / importorskip). Floor 1 calls 0004 `upgrade()`/`downgrade()` on a recording Alembic `op` because GitHub CI sets `DMS_SKIP_CONTROL_PLANE_TESTS=1`; live `alembic upgrade head` is `tests/control_plane/conftest.py` when Postgres is up.
- **Not this ticket:** action engine confirm/reject, ask-path wiring, COMPLETE, merge.

## 2026-09-25 - ORACLE-FIX-01: curated oracles use demo seed txn_type (#301)

- **Ticket.** [ORACLE-FIX-01 #301](https://github.com/Netie-AI/dms/issues/301) under dms#231 / EPIC-020 / dms#178. Does not stamp COMPLETE. Does not merge. CI fixtures, not live.
- **Change.** Nine curated oracles in `tests/fixtures/curated_ceo/oracles.yaml` filter `txn_type = 'outbound'` (the value `demo_warehouse.py` seeds and `_REVENUE_SQL` uses). Not `'OUT'` (Cortex warehouse). Value from seed source, never from an answer. Phase 1 figures are not re-labelled; 1b and later runs record this merge commit as the oracle file commit.
- **Gate.** `tests/test_oracle_fix_01.py::test_curated_oracles_match_demo_seed_txn_type`. Seeded tmp lake. Fails on parent `f5fcc42e` (R-0007): nine `'OUT'` literals and nine zero-row oracles. `cq_audit_overdue` keeps its own ORACLE_ERROR category. No skip/xfail. No existing-test edit. Scorer, questions, pins, contract, invariants, import-linter, `.github/` untouched.
- **Not this ticket:** live prove; COMPLETE; merge; Phase 1 re-label.

## 2026-09-25 - GRANT-READ-01: generate context and cascade ignore unticked uploads (#297)

- **Ticket.** [GRANT-READ-01 #297](https://github.com/Netie-AI/dms/issues/297) under EPIC-020 / dms#178. Does not stamp COMPLETE. Does not merge. CI fixtures, not live. No Cortex ranking claim.
- **Claim.** uploads not selected by the caller never enter the generate context.
- **Change.** Ask path only: with no `tables`, cascade and retrieve use `requested or default_readable` (the same set `demo_acl` mints: grantable intersect DEMO_TABLES). With `tables`, intersection with `granted` only. If `grantable_tables` cannot be read, the ask uses an empty context and never falls back to the whole space. `DemoSessionStore.list_space_source_ids` reads the Executor warehouse, not the process default. `demo_acl`, the manifest, bearer/transport, qualifier guard, scorer, invariants, import-linter, contract pin, WRONG pins, `.github/`, `settings.py`, and `cortex_read.py` untouched.
- **Gate.** `tests/test_grant_read_01.py`. Fake httpx transport. Fails on parent `38f8924a` (R-0007). No skip/xfail. No existing-test edit.
- **Not this ticket:** live prove; COMPLETE; merge.

## 2026-09-25 - A2-06: caller ontology stays unread; missing verify cache abstains (#262)

- **Ticket.** [A2-06 #262](https://github.com/Netie-AI/dms/issues/262). Same PR. Does not merge. Does not stamp COMPLETE. CI fixtures, not live.
- **Verify.** `_compile_maybe_unverified` compiles on a private shallow copy (`verified=True` on the copy only). A scoped ask leaves the caller's `verified` and every link cardinality unchanged. `Ontology.verify` writes `_violations` on `self.__dict__`. If that slot is missing or None after a failed verify, plan and SQL both ABSTAIN `ontology_unverified`.
- **Gating.** `tests/test_hostile_schema_a2.py` differs from `3f0353a6` only by `_A2_06_OK` (three named ABSTAIN->OK pins). The six defect-touching pins stay byte-identical ABSTAIN.
- **Not this ticket:** live prove; COMPLETE; merge.

## 2026-09-25 - A2-06: scope ontology refusals to the failed subject (#262)

- **Ticket.** [A2-06 #262](https://github.com/Netie-AI/dms/issues/262) under EPIC-A2 #256. Does not stamp the epic COMPLETE. Does not invent a live coverage or WRONG=0 figure. Any n is a CI fixture.
- **Change.** `load_verified_ontology` keeps a caller-declared ontology when `verify` fails. Failed-link cardinality is never re-blessed. A hop through a failed `fk_intact` link is a use of that subject (plan path or SQL that reads both relations). A failed object key cites when it is the grain, a hop, a group/filter/via destination, or when SQL reads its relation. Compile of a clean plan uses a shallow copy so the caller's `verified` flag is not toggled. Lakes with no declared ontology (demo/live, BIRD) still drop the default demo ontology on failure.
- **Gate.** Flip list re-derived after the Epic hop ruling: only pins whose envelope rows equal the hostile-schema oracle as a **multiset** move ABSTAIN -> OK. A badge, OK status, or matching row count alone cannot pass. New fixtures (orphan-with-lines; duplicated dimension key) abstain when the path/SQL touches the failed subject. Defect-touching ABSTAIN pins stay. New: `tests/test_a2_06_scoped_ontology.py`. No skip/xfail. No invariants / import-linter / contract / WRONG / scorer / BEARER / QUAL-GUARD edits. Any n/M is CI fixtures, not live.
- **Not this ticket:** live prove; FX; COMPLETE; merge.

## 2026-09-25 - QUAL-GUARD-01: named abstain when a qualifier is dropped (#290)

- **Ticket.** [QUAL-GUARD-01 #290](https://github.com/Netie-AI/dms/issues/290) under EPIC-INSIGHTS-UX #178. Does not stamp the epic COMPLETE. Does not close #231. Does not edit `scripts/score_curated.py` (dms#292).
- **Change.** Deterministic qualifier extractor (time grain day/week/month/quarter/year including daily..yearly; time filter last/this N / named month/year; group-by `by X`/`per X`; named filter values). Coverage check on every non-abstain generate_sql / ranked retry / ontology_plan / bind_plan path before the envelope is stamped. Uncovered qualifier is named ABSTAIN `unhonored_qualifier:<kind>=<value>`. Ranked retry adds the grain/dimension or skips. Generate legs recorded. Route A `fallback:generate_empty`, route B `fallback:validate:<why>` (reject reason kept). Grain table in retrieve gains month/week/quarter/year. PII-01 masking untouched. No invented ontology grains.
- **Gate.** `tests/test_qual_guard_01.py` seeded fixtures only. Pack questions that newly abstain are listed on the PR. Pack figure measured under the old scorer (pre SCORE-ROWS-01), labelled CI fixtures / scorer OK, rows not compared. Not a live 52-row claim.
- **Not this ticket:** dms#292 scorer; live prove; Cortex; LLM.

## 2026-09-25 - SCORE-ROWS-01: curated judge compares answer rows with oracle SQL (#292)

- **Ticket.** [SCORE-ROWS-01 #292](https://github.com/Netie-AI/dms/issues/292) under EPIC-020 #178. Does not close tickets. Not COMPLETE. Does not invent a live WRONG=0 or coverage number. Bar PASS is only Platform's live row-compared `--prove-path`.
- **Change.** In live, `--prove-path`, `--ab` and `--climb`, `judge()` runs each `expect: l0` oracle SQL from `tests/fixtures/curated_ceo/oracles.yaml` read-only against `--oracle-db` (required on live host modes; schema_version recorded). Answer rows vs oracle rows as a multiset: column-order-insensitive value tuples, numbers rounded to the oracle ROUND scale, ORDER BY honoured only with LIMIT (top-N), NULL equals NULL. Mismatch is WRONG (`rows_mismatch:count=<a>/<b>` or `rows_mismatch:values`). Failed oracle SQL is `ORACLE_ERROR`, never OK and never skipped. Refuse/abstain/trap keep the badge rule (confident is WRONG). Report categories answered / abstained / WRONG / LAYER / ORACLE_ERROR / excluded-pending-scan are each out of 52. For one release the old badge judge is printed beside the new one as `scorer_ok_rows_not_compared`. Helper: `scripts/oracle_row_match.py` (same multiset idea as BIRD `grade_envelope`, not that harness).
- **Gate.** `tests/test_score_rows_01.py` builds its own DuckDB fixture (no skip / xfail / importorskip). 3-row ungrouped vs monthly is WRONG; exact match OK; top-5 one SKU off WRONG; float past ROUND OK; missing column ORACLE_ERROR never OK; confident trap WRONG. Nine refuse/trap shapes each have a test. `--self-check` still passes on the 52-question pack. Existing scorer assertions were not loosened. No oracle SQL, WRONG pin, contract pin, invariants, import-linter, or `.github/` edits.
- **Figures.** Any number in this PR is a CI fixture out of 52, labelled `CI fixtures, not live`. Earlier KEEP_HOLD climb/WRONG figures stay KEEP_HOLD until re-run under this scorer on prove.
- **Not this ticket:** runtime `packages/` / `apps/`, live prove, changing oracles, COMPLETE, merge.

## 2026-09-25 - BEARER-01: generate=true bearer + transport guards (#289)

- **Ticket.** [BEARER-01 #289](https://github.com/Netie-AI/dms/issues/289) under EPIC-INSIGHTS-UX #178. Does not close tickets. Not COMPLETE. Does not clear the pilot security bar (KEY-01 #273 owns the demo default).
- **Generate only.** `POST /v1/insights` with `generate=true` (hosted `insights_post` and ask-lane `compute_insights`) sends the configured Cortex key as `Authorization: Bearer`. Empty or demo-viewer keys make no generate call. Plain `http` to a non-loopback host makes no generate call. Named ABSTAIN: `insights_bearer_missing`, `insights_bearer_insecure_transport`. Never WRONG. Ranked / `generate=false` / `cortex_read` / ontology-trust routes unchanged. `settings.py` and `cortex_read.py` untouched.
- **Must not:** mint or rotate a key; log or echo the token; edit existing tests; touch `.github/`, invariants, import-linter, `score_curated.py`, or `semantic_retrieve.py`.

## 2026-09-25 - PII-01: mask personal columns before Cortex context and in exports (#272)

- **Ticket.** [PII-01 #272](https://github.com/Netie-AI/dms/issues/272) under parked EPIC-BANK-01 #267. Does not stamp the epic COMPLETE. Does not close the bank bar.
- **Change.** Local deterministic detector in `dms_core/pii.py` (no network, no model). Column-name plus value-pattern checks for person names, Malaysian IC numbers, phones, emails and account numbers. Flagged sample values are dropped from retrieve `encodings` / `bound_values` before compute. Answer text, rows, xlsx and BI exports replace raw values with stable `DMSMASK_<kind>_<nn>` tokens. Aggregates keep their numbers. Detector errors fail closed (do not send the values). Not a sixth port: swap is Cortex #268 HTTP PII-MASK or a DLP call behind the same functions.
- **Placeholders.** Tokens are not email/phone/IC/account-shaped, so a plain regex second masker leaves them unchanged. Cortex #268 is not merged; the live both-maskers run is an honest leftover and is not claimed.
- **Gate.** `tests/test_pii_01.py` seeds a fake table, captures compute context, Insights POST `body["ontology"]` (GEN-RESTORE path: `retrieve_short_context` -> `compute_insights` ontology), plus export bytes, and asserts none of the seeded raw values appear. Demo `locations.name` / `supplier_name` stay unmasked so existing packs do not gain WRONG.
- **Not this ticket:** Cortex #268, login, TLS, auditor export, `scripts/score_curated.py`, live both-maskers prove.

## 2026-09-25 - GEN-RESTORE-01: Cortex setup fields copy-through (#276)

- **Setup fields.** When Insights returns `served_provider`, `served_model`, `served_local`, `learn_enabled`, `learn_source`, `route_store_id`, copy them onto the DMS answer envelope exactly as received. Null stays null. Missing stays absent. Never infer. Prove without Cortex#269 is expected to omit them. Harness fingerprint compare is dms#264 (parked). Not COMPLETE.

## 2026-09-25 - GEN-RESTORE-01: Insights compute seam, fail closed, WRONG=0 (#276)

- **Ticket.** Serves [GEN-RESTORE-01 #276](https://github.com/Netie-AI/dms/issues/276) under EPIC-INSIGHTS-UX #178. Does not close tickets. Not COMPLETE. Does not invent a live #231 score or bar PASS.
- **Seam.** Generative `live_ask` calls Cortex Insights only: `POST /v1/insights` generate=true, `GET /v1/insights/ontology` when ranking is omitted, one ranked-slot generate retry. Ask lanes never POST `/dms/query` (F-0055). `compute_query` stays for CONTRACT-FAKE-01 (`dms_query=False` or `compute_insights`). Timeout is `INSIGHTS_ASK_TIMEOUT_SECONDS = 8.0` (not the 120s contract timeout, not the old 45s /dms/query stall).
- **Fail closed.** Named ABSTAIN: `insights_unarmed`, `insights_refused`, `insights_unauthorized`, `insights_timeout`, `insights_no_sql_no_ranking`. None bind. `bind_on_miss=False` on every lane. `ask_path` 400 unless `DMS_HARNESS_ASK_PATHS`. Pre-gates stay. Validate then Cortex submit, or ABSTAIN.
- **plan_origin.** Answered envelopes stamp `plan_origin=generate_sql` or `plan_origin=ontology_ranking` next to `plan_source`.
- **Chart.** `_l2_envelope` reuses `chart_from_rows` (the Cortex contract fallback). No chart when rows do not fit. No new builder.
- **Keys.** No provider keys in the body. Model access stays in Cortex via OpenVault.
- **Not this ticket:** live Studio re-prove (#231, Platform), CONNECT-ASK-01 (#277), deleting `/dms/query`, moving pre-gates (GEN-07), `semantic_retrieve.py` (PII-01 #272).

## 2026-09-25 - A1-02: record Cortex ROUTER-1 served_* fields (#264)

- **Ticket.** Follow-up on [A1-02 #264](https://github.com/Netie-AI/dms/issues/264). Cortex ROUTER-1 (#269) returns `served_provider`, `served_model`, `served_local` on Insights answers; GEN-RESTORE-01 copies them onto the DMS envelope with `learn_enabled`, `learn_source`, `route_store_id`.
- **Change.** The Mini-Dev harness reads those exact names from the DMS answer envelope. Absent is `unknown`, never guessed. Per-answer fields, run-level mix, and `setup_fingerprint` all include them. Also records `plan_origin` (`generate_sql` or `ontology_ranking`) and counts them separately. Fixtures `served_present.json` / `served_absent.json` / `served_nested.json`.
- **Must not:** guess from aliases; live Mini-Dev score; merge.

## 2026-09-25 - A1-02: BIRD Mini-Dev harness (EPIC-A1 #257, #264)

- **Ticket.** [A1-02 #264](https://github.com/Netie-AI/dms/issues/264). Rebuild on main after EPIC-A2 (#230), A2-05 (#261), and GEN-RESTORE-01 (#276). Held local `a1-02` @ `6396dec` was never pushed. Does not stamp EPIC-A1 COMPLETE. Does not touch `scripts/score_curated.py`.
- **Harness.** `python scripts/score_bird.py --minidev <mini_dev_postgresql.json> --live` POSTs each question to `/v1/chat/ask`, executes gold SQL read-only, and grades envelope rows as a multiset (column-order-insensitive). Prints n, answered, RIGHT/ABSTAIN/WRONG, EX on answered, abstain rate, rule-of-three bound, per-db and per-difficulty breakdown, run SHA / time / data size. GOLD_ERROR is counted and excluded from n. `--limit` is smoke and is printed. `--self-check` plants on a synthetic Mini-Dev-shaped fixture (DuckDB via `dms_executor.minidev_gold`).
- **Numeric.** Not 4 dp absolute. Integers exact (29+ digit strings must not crash `norm_cell`). Other numbers: `|a-b| <= max(1e-9, 1e-6 * max(|a|,|b|))`.
- **Until Cortex ROUTER-1.** Live Cortex scoring requires `CORTEX_FREEROUTE_LEARN=0` and a fresh `CORTEX_ROUTE_STORE`, with before/after hash or row count in the artifact. Missing those is CONFIG, not a silent score. `--offline` / `--self-check` skip freeze.
- **Setup fields.** Each case copies six envelope fields from the DMS answer (`served_provider`, `served_model`, `served_local`, `learn_enabled`, `learn_source`, `route_store_id`) or records `unknown` (never guessed). Also records `plan_origin` (`generate_sql` or `ontology_ranking`) and counts them separately. `setup_fingerprint` covers learn flag, store state, and those setup fields. `--compare` refuses different fingerprints unless `--force-cross-setup` (labeled cross-setup).
- **Must not:** commit BIRD data; set a target; shrink the 500; quote a live Mini-Dev score from this tree (Platform baseline later); keys in code.

## 2026-09-25 - A2-05: currency asked vs currency in the data (EPIC-A2 #256, #261)

- **Ticket.** [A2-05 #261](https://github.com/Netie-AI/dms/issues/261). Founder chose sqlglot in DMS (hard rule 6 swap scenario). Replaces the regex/allowlist that failed four adversarial rounds. No FX conversion. Does not stamp #256 COMPLETE. Does not touch #262.
- **Change.** Pin `sqlglot>=27,<28` on `dms-executor`. Parser isolated in `dms_executor/sql_currency.py`. When a question names a currency, both typed-plan and generated-SQL paths parse DuckDB SQL, resolve select/aggregate outputs through CTEs, derived tables, subqueries, aliases and joins, and answer only if the measure unit is known and matches (column suffix or same-relation currency column). Else ABSTAIN naming the mismatch. Parse/lineage failure fails closed. Column-name vs currency-column conflict is unverified.
- **Gate.** `*/revenue_usd/*` pins move WRONG -> ABSTAIN. A2 gate confident WRONG 7 -> **0**. Questions naming no currency are unchanged. Round 1-3 bypasses are regression tests in `tests/test_sql_currency_a2_05.py`.
- **Not this ticket:** FX rates; #262 scope-refusal; `scripts/score_curated.py`.

## 2026-09-23 - A1-01: scorers print n and the rule-of-three bound beside WRONG=0 (EPIC-A1 #257, #263)

- **Ticket.** First ticket of [EPIC-A1 #257](https://github.com/Netie-AI/dms/issues/257). Reporting only; no verdict logic touched. Built in its own worktree and accepted by an independent adversarial verifier on the first round.
- **Change.** `scripts/score_bound.py` (shared helper: `bound_pct = 300/answered` or None, a checker that rejects any `WRONG=0` / `0 confidently wrong` line without `answered=` and a bound on it or the next line). `score_bird.py` and `score_answers.py` print `answered=<n> bound about X pct (rule of three, 95 pct)`, or `bound n/a (nothing answered)`, and stamp `answered` / `bound_pct` (null when unanswered) into their JSON artifacts. Both `--self-check` / `--oracle-only` CI steps now fail if the line regresses to a bare zero.
- **Why.** NETIE.md rule 7: below n=300 a printed 0 invites reading 0 percent. `ontology_bench.py` already did this; the other two did not.
- **Not this ticket:** `scripts/score_curated.py` (CLIMB-13 PR #240 owns it); any coverage target; any BIRD number as a claim.

## 2026-09-23 - A2-02/03/04: schema-defect refusals (EPIC-A2 #256)

- **Tickets.** #258 A2-02, #259 A2-03, #260 A2-04. Each built in its own worktree and accepted by an independent adversarial verifier (#259 after one repair round). #261 A2-05 (currency) not in this entry: its verifier rejected round 2.
- **#258.** A caller-declared ontology that fails `verify` now refuses generated SQL that reads a failed link's relations, and both paths name the violation (check, link, orphan count) instead of a bare `ontology_unverified`. Lakes with no declared ontology (live product, BIRD) are unchanged; `score_bird --self-check` passes before and after.
- **#259.** `verify` refuses a link declared on the child's own key (`fk_is_child_key`) unless `one_to_one=True`, and names a sibling column that matches the parent key.
- **#260.** `add_object(..., business_key=[...])` is verified unique and non-null (`business_key_unique`). Declared only, no profiling.
- **Measured.** A2 gate n=40: confident WRONG 14 -> **7** (all 7 are currency, #261). Coverage costs pinned, not hidden: when one claim fails the whole declared ontology drops, so unaffected questions on that lake abstain (named).
- **Open, founder call.** `from_manifest` still treats a DB FK declared on the child's own PK as one-to-one (AdventureWorks shared-PK subtypes rely on it). Nothing yet produces `business_keys` from source UNIQUE constraints.

## 2026-09-23 - A2-01: hostile-schema envelope gate (EPIC-A2 #256)

- **Ticket.** First ticket of [EPIC-A2 #256](https://github.com/Netie-AI/dms/issues/256) (PRD-001 amendment accepted by founder 2026-09-23). Measurement only. No product code changed. Does not stamp #256 COMPLETE.
- **Gate.** `tests/test_hostile_schema_a2.py` plants four defects one at a time (orphan FK, FK on the wrong column, duplicate business key behind a surrogate, `revenue_usd` holding MYR) into a clean 3-table warehouse, asks 4 questions on the typed-plan and generated-SQL paths through `maybe_generative_ask` with a real duckdb submit, and grades envelope rows against oracle values, not row counts.
- **Measured.** n=40 envelopes, **14 confidently WRONG** on main @ `3c3b621`. Pinned in `MEASURED` so a fix or a regression both fail until the pin is edited. Owners: #258 (SQL path ignores failed verify), #259 (wrong-column FK), #260 (duplicate business key), #261 (currency never checked; 9 of 14).
- **Proves it can fail.** Flipping one pin to OK fails with the envelope's rows and text. A clean-schema control must answer with oracle values, so abstaining cannot pass for free.

## 2026-09-23 - GEN-PATH-CLIMB-13: unused parent-SQL leftover past ontology_plan=39 (#231)

- **Ticket.** Serves [GEN-PATH-CLIMB-13 #231](https://github.com/Netie-AI/dms/issues/231) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. Does not reopen #178. #228 RISE_PASS @ `dff2a6ea` (ontology_plan=39 bind_plan=0 WRONG=0 answered=39/49 on uncapped harness) stands as the measured floor.
- **Climb.** Score leftover Cortex metrics.yaml parent-SQL of `certified_queries.yaml` L0s live already answers (`how many SKUs per category`, `what is our inventory worth per category`, Ops `freight spend per destination`) as `ontology_plan`. Same SQL as `cq_sku_count_by_category` / `cq_stock_value_by_category` / `cq_cost_by_destination`. Not PACK_METRICS expansion (prove-path is generative). Retrieve locks `per category` / `per destination` group plus `inventory worth` onto `stock_value_myr`; overlay spine slots `sku_count_per_category` / `inventory_worth_by_category` / `freight_spend_per_destination`. Harness unions the new L0s so this SHA cannot score the 39/49 pack. Live prove FAILs on ontology_plan<=39 or climb-13 rise L0s not `ontology_plan`. Frozen n=26 stays a floor, not a cap. Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 39 + WRONG=0 after deploy. CI green != climb PASS. QUALIFIED claim stays n=26. curated_ceo n=52.
- **Not this ticket:** climb PASS, #178 reopen, estate CLEAR, ticket close, greening planted refuses, pack shrink to fake a higher percent, reseating #237.

## 2026-09-23 - INSIGHTS-EXPORT-02: Power BI + Superset stubs from ask envelope (#189)

- **Ticket.** Serves [INSIGHTS-EXPORT-02 #189](https://github.com/Netie-AI/dms/issues/189) under EPIC-INSIGHTS-UX #178 Phase B. Does not stamp epic COMPLETE. Does not invent 99.95%. Does not reopen #108. Does not invent bar (4) PASS. Does not reseat #231/#237.
- **Export.** `POST /v1/chat/export.bi` copies an existing ask envelope into a Power Query `#table` and a Superset dataset JSON. Same gate as Excel (`answer_id` + badge). Does not re-ask Cortex, does not invent DAX/Superset metrics, does not emit a SQLAlchemy URI or DuckLake folder connector.
- **Honesty.** `complete` is always false. `live_connector` is always false. `needs_you` names Desktop / live ODBC / steward-hosted Superset. Prefer the named stub over a fake connector.
- **UI.** Power BI / Superset on the answer posts that envelope and shows the NEEDS-YOU panel. Filename `dms_answer_<answer_id>.pq` / `.superset.json` (no clock).
- **Not this ticket:** live Power BI Desktop walk, Superset-as-chrome, #178 COMPLETE, FRTR Copilot (#29).

## 2026-09-23 - ONTOLOGY-MULTIGRAIN-02: mg_sku_plant named missing_join/plant or granted path (#254)

- **Ticket.** Serves [ONTOLOGY-MULTIGRAIN-02 #254](https://github.com/Netie-AI/dms/issues/254) under EPIC-INSIGHTS-UX #178. Follow-up to #249 KEEP_HOLD (3/4): live `mg_sku_plant` died as bare `validate:ungranted:shipments`. Rebased onto GEN-03 #194 @ `9b29c565`. Does not stamp epic COMPLETE. Does not invent bar (1) PASS / 1PB LIVE.
- **Ask path.** Multi-grain compile is grant-aware. A SKU+plant ask either emits a join path whose tables the Space may read (Ops `shipments`+`locations`, or Finance `stock_value` via inventory+locations) or ABSTAINS `missing_join` naming `plant` -- never `validate:ungranted:shipments`. where_paths / WRONG=0 / refuse discipline from #238 stand. `bind_plan` stays non-confident. GEN-03 `ask_path` 400 + `bind_on_miss=False` on live_ask are unchanged.
- **Tests.** `tests/test_ontology_compile.py` mg_sku_plant: Finance shipping-cost named ABSTAIN; Ops shipping-cost granted path; Finance stock-value granted plant path. CI green != Platform live re-prove.
- **Not this ticket:** #178 COMPLETE, bar (1) PASS, 1PB LIVE, second vault / LIVE_KEY, reseating #194/#189/#231/#237/#238.

## 2026-09-23 - GEN-03: contain the ask path - no keyword-bound answer under a confident badge (#194)

- **Ticket.** Serves [GEN-03 #194](https://github.com/Netie-AI/dms/issues/194) under EPIC-INSIGHTS-UX #178. Does not close tickets. Not COMPLETE. No new climb number.
- **Refuse.** `POST /v1/chat/ask` with `ask_path` `exact` or `generative` returns 400 `ask_path_not_allowed` unless the server sets `DMS_HARNESS_ASK_PATHS` (default off). Checked first: no compliance gate, Cortex call, submit or ledger append on a refused request. Server config only, never a header (DR-0004).
- **Contain.** `live_ask` no longer POSTs Cortex `/dms/query` on any lane and passes `bind_on_miss=False` everywhere. Cortex ignores `mode`/`ontology` and returns no typed plan (KB F-0055), so the call always missed and the generative lane answered from `bind_plan` under L2_VALIDATED with wrong numbers. The paraphrase and vague-ask pre-gates still run where they were (moving them is GEN-07). `bind_plan` is kept for offline harnesses. Tip `f9cad233` multi-grain compile and GEN-PATH-REFUSE-01 named ABSTAIN stay `ontology_plan`, not bind_plan. Bar (2) KEEP_HOLD: predict / revenue-2099 is not L2 all-time pad; not-cold invert is not a confident badge (E11 sees quoted `"is_cold_storage"`). WRONG=0 not weakened.
- **Honest docstrings.** `cortex_client` compute no longer claims to be the engine's generate+validate path; deletion is CONTRACT-FAKE-01.
- **Not this ticket:** Cortex changes, the seam decision, GEN-04/05a/07, `scripts/score_curated.py` live `--ab` (400s on a customer origin until run against a measurement origin), ticket close.

## 2026-09-23 - GEN-PATH-REFUSE-01: named ABSTAIN when ontology path / metric missing (#238)

- **Ticket.** Serves [GEN-PATH-REFUSE-01 #238](https://github.com/Netie-AI/dms/issues/238) under EPIC-INSIGHTS-UX #178. Does not close #178. Does not stamp COMPLETE. Does not reseat GEN-03 `#194` ask_path 400 containment.
- **Refuse.** When Cortex Insights ranks an intended metric that does not resolve onto the verified DMS ontology, `maybe_generative_ask` returns ABSTAIN and names the gap in the customer text (`gap: unknown_measure: no measure named '...'`). Compile `unknown_measure` / `no_path` / `ontology_unverified` / `coverage_invalid` use the same named-gap sentence. Isolated gen does not `bind_plan` a nearby measure. Product lane does not return None into Cortex.ask on that miss.
- **Preserved.** Transport miss on a known measure still binds when `bind_on_miss=True` (GEN-02). Overlay recovery of a ranked id that compiles is not a gap. Planted refuses stay ABSTAIN. WRONG=0. OV/FreeRoute + Cortex only. No LIVE_KEY / `:5000` invent. E13 `audit_receipt` (#235/#252), multi-grain compile (#249/#234), SC grains (#232) stay on tip.
- **Tests.** `tests/test_gen_path_refuse.py`. Live uncapped prove remains Platform (`scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`). CI green is not a climb stamp.

## 2026-09-23 - ONTOLOGY-AUDIT-01-FLOOR: INVARIANT-CHANGE trailer for #235 squash (#252)

- **Ticket.** Serves [ONTOLOGY-AUDIT-01-FLOOR #252](https://github.com/Netie-AI/dms/issues/252) under EPIC-INSIGHTS-UX #178. Cures Verify R-0003 NO RELEASED on squash `dc752563` (push CI protected-paths FAIL: `tests/invariants/test_envelope.py` without `INVARIANT-CHANGE:` in the squash body).
- **Declare.** E13 `audit_receipt` include/exclude/unsure is declared on a commit that carries the trailer. Omit the receipt or stamp COMPLETE fails `assert_envelope_valid`. Does not weaken WRONG=0. Does not invent COMPLETE.
- **Ticket merge.** Squash-merge commit **body** MUST include `INVARIANT-CHANGE:` or push CI fails again. Do not re-YES the broken `dc752563`.
- **Not this ticket:** #178 COMPLETE, bar (1) PASS, #238/#194/#189 product work.

## 2026-09-23 - ONTOLOGY-AUDIT-01: include/exclude/unsure receipt on ask envelope (#235)

- **Ticket.** Serves [ONTOLOGY-AUDIT-01 #235](https://github.com/Netie-AI/dms/issues/235) under EPIC-INSIGHTS-UX #178. Does not close the epic. Does not stamp COMPLETE. Does not invent 99.95% / estate CLEAR.
- **Receipt.** `build_answer_envelope` always stamps `audit_receipt` with include rows, exclude reasons, and unsure/ABSTAIN (or explicit N/A with why). Include set is executed result rows only. Exclude is SQL WHERE/HAVING/FILTER or caller-supplied reasons; COMPLETE payloads are rejected and SQL is used instead. Unsure True from the engine demotes to ABSTAIN.
- **Pad.** A stated figure that is not an include cell, same-row gap, or full-column sum demotes. Missing cells are not treated as zero. The constructor does not grow include rows to make a total look complete.
- **Not this ticket:** #178 COMPLETE, FreeRoute client changes, GEN-03 ask_path containment, steward inspect of live Studio asks (Platform leftover).

## 2026-09-23 - ONTOLOGY-MULTIGRAIN-01: try_compile multi-grain before one-grain GEN-01 plan (#249)

- **Ticket.** Serves [ONTOLOGY-MULTIGRAIN-01 #249](https://github.com/Netie-AI/dms/issues/249) under EPIC-INSIGHTS-UX #178 (follow-up to #234 KEEP_HOLD). Rebased onto SC-ONTOLOGY-01 #232 @ `936d810`. Does not stamp epic COMPLETE. Does not invent bar (1) PASS / 1PB LIVE. #250 was a duplicate seat and is not this PR.
- **Ask path.** `maybe_generative_ask` runs `try_compile_multi_grain` after compute-unsure and **before** one-grain GEN-01 plan or SQL. Live ranking filling a sku-only `ontology_plan` no longer drops plant/day/lane/supplier. Envelope exposes `where_paths` and stamps `ontology_compile:where+importance` when that path wins. Honest ABSTAIN names `missing_join` / `missing_metric`. `bind_plan` stays non-confident. Coverage from #232 still stamps include/exclude/unsure on L2.
- **Tests.** `tests/test_ontology_compile.py` KEEP_HOLD cases: sku+plant, sku+day missing_join ABSTAIN, supplier+sku, sku+lane -- each with a one-grain ranked plan payload. CI green != Platform live prove.
- **Not this ticket:** #178 COMPLETE, bar (1) PASS, 1PB LIVE, second vault / LIVE_KEY, DB-GPT clone.

## 2026-09-23 - SC-ONTOLOGY-01: supply-chain grains SKU-supplier-plant-lane-day (#232)

- **Ticket.** Serves [SC-ONTOLOGY-01 #232](https://github.com/Netie-AI/dms/issues/232) under EPIC-INSIGHTS-UX #178. Does not close the epic. Does not stamp COMPLETE. Does not invent 1PB LIVE / fake supply-chain metrics.
- **Grains.** Named `sku` (alias of `product`), `supplier`, `plant` (alias of `location`), `day` (CAST `transactions.ts` when present), `lane` (origin->destination on shipments when origin column exists). Thin demo has dest-only shipments: lane is `missing_join` naming `origin_location_id`, not a padded route. Join `importance` 1/2/3 from a measure grain; grouping through M2M is filter-only.
- **Coverage.** Every compiled number carries include/exclude/unsure. Exclude always names `missing groups not zero-padded`. Ask path stamps `coverage` on ontology_plan envelopes. Missing metric/join ABSTAINS with the reason in assumptions/text. FreeRoute stays Cortex/OV `free+normal`. No LIVE_KEY / second vault. No pack shrink. GEN-03 containment untouched.
- **Regression.** `tests/test_sc_ontology.py`. CI green != Platform steward walk. #178 stays OPEN.

## 2026-09-23 - ONTOLOGY-COMPILE-01: ranked where-paths + importance for multi-join grains (#234)

- **Ticket.** Serves [ONTOLOGY-COMPILE-01 #234](https://github.com/Netie-AI/dms/issues/234) under EPIC-INSIGHTS-UX #178. Does not stamp epic COMPLETE. Does not invent 1PB LIVE. Parallel with #232 grains / #235 audit / #238 refuse / #194 GEN-03 -- this seat is compile, not ask_path containment or FreeRoute.
- **Compile.** `Ontology.compile_grains` locates sku/supplier/plant/lane/day, ranks where-paths by importance (shortest verified many-to-one first), then emits SQL. Missing object/join -> `missing_join` naming the grain. Missing measure -> `missing_metric`. Equal-importance paths still `ambiguous_path` (no silent pick). `bind_plan` is not the confident path: a >=2-grain miss compiles as `ontology_plan` or ABSTAIN. Plant aliases to `location` until #232 lands a plant object. Day with no calendar object abstains honestly.
- **Tests.** `tests/test_ontology_compile.py` -- two-grain conserve + ranked paths, missing join/metric, equal-importance refuse, ask-path `plan_source=ontology_plan` not bind_plan. CI green != Platform live prove.
- **Not this ticket:** #178 COMPLETE, 1PB LIVE, second vault / LIVE_KEY, DB-GPT clone, #232 grain tables, #194 ask_path 400.

## 2026-09-23 - SCALE-FREE-AI-01: FreeRoute multi-provider consume via OpenVault API (#233)

- **Ticket.** Serves [SCALE-FREE-AI-01 #233](https://github.com/Netie-AI/dms/issues/233) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. Platform/Free Keys owns mint; LIVE_KEY_ID is not rotated here.
- **Consume.** Prove/ask stay on FreeRoute `free+normal`. DMS resolves which free providers that preference would attempt vs skip from OpenVault HTTP (`/api/freeroute/status`, `/api/freeroute/onboard`, `/api/tool/register`, `/api/keys`). No `POST /v1/chat/completions` for discovery. No local vault Path scrape. No second vault. Duplicate labels skipped (`dup_label`). Paid primary hops skipped. WRONG=0 unchanged -- this does not add generate retries to burn more keys.
- **Harness.** `GET /v1/freeroute/providers` plus `python scripts/bakeoff_freeroute.py --self-check`. Docs: `docs/FREEROUTE_PROVIDERS.md`. Live catalog leftover is Platform (`OPENVAULT_URL` already on the host). CI green != climb PASS.
- **Not this ticket:** #178 COMPLETE, LIVE_KEY rotate, mass fake accounts, ticket close, climb/ontology/export edits.

## 2026-09-23 - AGI-BUYER-WALK-01: Studio buyer walk (ask + refuse) (#236)

- **Ticket.** Serves [AGI-BUYER-WALK-01 #236](https://github.com/Netie-AI/dms/issues/236) under EPIC-INSIGHTS-UX #178. Does not close the epic. Does not stamp COMPLETE. Does not invent logos / ARR / dashboard screenshots.
- **Walk.** `python scripts/walk_buyer_studio.py` on Studio. Five supply-chain asks must resolve as `plan_source=ontology_plan` or honest ABSTAIN (`ask_path=generative`). One planted refuse (`Just give me last month's number`) must ABSTAIN and print why. Artifacts cited: library/Studio receipt, ask envelope, Excel export from that envelope. Exact-match L0 does not count. Silent `127.0.0.1:8090` default is CONFIG, not PASS. CI green != live walk PASS.
- **Studio copy.** Operate Studio lists the five asks and the refuse demo. Clicks prefill Chat (`draftQuestion`). Download Excel copies envelope rows. No invented charts.
- **Not this ticket:** #178 COMPLETE, ontology compile, FreeRoute, fake buyer logos, ARR.

## 2026-09-21 - GEN-PATH-CLIMB-12: unused Ops parent-SQL leftover past ontology_plan=36 (#228)


- **Ticket.** Serves [GEN-PATH-CLIMB-12 #228](https://github.com/Netie-AI/dms/issues/228) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #226 RISE_PASS @ `6eb89562` (ontology_plan=36 bind_plan=0 WRONG=0 answered=36/46 on uncapped harness) stands as the measured floor.
- **Climb.** Score leftover Ops parent-SQL of Cortex `certified_queries.yaml` L0s live already answers (`SKU count by category`, `stock value by category`, `shipment cost by destination`) as `ontology_plan`. Same SQL as `cq_sku_count_by_category` / `cq_stock_value_by_category` / `cq_cost_by_destination`. Not PACK_METRICS expansion (prove-path is generative). Ontology spine slot `shipment_cost_by_destination` plus retrieve/overlay lock sku-by-category onto `sku_count`, stock-value onto `stock_value_myr`, shipment-cost onto `shipping_cost_myr`. Harness unions the new L0s so this SHA cannot score the 36/46 pack. Live prove FAILs on ontology_plan<=36 or climb-12 rise L0s not `ontology_plan`. Frozen n=26 stays a floor, not a cap. Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 36 + WRONG=0 after deploy. CI green != climb PASS. QUALIFIED claim stays n=26. curated_ceo n=49.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses, pack shrink to fake a higher percent.

## 2026-09-21 - GEN-PATH-CLIMB-11: unused certified leftover past ontology_plan=33 (#226)

- **Ticket.** Serves [GEN-PATH-CLIMB-11 #226](https://github.com/Netie-AI/dms/issues/226) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #224 RISE_PASS @ `f833e567` (ontology_plan=33 bind_plan=0 WRONG=0 answered=33/43 on uncapped harness) stands as the measured floor.
- **Climb.** Score leftover Cortex `certified_queries.yaml` L0s live already answers (Ops `Show warehouse capacity utilisation`, Ops `Show the CCTV camera for warehouse A`, Ops `Which SKUs are below reorder level in warehouse A?`) as `ontology_plan`. Same parent SQL as Finance L0s. Not PACK_METRICS expansion (prove-path is generative). Retrieve/overlay lock utilisation/cctv onto `utilisation_pct` and low-stock onto `below_reorder_lots`. Harness unions the new L0s so this SHA cannot score the 33/43 pack. Live prove FAILs on ontology_plan<=33 or climb-11 rise L0s not `ontology_plan`. Frozen n=26 stays a floor, not a cap. Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 33 + WRONG=0 after deploy. CI green != climb PASS. QUALIFIED claim stays n=26. curated_ceo n=46.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses, pack shrink to fake a higher percent.

## 2026-09-21 - GEN-PATH-CLIMB-10: unused certified leftover past ontology_plan=30 (#224)

- **Ticket.** Serves [GEN-PATH-CLIMB-10 #224](https://github.com/Netie-AI/dms/issues/224) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #222 RISE_PASS @ `1257fc3b` (ontology_plan=30 bind_plan=0 WRONG=0 answered=30/40 on uncapped harness) stands as the measured floor.
- **Climb.** Score leftover Cortex `certified_queries.yaml` L0s live already answers (Ops `Which items are expired?`, Ops `Which locations are cold storage?`, Ops `Which locations are above 90 percent capacity?`) as `ontology_plan`. Same parent SQL as Finance L0s. Not PACK_METRICS expansion (prove-path is generative). Retrieve/overlay lock expired onto `stock_value_myr` and cold/capacity onto `utilisation_pct`. Harness unions the new L0s so this SHA cannot score the 30/40 pack. Live prove FAILs on ontology_plan<=30 or climb-10 rise L0s not `ontology_plan`. Frozen n=26 stays a floor, not a cap. Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 30 + WRONG=0 after deploy. CI green != climb PASS. QUALIFIED claim stays n=26. curated_ceo n=43.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses, pack shrink to fake a higher percent.

## 2026-09-21 - GEN-PATH-CLIMB-09: unused certified leftover past ontology_plan=27 (#222)

- **Ticket.** Serves [GEN-PATH-CLIMB-09 #222](https://github.com/Netie-AI/dms/issues/222) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #220 RISE_PASS @ `4f189f81` (ontology_plan=27 bind_plan=0 WRONG=0 answered=27/37 on uncapped harness) stands as the measured floor.
- **Climb.** Score leftover Cortex `certified_queries.yaml` L0s live already answers (Ops `How many SKUs in inventory?`, Ops `SKU count in inventory`, Ops `List chemicals in inventory`) as `ontology_plan`. Not PACK_METRICS. Retrieve/overlay lock chemicals onto `stock_value_myr`. Harness unions the new L0s so this SHA cannot score the 27/37 pack. Live prove FAILs on ontology_plan<=27 or climb-09 rise L0s not `ontology_plan`. Frozen n=26 stays a floor, not a cap. Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 27 + WRONG=0 after deploy. CI green != climb PASS. QUALIFIED claim stays n=26. curated_ceo n=40.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses, pack shrink to fake a higher percent.

## 2026-09-18 - GEN-PATH-CLIMB-08: unused certified leftover past ontology_plan=24 (#220)

- **Ticket.** Serves [GEN-PATH-CLIMB-08 #220](https://github.com/Netie-AI/dms/issues/220) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #218 RISE_PASS @ `9b73b377` (ontology_plan=24 bind_plan=0 WRONG=0 answered=24/34 on uncapped harness) stands as the measured floor.
- **Climb.** Score leftover Cortex `certified_queries.yaml` L0s live already answers (`top 3 categoty sales`, Ops sku count, Ops sku count by category) as `ontology_plan`. Not PACK_METRICS. Retrieve/overlay aliases certified `categoty` to `category`. Harness unions the new L0s so this SHA cannot score the 24/34 pack. Live prove FAILs on ontology_plan<=24 or climb-08 rise L0s not `ontology_plan`. Frozen n=26 stays a floor, not a cap. Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 24 + WRONG=0 after deploy. CI green != climb PASS. QUALIFIED claim stays n=26. curated_ceo n=37.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses, pack shrink to fake a higher percent.

## 2026-09-18 - GEN-PATH-CLIMB-07: unused certified synonyms past ontology_plan=21 (#218)

- **Ticket.** Serves [GEN-PATH-CLIMB-07 #218](https://github.com/Netie-AI/dms/issues/218) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #216 RISE_PASS @ `41f5824f` (ontology_plan=21 bind_plan=0 WRONG=0 answered=21/31 on uncapped harness) stands as the measured floor.
- **Climb.** Score leftover Cortex `certified_queries.yaml` synonyms of L0s live already answers (`Top 5 selling SKUs by sales`, `show top 3 category sales`, `top 3 category sales`) as `ontology_plan`. Not PACK_METRICS. Retrieve lock `category sales` group. Harness unions the new L0s so this SHA cannot score the 21/31 pack. Live prove FAILs on ontology_plan<=21 or climb-07 rise L0s not `ontology_plan`. Frozen n=26 stays a floor, not a cap. Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 21 + WRONG=0 after deploy. CI green != climb PASS. QUALIFIED claim stays n=26. curated_ceo n=34.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses, pack shrink to fake a higher percent.

## 2026-09-18 - GEN-PATH-CLIMB-06: dual-flat 17/26 root-cause + rise L0s (#216)

- **Ticket.** Serves [GEN-PATH-CLIMB-06 #216](https://github.com/Netie-AI/dms/issues/216) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. Dual KEEP_HOLD: #212 @ `aa0ef108` and #214 @ `683827ed` both Platform ontology_plan=17 bind_plan=0 WRONG=0 answered=17/26.
- **Diagnosis.** Frozen 26 saturates at 17 L0s; remaining 9 are planted traps (WRONG if greened). Live `--prove-path --url` loads local `tests/fixtures/curated_ceo/questions.yaml` (`score_pack_live`); Studio SHA does not include the pack. #212's `cq_audit_overdue` and #214's four certified synonyms never entered a 17/26 stamp. #214 `_leftover_l0_unscored` only required leftover ids asked, not ontology_plan OK. 3/4 synonyms already lock #210 measures — if POSTed, ontology_plan would be >17. Ranking/ask_path on the original 17 were not no-ops.
- **Climb.** Union rise L0s in the prove harness so this SHA cannot score frozen 26. Live prove FAILs on ontology_plan<=17 or rise L0s not `ontology_plan`. `/health` `gen_path_climb` advertises pack identity (deploy coupling). Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 17 + WRONG=0 after deploy. CI green != climb PASS. A 17/26 stamp is FAIL on this SHA. QUALIFIED claim stays n=26.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses.

## 2026-09-18 - GEN-PATH-CLIMB-05: certified synonyms beyond flat ontology_plan=17 (#214)

- **Ticket.** Serves [GEN-PATH-CLIMB-05 #214](https://github.com/Netie-AI/dms/issues/214) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #212 KEEP_HOLD @ `aa0ef108` (ontology_plan=17 bind_plan=0 WRONG=0 answered=17/26) stands as the measured floor.
- **Diagnosis.** #212 CI GREEN left live flat because (1) all 17 frozen-pack L0s already compiled as ontology_plan and the other 9/26 are planted traps, (2) leftover `cq_audit_overdue` grew n to 27 but Platform scored **17/26** so the new ask never entered the denominator. Ranking/ask_path/retrieve on those 17 were not no-ops. `last_audit_date` on live lake remains a ceiling for that one leftover, not the 17.
- **Climb.** Score Cortex `certified_queries.yaml` synonyms of L0s live already answers (`How many SKUs in inventory?`, `SKU count in inventory`, `Top 5 SKUs by revenue`, `top 3 categories by sales value`) as `ontology_plan`. Not PACK_METRICS. Retrieve lock `categories`+sales. Audit typed-filter no longer None-outs when the verified measure exists. Harness fails closed if leftover L0 ids are not scored. Planted refuses stay ABSTAIN. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 17 + WRONG=0 after deploy. CI green != climb PASS. A 17/26 stamp is the frozen pack, not this SHA. QUALIFIED claim stays n=26.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses.

## 2026-09-18 - GEN-PATH-CLIMB-04: leftover Cortex L0 (audit overdue) beyond ontology_plan=17 (#212)

- **Ticket.** Serves [GEN-PATH-CLIMB-04 #212](https://github.com/Netie-AI/dms/issues/212) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #210 RISE_PASS @ `0a5c6a9c` (ontology_plan=17 bind_plan=0 WRONG=0) stands.
- **Climb.** 17/26 L0s were already ontology_plan. Leftover Cortex certified `cq_audit_overdue` ("Which suppliers have an audit overdue?") was not in the score pack and not in PACK_METRICS. Honest `audit_overdue` measure (90-day last_audit FILTER at supplier grain) compiles as `ontology_plan` via exhausted-ranking overlay. Finance has rows. Ops without `suppliers` still ABSTAIN. Planted refuses stay ABSTAIN. Not exact-match pack expansion. FreeRoute `free+normal` retry uses overlay slots. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 17 + WRONG=0 after deploy. CI green != climb PASS. curated_ceo n=27; QUALIFIED claim stays n=26 (floor, not a lock). Frozen baselines are not rewritten.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses.

## 2026-09-18 - GEN-PATH-CLIMB-03: exhausted-ranking pack overlay beyond ontology_plan=13 (#210)

- **Ticket.** Serves [GEN-PATH-CLIMB-03 #210](https://github.com/Netie-AI/dms/issues/210) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #208 RISE_PASS @ `b9836bfa` (ontology_plan=13 bind_plan=0 WRONG=0) stands.
- **Climb.** When prefer-locked ranking walk exhausts (Cortex YAML never ranked the pack id), overlay a question-matched spine pack id onto the retrieve prefer lock. Remaining pack-id group/keep_gt shapes (cold / expired / chemicals / cctv / supplier_rank / low_stock). Honest `supplier_rank_score` (risk+lead formula) so finance ranking compiles as `ontology_plan`; Ops without suppliers still ABSTAIN. Planted refuses stay ABSTAIN. FreeRoute `free+normal` retry uses overlay slots. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 13 + WRONG=0 after deploy. CI green != climb PASS.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses.

## 2026-09-18 - GEN-PATH-CLIMB-02: prefer-locked ranking walk beyond ontology_plan=11 (#208)

- **Ticket.** Serves [GEN-PATH-CLIMB-02 #208](https://github.com/Netie-AI/dms/issues/208) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / estate CLEAR. #180 RISE_PASS @ `58d27a81` (ontology_plan=11 bind_plan=0 WRONG=0) stands.
- **Climb.** Prefer-locked ranking walk past `sku_count` noise on SKU-list asks (top-5 revenue, top-3 volume, low-stock WH-A) so they compile as `ontology_plan` instead of aborting. FreeRoute `free+normal` generate retry sends the walked/resolved measure plus retrieve/pack slots, not the raw top pack id. `sales_top` pack-id overlay. Planted refuses stay ABSTAIN. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan > 11 + WRONG=0 after deploy. CI green != climb PASS.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses.

## 2026-09-18 - GEN-02: FreeRoute k-scale climb beyond #205 (#180)

- **Ticket.** Serves [GEN-02 #180](https://github.com/Netie-AI/dms/issues/180) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 99.95% / 57.69% as AI COMPLETE. Phase A CLEAR stands @ `e1f729a5`. #205 climb PASS @ `186f7d85` (ontology_plan=9 bind_plan=0 WRONG=0).
- **Climb.** FreeRoute `free+normal` ranked generate retry when generate ran but emitted no SQL (not UNARMED). Same-intent ranking walk past noise ids (not skip-to-weaker intent). Pack-id slot overlay (`_by_category` / `topN` / `categoty`). Typed `/dms/query` forwards `ranked_metric`. Planted refuses stay ABSTAIN. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api` and `--climb --ab` on the same origin. Need measured ontology_plan rise vs 9 + WRONG=0 after deploy. CI green != climb PASS.
- **Not this ticket:** #178 COMPLETE, estate CLEAR, ticket close, greening planted refuses.

## 2026-09-18 - STUDIO-MOBILE-03: TopBar phone clip (#192)

- **Ticket.** Serves [STUDIO-MOBILE-03 #192](https://github.com/Netie-AI/dms/issues/192). Follow-on to #182. Does not close tickets. Not COMPLETE. Not #182 product DONE. Not EPIC-008 COMPLETE.
- **TopBar.** Drop `overflow-x-auto` (it clips the New dropdown). Space takes leftover width (`min-w-[8rem] flex-1`). Compact `netie` title removed so Space/New/Operate fit 390px. New menu `z-50`, right-aligned below `lg`.
- **Sources.** Chat heading `max-lg:pr-32` so the painted Sources chip (about 106px) does not sit on the h1. Chip docks under the 48px bar (`top-12`). Operate drawer and #171 Ask/Sources overlay unchanged.
- **Rebase.** Rebased onto main after #199/#201/#203 and #205/#206. Does not invent product DONE. Live phone walk is Platform/Frontend leftover after merge+redeploy.
- **Not this ticket:** live phone walk PASS, #182/#171 DONE, ticket close.

## 2026-09-18 - GEN-PATH-CLIMB-01: raise ontology_plan coverage (WRONG=0) (#205)

- **Ticket.** Serves [GEN-PATH-CLIMB-01 #205](https://github.com/Netie-AI/dms/issues/205) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp epic COMPLETE. Does not invent 57.69% / 99.95% as AI COMPLETE. Phase A path-prove HOLD already CLEARED thin @ `e1f729a5` (ontology_plan=1).
- **Climb.** Cortex Insights ranking pack ids resolve onto DMS measures (exact / `cq_` strip / same-intent spine alias / >=2 token overlap). Retrieve-typed group/filter/limit overlay so "by category" is not a scalar. Generate `intent_slots` forwarded. Invalid generate SELECT may climb via ranked slots; hostile SQL does not. Isolated gen still must not bind_plan over Insights reached. FreeRoute `free+normal` only. No LIVE_KEY / `:5000` invent.
- **Harness.** CI plants ontology_plan>1. Live leftover is Platform: `python scripts/score_curated.py --prove-path --url https://studio.netie.ai/api`. Need measured ontology_plan>1 + WRONG=0 after deploy. #180 waits on that rise.
- **Not this ticket:** epic COMPLETE, #180 k-scale done, ticket close, estate CLEAR.

## 2026-09-18 - GEN-PATH-ROUTE-02: prove can count ontology_plan>=1 (#203)

- **Ticket.** Serves [GEN-PATH-ROUTE-02 #203](https://github.com/Netie-AI/dms/issues/203) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp Phase A CLEAR / COMPLETE. Does not invent 57.69% as Cortex AI.
- **Root cause (#201 leftover).** Isolated `ask_path=generative` `bind_on_miss` ran whenever Cortex Insights `generate=true` returned 200 REFUSE (FreeRoute unarmed) or 401 (A-0009: Authorization must be `ov_`, not `dms-demo-viewer-key`). `compute_query` treated that as a transport miss, so prove labeled the local keyword bind (`bind_plan=15` / `ontology_plan=0`). Offline `--prove-path` still has no Cortex. Deploy lag vs `a5b6fb1e` may have added to the first Platform stamp; the bind swallow remains after deploy.
- **Fix.** Insights 200/401 JSON is reached — do not bind_plan over it. A-0009 401 omits ranking; `GET /v1/insights/ontology` attaches YAML ranking (no FreeRoute). Top ranked Cortex metric id on the DMS ontology compiles as `ontology_plan`. Insights SELECT SQL still validate-or-abstain. Transport miss only may still bind on isolated gen. Prove timeout default 120s. No LIVE_KEY / `:5000` invent. No second vault.
- **Harness.** `--prove-path` counts `ontology_plan>=1` when the Insights path returns a stamped plan. Offline AB remains QUALIFIED bind. Platform live leftover after deploy.
- **Not this ticket:** Phase A HOLD clear, 57.69% as AI, #180 k-scale, ticket close.

## 2026-09-18 - GEN-PATH-ROUTE-01: Studio/prove generative hits Cortex ontology_plan (#201)

- **Ticket.** Serves [GEN-PATH-ROUTE-01 #201](https://github.com/Netie-AI/dms/issues/201) under EPIC-INSIGHTS-UX #178. Does not close tickets. Does not stamp Phase A CLEAR / COMPLETE. Does not invent 57.69% as Cortex AI.
- **Wire.** Generative compute posts Cortex `POST /v1/insights` `generate=true ask=false` (OV/FreeRoute free+normal inside Cortex) then typed `POST /dms/query`. Insights SELECT SQL is validate-or-abstain then Cortex submit. Envelope `plan_source=ontology_plan`. Isolated gen may still `bind_plan` on miss. No second vault. No LIVE_KEY / `:5000` invent.
- **Harness.** Offline `--prove-path` remains bind_plan (no Cortex). Platform re-runs `--prove-path --url https://studio.netie.ai/api` after deploy. Recipe: `scripts/score_climb.md` GEN-PATH-ROUTE-01.
- **Not this ticket:** live ontology_plan>0 stamp, Phase A HOLD clear, #180 k-scale, ticket close.

## 2026-09-18 - GEN-PATH-PROVE-01: ontology_plan vs bind_plan labels (#199)

- **Ticket.** Serves [GEN-PATH-PROVE-01 #199](https://github.com/Netie-AI/dms/issues/199) under EPIC-INSIGHTS-UX #178 Phase A HOLD. Does not close tickets. Does not stamp COMPLETE. Does not invent 57.69% as an AI-path prove.
- **Telemetry.** `bind_plan` stamps `plan_source=bind_plan`. Cortex `POST /dms/query` stamps `ontology_plan` (or copies engine `mode`/`plan_source`). Generative envelopes copy that field. Missing field is `other` -- harness does not guess from SQL or assumption strings.
- **Harness.** `python scripts/score_curated.py --prove-path` (offline, CI-safe) and `--prove-path --url https://studio.netie.ai/api` (Platform). Per-qid label, count/%, WRONG=0, `Phase A HOLD may clear` YES/NO. Offline `--ab` compute is local `bind_plan`, so it cannot clear HOLD. Live numbers are Platform after merge.
- **Trust.** `GET /v1/trust/summary` forwards `score_gen_path_prove.json` when present. Read-only. No LIVE_KEY invent. `#192`/`#198` untouched.
- **Not this ticket:** live Studio prove PASS, Phase A HOLD clear, epic COMPLETE, ticket close.

## 2026-09-18 - INSIGHTS-HOST-01: consume Cortex GET|POST /v1/insights (#196)

- **Ticket.** Serves [INSIGHTS-HOST-01 #196](https://github.com/Netie-AI/dms/issues/196) under EPIC-INSIGHTS-UX #178 + Platform Track A. Does not close tickets. Not COMPLETE. Not #178 COMPLETE.
- **Wire.** `GET|POST /v1/insights` on the DMS API forwards Cortex #213 (`6f701e93`) using `settings.cortex_api_key` (OV-custodied founder key on prove/studio). Off-contract sibling; cortex-contract stays 1.2.0. Generate fails closed if OpenVault is unreachable. No demo-number fallback.
- **Honesty.** Keys never logged. `live_5000_ci` forced false. Does not invent LIVE_KEY or `:5000` green. Cortex `#197`–`#200` not seated.
- **Not this ticket:** live prove/studio walk PASS, EPIC COMPLETE, second vault, ticket close.

## 2026-09-13 - INSIGHTS-EXPORT-01: Excel from real ask envelope (#188)

- **Ticket.** Serves [INSIGHTS-EXPORT-01 #188](https://github.com/Netie-AI/dms/issues/188) under EPIC-INSIGHTS-UX #178 Phase B. Does not close tickets. Not COMPLETE. Not EPIC-019 / #108 COMPLETE. Not #29 FRTR.
- **Export.** `POST /v1/chat/export.xlsx` serializes an existing ask envelope (gen or validated) to .xlsx via stdlib OOXML. Copies Cover + Values + Rows as received. Refuses without `answer_id` + badge. Does not re-ask Cortex or invent rows.
- **UI.** Download Excel on the answer posts that envelope. Filename `dms_answer_<answer_id>.xlsx` (no clock).
- **Not this ticket:** Power BI / Superset (#189), FRTR Copilot (#29), ticket close, COMPLETE.

## 2026-09-13 - SCORE-CLIENT-01: climb/A/B httpx vs urllib CF1010 (#187)

- **Ticket.** Serves [SCORE-CLIENT-01 #187](https://github.com/Netie-AI/dms/issues/187) under EPIC-INSIGHTS-UX #178. Does not close tickets. Not COMPLETE. Not 99.95%.
- **Transport.** `scripts/score_curated.py --climb` / `--climb --ab` probe `/health` and POST `/v1/chat/ask` via httpx (`score_http`). urllib CF1010s `https://studio.netie.ai`. CF1010 is BLOCKED (named, not IAP) and is not a grant-ABSTAIN. IAP 401/403 still BLOCKED.
- **Not this ticket:** live Studio remeasure, #178 COMPLETE, greening planted refuses, GitHub CI `--climb`, ticket close.

## 2026-09-13 - STUDIO-MOBILE-02: Operate LeftNav drawer + TopBar phone (#182)

- **Ticket.** Serves [STUDIO-MOBILE-02 #182](https://github.com/Netie-AI/dms/issues/182). Follow-on to #171. Does not close tickets. Not COMPLETE. Not EPIC-008 COMPLETE. Not #171 product DONE.
- **Nav.** Below `lg`, LeftNav is a closed drawer overlay (`left-nav-slot` is `max-lg:w-0`). Operate no longer docks `w-52` over chat. Desktop cream rail / graphite column unchanged.
- **TopBar.** Secondary chrome (Spaces, Library, API, role) hides below `lg`. Compact `netie` title. `overflow-x-auto` instead of clip. Short labels from #171 kept.
- **Not this ticket:** live phone walk PASS, #171 DONE, OpenVault user key UI, ticket close.

## 2026-09-13 - GEN-02 founder lock: generate SQL then validate (#180)

- **Ticket.** Serves [GEN-02 #180](https://github.com/Netie-AI/dms/issues/180) / PR #185. Does not close tickets. Not COMPLETE. Not 99.95%.
- **Try.** Isolated gen: retrieve (schema+spine YAML+hybrid_fuse) -> ontology compile -> execute -> validate. `keep_gt` from "above N percent" filters rows after execute; empty is ABSTAIN. Offline `--ab` now runs compiled SQL on the demo lake (not dummy rows).
- **Not.** ML route/train/apply (parked). LangChain/LangGraph. Pack SQL copy (supplier 0.65/0.35 formula stays miss). Planted refuses stay ABSTAIN.
- **Measured (offline `--ab`, this seat):** gen 15/26 answered WRONG=0 (frozen prove live gen remains 1/26 = 3.85 pct). Exact 10/26 WRONG=0.

## 2026-09-13 - GEN-02 YAML retrieve pack + typed lake filters (#180)

- **Ticket.** Serves [GEN-02 #180](https://github.com/Netie-AI/dms/issues/180) / PR #185. Does not close tickets. Not COMPLETE. Not 99.95%.
- **Retrieve.** `packages/executor/dms_executor/ontology_spine.yaml` is the slot-name pack `retrieve_short_context` allowlists (no SQL). Compile stays verified `demo_ontology`. Not a vendor YAML format.
- **Generate SQL.** Isolated gen binds typed lake filters (cold storage, expiry, WH-A, chemicals, below-reorder lots, CCTV) then compile/validate. Above-90 and supplier-rank still miss (no typed slot). Planted refuses stay ABSTAIN.
- **Measured (offline `--ab`, this seat, not Studio):** gen 14/26 answered WRONG=0 (was 9; frozen prove live gen remains 1/26 = 3.85 pct). Exact 10/26 WRONG=0.
- **Must not:** invent live Studio 14/26, pack-expansion-as-strategy, vendor paste, ticket close.

## 2026-09-13 - GEN-02 Distill ladder in harness (ideas only, #180)

- **Ticket.** Serves [GEN-02 #180](https://github.com/Netie-AI/dms/issues/180) / PR #185. Does not close #180 or #178. Not COMPLETE. Not 99.95%.
- **Mapping.** Certified-first then free gen; `demo_ontology` retrieve spine + slot-name YAML `tests/fixtures/curated_ceo/ontology_spine.yaml` (no SQL, not a vendor pack); `hybrid_fuse` + CRAG grades; Cortex `POST /dms/query` + `bind_plan` (no text2sql SDK). No paste from DB-GPT / mybot / n8n / OpenWillow / guaca / rakazo.
- **Try.** Isolated gen retrieve+bind miss is ABSTAIN after the attempt, not silent None. Product path still Cortex-asks on compute miss. Frozen prove A/B @ `a9578348`: exact 38.46 pct / gen 3.85 pct, WRONG=0. Offline `--ab` is a separate measurement.
- **Must not:** invent live Studio coverage, green planted refuses, pack expansion as the climb, GitHub CI `--climb`, ticket close.

## 2026-09-13 - GEN-02 retrieve bind on Cortex compute miss (#180)

- **Ticket.** Serves [GEN-02 #180](https://github.com/Netie-AI/dms/issues/180). Does not close #180 or #178. Not COMPLETE. Not 99.95%.
- **Climb.** Isolated gen @ `a9578348` was 1/26 with WRONG=0: Cortex `POST /dms/query` rarely returns a typed `query_plan`, so the gen lane missed. On compute **miss only** and `ask_path=generative`, bind a typed plan from retrieved ontology, then the same compile → EXPLAIN/grant validate → Cortex submit. Product path still misses into Cortex certified ask (VQ-01 / pack leftovers). Explicit Cortex `unsure` still abstains. Not pack expansion. Offline `--ab` (this seat, not Studio): gen answered **9/26** WRONG=0 (rose vs 1). Live `--climb --ab` is still Platform.
- **Ontology.** `demo_ontology` reads columns on disk (thin reseed vs Cortex lake): no `storage_bin` / shipment `supplier_id` claims the lake does not have. Honest measures `sku_count`, `outbound_kg`, `utilisation_pct`. Bind misses list/which asks and untyped filters (WH-A, cold, expired, CCTV, above-90). Ops spend still grant-abstains.
- **Must not:** invent live Studio coverage, green planted refuses, GitHub CI `--climb`, ticket close, keys in chat.

## 2026-09-13 - SCORE-BIRD-01: bronze batches, leftover trap skip (#184)

- **Ticket.** Serves [SCORE-BIRD-01 #184](https://github.com/Netie-AI/dms/issues/184). Does not close tickets. Not COMPLETE.
- **Grow.** Pack snapshot is not a ceiling. `--live` lists Studio bronze and prints `target=75 measured=N leftover=75-N`. First GO batch stays `gender`.
- **Skip.** Leftover traps whose `needs_table` has landed SKIP (no invented oracle). `trap_75_tables` and demo-pack bleed stay refuse.
- **Not this ticket:** EPIC-020b / #108 COMPLETE, Mini-Dev coverage from a partial batch, ticket close.

## 2026-09-13 - SCORE-BIRD-01: measured live harness on BIRD Space (#184)

- **Ticket.** Serves [SCORE-BIRD-01 #184](https://github.com/Netie-AI/dms/issues/184) under EPIC-020b #173. Does not close #184 or #173. Not COMPLETE.
- **Harness.** `python scripts/score_bird.py --self-check` (CI). `--live` requires `DMS_API_BASE` and A/B's exact-match pack miss vs `POST /v1/chat/ask` (GEN-01 #179 @ `a9578348`). No 127.0.0.1:8090 default. WRONG=0 law. Precision `n/a` when 0 answered.
- **Honesty.** Space `f0da7dd3-58b3-4d15-84a8-a18f2853ed87` source_count=1 data_source `12b6f170` bounded `gender` max_rows=50. Full 75-table Mini-Dev extract is Platform leftover. Runbook: `scripts/score_bird.md`.
- **Not this ticket:** EPIC-020b / #108 COMPLETE, 99.95%, DB-GPT clone, GEN-02 curated climb, live counts from a cloud seat, ticket close.

## 2026-09-13 - GEN-02 live A/B + CRAG validate-or-abstain harness (#180)

- **SoT widen.** Isolated live A/B: `POST /v1/chat/ask` `ask_path=exact|generative|product` (certified-first then free gen). Platform: `python scripts/score_curated.py --climb --ab --url https://studio.netie.ai/api`.
- **CRAG-style.** Harness grades gen envelopes `validated` / `abstain_validate` / `abstain_gate` (execute-validate or abstain). Ideas only; not a DB-GPT/CRAG clone. Doc RAG CRAG stays parked.
- **Baseline.** A/B @ `a9578348` exact answered 10/26, gen 1/26, WRONG=0. Offline `--ab` uses demo ontology retrieve (not pack expand). Frozen product-path @ `91c5cc99` unchanged.
- **Must not:** 99.95%/COMPLETE, greening planted refuses, GitHub CI live ask, ticket close, keys in chat.

## 2026-09-13 - GEN-02 measured live coverage climb harness (#180)

- **Ticket.** Serves [GEN-02 #180](https://github.com/Netie-AI/dms/issues/180) under EPIC-GEN-01 #178 after GEN-01 @ `a9578348`. Does not close tickets. Not COMPLETE. Not 99.95%.
- **Harness.** `python scripts/score_curated.py --climb --url https://studio.netie.ai/api` (or `DMS_API_BASE`). Reports real OK/LAYER/ABSTAIN/WRONG vs frozen baseline @ `91c5cc99` (OK7 LAYER10 ABSTAIN9 WRONG0). `answered_by_path` splits `route=generated` vs exact-match pack. WRONG=0 is FAIL if broken. Unreachable host or IAP 401/403 is BLOCKED, not a fake score. `--climb` has no laptop default.
- **Not this ticket:** pack expansion, greening planted refuses, GitHub CI live ask, EPIC-019 COMPLETE, reopen #108, ticket close, keys in chat.

## 2026-09-13 - GEN-01 semantic retrieve + A/B vs exact-match (#179)

- **Ticket.** Serves [GEN-01 #179](https://github.com/Netie-AI/dms/issues/179) under EPIC-INSIGHTS-UX #178 after SoT widen. Does not close tickets. Not COMPLETE.
- **Retrieve.** Schema `information_schema` SQL-filter + ontology slice + DISTINCT encodings, summarized to short context. Compute gets that blob, not the full catalog. No DB-GPT clone, no extra dep, no keys.
- **A/B.** `python scripts/score_curated.py --ab` scores exact-match pack vs retrieve+bind generative on the same curated_ceo pack. FAIL if either path WRONG>0.
- **Not this ticket:** pack expansion, EPIC-019 COMPLETE, GEN-02 live harness, reopen #108.

## 2026-09-13 - GEN-01 ontology-grounded generative ask (#179)

- **Ticket.** Serves [GEN-01 #179](https://github.com/Netie-AI/dms/issues/179) under EPIC-GEN-01 #178. Does not close #179 or #178. Not COMPLETE.
- **Path.** After VQ/pack/VQ-04 refuse and bronze, a non-exact-match ask may take GEN-01: Cortex `POST /dms/query` (compute) returns a typed ontology plan; `Ontology.compile` emits SQL; hostile/grant/EXPLAIN validate; Cortex submit + ledger. Badge `L2_VALIDATED` or `ABSTAIN`. Missing compute misses into contract ask.
- **Fail-closed.** Unsure compute, vague "just give me" / "worry about", VQ-04 planted paraphrases, compile refuse, ungranted relations, EXPLAIN fail: no execute. OpenVault keys stay in Cortex; empty api_key is not invented.
- **Not this ticket:** EPIC-019 COMPLETE, certified pack expansion, greening planted refuses, GEN-02 live harness, reopen #108, ticket close.

## 2026-09-13 - SQLSRC-PG-01: kind=postgresql on Studio SQLSRC (#172)

- **Ticket.** Serves [SQLSRC-PG-01 #172](https://github.com/Netie-AI/dms/issues/172) under EPIC-020b #173. Does not close #172 or #173. Not COMPLETE.
- **Kind.** `SqlSourceIn`, executor `SourceConfig`, and Studio `SqlSourcePanel` accept `kind=postgresql` next to sqlserver|mysql. Default port 5432. Catalog is ANSI INFORMATION_SCHEMA (database is not a schema). Driver is process `psycopg`, lazy import.
- **Laws.** Extract-only into bronze under the Space. Password is request-only. Receipt/verify unchanged. sqlserver|mysql behavior unchanged. `kind=postgres` stays 422.
- **Not this ticket:** Platform attach of `bird_minidev` into BIRD Space `f0da7dd3-58b3-4d15-84a8-a18f2853ed87`, SCORE-BIRD-01 PASS, reopen EPIC-020 #108 COMPLETE, EPIC-008 COMPLETE, keys in chat.

## 2026-09-13 - VQ-04 harden planted refuse traps after #175 (WRONG2)

- **Ticket.** Serves [VQ-04 #176](https://github.com/Netie-AI/dms/issues/176) under EPIC-019 #38. Does not close #176 or #38. Not COMPLETE.
- **Cause.** Live `score_curated` after PR #175 @ `497d1901` was OK7 LAYER10 ABSTAIN7 WRONG2. The 7 L0-gap LAYER lifts stay. Cortex L1 greened planted refuse: `trap_how_full_synonym` via vocabulary `how full` -> capacity utilisation; `trap_delayed_count` via `route_to_metric` delayed+per+warehouse -> `count_by_destination`. Neither is a `certified_queries.yaml` synonym (delayed golden is TARGET).
- **Fix.** Exact-phrase refuse on those two asks (same `_norm` as pack, not an intent regex). Intercept before `cortex.ask`. Map also fail-closes if Cortex still returns L1 (E9: no engine figures on ABSTAIN). VQ-03 exact certified phrases still pack-hit.
- **Not this ticket:** EPIC-019 / VQ-03 COMPLETE, greening traps for coverage, weakening gates, reopening EPIC-008, ticket close.

## 2026-09-13 - STUDIO-MOBILE-01: composer ink + TopBar phone labels (#171)

- **Composer.** Chat textarea now sets `text` / `placeholder` / `caret` to `--color-ink` so graphite does not paint typed words as transparent UA chrome.
- **TopBar.** Below `lg`: `New`, `Spaces`, `Operate`/`Ask`. At `lg`: `+ New`, `Manage`, `Switch to Operate/Ask`. DB Library from `sm`.
- **Not this ticket:** EPIC-008 COMPLETE, close #171/#8.

## 2026-09-13 - STUDIO-MOBILE-01: live 390px dock cannot zero chat (#171)

- **Live walk.** Frontend Support: 390x844 SOURCES open = 352px flex sibling, main width 0. Collapse works; arriving answer reopens the dock. Header scrollWidth 534.
- **Fix.** AppShell slot is `max-lg:w-0` so the dock is not a 22rem flex sibling below lg. Ask and value-trace do not expand the dock below lg. TopBar short labels (New / Operate / Ask; Manage from sm) to stop <=430 page scroll.
- **Not this ticket:** EPIC-008 COMPLETE, close #171/#8, public `:8090`.

## 2026-09-13 - VQ-03 recover 7 live expect:l0 ABSTAIN gaps (#170)

- **Ticket.** Serves [VQ-03 #170](https://github.com/Netie-AI/dms/issues/170) under EPIC-019 #38. Does not close #170 or #38. Not COMPLETE.
- **Pack.** Exact-match the 7 measured gaps onto Cortex `certified_queries.yaml` SQL and Cortex-submit (F83). Layer is `L1_GOVERNED_METRIC`. `how full is each warehouse` is not a synonym.
- **Thin seed.** SCHEMA_VERSION 4 adds `location_code`, `is_cold_storage`, `cctv_camera_id`, `expiry_date` so pack SQL can execute in tests. Does not overwrite the prove Cortex lake.
- **Platform recycle.** If prove Cortex lake lacks those columns, submit misses and the qid stays ABSTAIN. Recycle Cortex with the dms pack lake. Do not invent PASS.
- **Not this ticket:** EPIC-008 COMPLETE, EPIC-019 COMPLETE, public `:8090`, lake / `LIVE_KEY_ID`, greening planted traps, ticket close.

## 2026-09-13 - STUDIO-MOBILE-01: Sources drawer below lg (#171)

- **Ticket.** Serves [STUDIO-MOBILE-01 #171](https://github.com/Netie-AI/dms/issues/171). Parent is EPIC-008 residual polish, not a reopen of COMPLETE. Does not close #171 or #8.
- **Chat.** Real covering path was `SourcePanel` as a `shrink-0 w-[22rem]` flex sibling, default open. Below `lg` it is now a drawer, closed by default, with an explicit Sources control. After ask it does not auto-open on phone-width. Desktop `lg` dock unchanged.
- **Studio.** Files + SQLSRC stay on `lg:grid-cols-[22rem_1fr]`. Below `lg` they start collapsed behind a Sources control so preview / certified ask is reachable.
- **Not this ticket:** EPIC-008 COMPLETE, public `:8090`, OpenVault user key UI, LeftNav rewrite, ticket close.

## 2026-09-13 - curated_ceo pack 14 -> 26 (SCORE-PACK-01 #168)

- **Ticket.** Serves [SCORE-PACK-01 #168](https://github.com/Netie-AI/dms/issues/168). Not parented under EPIC-008 (#8). Does not close #168 or #8. Not COMPLETE.
- **Pack.** `tests/fixtures/curated_ceo/questions.yaml` is 26 cases. New L0
  expects are Cortex `packs/dms/semantic/certified_queries.yaml` only
  (cold storage, capacity>90, expired, chemicals, supplier rank, CCTV WH-A).
- **Refuse.** Alerts ungranted, high-risk pending (suppliers+shipments split
  across Spaces), Ops supplier rank, delayed-count TARGET, stock-by-bin, and
  "how full is each warehouse" (paraphrase, no certified synonym). Green on those
  is WRONG. Existing traps stay fail-closed.
- **Oracles.** `tests/fixtures/curated_ceo/oracles.yaml` holds the Cortex SQL.
  `score_curated --self-check` fails any expect:l0 without SQL. 403/409 grant
  refusal scores as ABSTAIN, not transport WRONG.
- **Not this ticket:** EPIC-008 COMPLETE, EPIC-019 VQ repo, live :8090, lake /
  `LIVE_KEY_ID`, dual-write of another pack, ticket close.

## 2026-09-13 - Library parallel list: one DuckDB attach per file

- **Cause.** Push CI on `b5f02be` (run 34750069692) failed `test_parallel_library_lists_same_file`. DuckDB 1.5 unique-file-handle refuses a second RW attach of the same file (`browse.duckdb` -> alias `browse`). `ensure_demo_warehouse` probed schema with another `connect()`, caught the BinderException as "schema missing", then connected again to reseed.
- **Fix.** Per-file attach lock. `connect_file` / `connect_readonly` hold one live RW handle until `close()`. Seeded fast path does not probe via a second connect. Library `/tree` lists serialize instead of 500.
- **Not this ticket.** P-DMS-34 (ingest overlapping ask), lake / `LIVE_KEY_ID`, public `:8090`, ticket close.

## 2026-09-13 - DEMO-HOST-02: measured host-online smoke (#164)

- **Cause.** Host-online COMPLETE needs a walked path through the Platform tunnel, not a `verify_demo_live.py` re-run and not a cloud seat pretending it can see prove `127.0.0.1:8090`.
- **Smoke.** `scripts/smoke_studio_host_online.py` + `scripts/smoke_studio_iap.md`. Fail closed: `STUDIO_ORIGIN` / `DMS_API_BASE` / `LOCAL_TUNNEL_PORT` have no laptop default. `0.0.0.0` refused. Unset loopback is BLOCKED (`error.type=env.unset`, owner=Platform/tunnel).
- **Honesty.** Temp CF hostname **ROTATE RISK** until founder GO durable `TUNNEL_TOKEN`. DMS `:8090` stays loopback. Cursor cloud is not the VPC certifying seat. Ask/upload BLOCKED prints `error.type` -- never invent PASS. Does not claim EPIC-008 COMPLETE.
- **Not this ticket:** public `:8090`, lake / `LIVE_KEY_ID`, standing the tunnel, weakening `verify_demo_live` 31/31.

## 2026-09-13 - DEMO-HOST-01: pin temp CF Studio hostname (#163)

- **Studio URL.** Platform quick tunnel (Platform/DevOps own it): `https://occurred-guest-guaranteed-practitioners.trycloudflare.com`. May rotate until a durable `TUNNEL_TOKEN`.
- **Smoke.** `GET /` and `/api/health` 200; health `database.backend=postgres`, `persistent=true`. DMS `:8090` stays loopback-only -- no public open.
- **Not this ticket:** EPIC-008 COMPLETE, DEMO-HOST-02 measured walk, standing the tunnel from dms.

## 2026-09-13 - DEMO-HOST-01: prove IAP/CF walk in the runbook (#163)

- **Cause.** `docs/DEMO_RUNBOOK.md` only listed laptop `127.0.0.1:3000` / `Start-DMS.bat`. Prove host-harden is UP (Platform: systemd, Spaces postgres, IAP to loopback `:8090`) with no founder/buyer walk that says open Studio via IAP/CF, point or upload, ask, see the envelope -- without a public `:8090`.
- **Docs.** Section **2.1 Prove host-online (IAP/CF)**: ownership table, tunnel start cites Platform (EPIC-008 #8 GO; recipe is not in this repo), `{STUDIO_URL}/studio`, 2-min walk (SQLSRC-09 form or file upload -> ask -> envelope). DR-0004 Option A restated. `:8090` stays `127.0.0.1`; no `0.0.0.0/0`.
- **UI.** Re-derived `StudioPage` / `SqlSourcePanel` / `apps/ui/src/lib/api.ts`: same-origin `/api` (Vite `VITE_API_TARGET` -> host `127.0.0.1:8090`). No Studio copy claimed localhost-only; no bind-address change.
- **Not this ticket:** stand the tunnel, public `:8090`, lake / `LIVE_KEY_ID` / OV e2-micro, EPIC-008 COMPLETE, DEMO-HOST-02 smoke, reopen ENV-E4 / CSV-01 / INGEST-SYNC.

## 2026-09-10 - F32 skip demo-lake SQL; pack leftover asks (EPIC-020)

- **Cause.** Lake is rich after hard restart. The 7 `verify_demo_live` ABSTAINs
  were E9-02/F32 on `cq_spend_by_country` / stock-by-category: Cortex matched
  and returned rows; DMS demoted a lake ranking as a Sales vs Wide_Fill scope
  conflict. Column-card `container_member` labels and bronze sheet-sibling
  shape were the false-positive inputs. F32 runs before E12, so the scalar
  total-spend leftover looked the same when the parent never stored a turn.
- **Envelope.** Derived F32 skips SQL that only cites `DEMO_TABLES` or
  Cortex `warehouse_<table>` aliases (not `bronze.*`). Quoted
  `"warehouse"."inventory"` stays a lake join (do not split on quote
  characters). Sheet-sibling fallback is bronze ingest labels. Column
  cards are not sheets. `warehouse_*` grants are not workbook sheets.
  A competing set that is only those lake aliases does not demote -- the
  live leftover sentence named warehouse_inventory / warehouse_locations /
  warehouse_suppliers / warehouse_transactions. Pack accepts Cortex
  `warehouse_<table>` grant aliases. Wide_Fill SQL and Summary/Detail
  workbook shape still demote. Explicit Sales vs Wide_Fill plants unchanged.
- **Pack.** Exact-match `spend_by_country`, `stock_value_by_category`,
  `total_spend` via Cortex submit + ledger (F83, no local DuckDB fallback).
  Warehouse Ops is not granted `suppliers`, so spend misses there. Stock
  answers in both Spaces.
- **Follow-up.** Closed list: `average of them`, `add N`. Arithmetic in
  `packages/executor`. Honest ABSTAIN if the prior turn has no numbers.
- **Warehouse.** SCHEMA_VERSION 3 thin seed includes `suppliers.country` /
  `inventory.category`. `ensure_demo_warehouse` always reseeds the DMS
  local file on first process call. Do not keep a rich lake on that path.
  Founder rich file is Cortex `/var/cortex/data/dms_demo.duckdb`. Do not
  point `DMS_WAREHOUSE_DB` at it. Pack does not probe local columns.
- **Not this ticket:** #116 live certify, EPIC-020 COMPLETE, invent COMPLETE.

## 2026-09-06 - Studio point-UI for SQL Server/MySQL (SQLSRC-09, #158)

- **Form.** Studio offers SQL Server / MySQL connection fields the route already
  accepts and POSTs `/v1/studio/sources/sql`. The API still owns `compliance_gate`.
- **Receipt.** 200 renders tables pulled, `extracted_at`, per-item `truncated`,
  and #156/#157 per-link cardinality / violations in steward words. A failed
  link is named; extract success is still shown.
- **Password.** Uncontrolled field, cleared after the request. Error copy
  redacts the just-submitted secret. Not stored.
- **R-0007.** vitest goes red if the submit handler does not call
  `POST /api/v1/studio/sources/sql`.
- **Not this ticket:** ask/chat ontology wiring, #116 live certify,
  EPIC-020 COMPLETE, OpenVault connection profiles, password storage.

## 2026-09-06 - verify() refuses orphans a max_rows cap invents (SQLSRC-07, #157)

- **`fk_intact` is now a verify() claim.** Every non-NULL child key must exist
  in the parent. Orphan row count and distinct orphan key count go on the
  violation; the link stays unverified so compile() refuses to join through it.
  NULL child keys stay optional FKs - LEFT JOIN is not reverted.
- **A cap and a dirty source produce different messages, same refusal.**
  `truncated` is copied from `SourcePull` onto `manifest_entry` and into
  `from_manifest`. The ontology does not read the bronze registry. A capped
  parent names `max_rows` and the parent table; a dirty source says the source
  is dirty.
- **The customer artifact is the sql_source receipt.** `verify_source_links`
  already ran on `POST /v1/studio/sources/sql` (#156); it now carries
  `fk_intact` when the extract invented orphans. The extract still lands.
- **R-0007.** `scripts/repro_capped_parent_orphans.py` exits 0. Deleting the
  claim turns the new tests red. A capped parent with no orphans is still
  many-to-one (R-0005).
- **Not this ticket:** SQLSRC-09 #158. #116 live verify. Chat/ask consulting
  the ontology. EPIC-020 COMPLETE.

## 2026-09-06 - the declared join is measured against the landed rows (SQLSRC-08, #156)

- **The semantic layer moved into `dms_executor`.** It lived in `scripts/`,
  which `packages/` cannot import, so `verify()` - the function EPIC-020
  acceptance clause 2 promises will "refuse, naming the link, any link the data
  violates" - was reachable only from bench scripts and had never run against a
  customer extract. It also calls `duckdb.execute`, which hard rule 7 permits
  only inside `packages/executor`. `scripts/ontology.py` stays as the CLI entry.
  `ROOT` moved from `parents[1]` to `parents[3]`, which is the one thing a move
  like this breaks silently.
- **`POST /v1/studio/sources/sql` now measures and reports.** The connector had
  been building `manifest_entry` - the exact shape `from_manifest` consumes,
  documented as such in its own docstring - putting it in the receipt, and
  dropping it. The seam was wired at one end. `verify_source_links` builds the
  ontology over the landed bronze relations and puts the measured cardinality of
  every declared link on the receipt, by name.
- **A doubtful join does not fail an extract.** A link that cannot be measured is
  reported unverified, the same outcome as one measured and found broken: the
  compiler refuses to join through either. The rows landed and their provenance
  is real.
- **A source declaring no foreign keys reports `measured: false`, not
  `verified: true`.** An empty claim set answered with a green result is R-0011's
  silent fallback, and it is the shape a steward reads as "the joins are safe".
- Gates are on the receipt, not the connector's return value (R-0001), and were
  shown able to fail first (R-0007): replacing the call with a hardcoded clean
  bill turns exactly the two new tests red. The bench corpus is unchanged - 896
  cases over 494 shapes, 811 answerable, precision 100.00 pct, 0 wrong (R-0005).
- **Still open, and stated rather than implied:** `verify()` has no
  referential-integrity claim at all, so the orphans a `max_rows` cap invents are
  still unrefused (#157, F-0046). EPIC-020 may not report COMPLETE until it lands.

## 2026-09-05 - EPIC-025: gold promote proves the ledger entry, not the claim

- **Gate.** `run_promote` no longer trusts `GoldMetricDef.is_signed`. A gold
  pipeline calls Cortex `POST /v1/contract/ledger/verify` (the contract 1.2.0
  read-back; there is no get-entry on this pin) before it materialises. Missing
  verify, a broken chain, or an unreachable Cortex refuses the promote and
  treats the metric as unsigned. Construction-time verify in `sign_gold_metric`
  stays; it is not this gate.
- **Invariant.** `tests/invariants/test_actor_trust_boundary.py` now scans every
  route request body, every ledger-append `actor=`, and every `GoldMetricDef`
  built in `apps/api`. No request field or header may name the ledger actor or
  an attestation. Guard-the-guard tests fail if those scans go empty (R-0007).
- Re-uses existing `verify_ledger` / `/v1/audit/ledger/verify`. No local hash
  chain, no C2 allowlist change, no CortexOS import.

## 2026-09-05 - MCP-01 tools wrap existing HTTP (EPIC-014, flag off)

- **MCP-01 (#20).** GET /v1/mcp/tools and POST /v1/mcp/call expose ask,
  preview, and list_metrics by calling the same handlers as
  POST /v1/chat/ask, warehouse preview, and GET /v1/ontology/metrics.
- **Flag.** DMS_MCP=0 by default: the router is not mounted. Swap: IDE MCP
  client. No new serving engine, no CortexOS import, no cortex-contract bump
  (McpCallIn name+arguments already exists).
- **Gate.** POST /v1/mcp/call calls compliance_gate; preview still refuses
  ungranted tables. Tests assert badge/values/rows match the HTTP path.

## 2026-09-05 - Verified-query L0 requires Cortex submit + ledger (F83 / EPIC-019)

- **Hole.** Studio-registered hits executed SQL in local DuckDB and stamped
  L0_CERTIFIED with cortex.asks == []. Engine certification was forged.
- **Fix.** A Space hit still skips the CCA cascade (steward already decided),
  then live_ask submits the stored SQL through existing Cortex submit_sql
  and appends ask.verified_query to the Cortex ledger. L0 is minted only
  when submit returns SQL output and the ledger returns a real hash distinct
  from entry_id. Missing submit/ledger does not fall back to local execute.
- **Tests.** FakeCortex: in-space L0 asserts sql submit + ledger; bind-only
  submit and hash==entry_id fall through to ask. No product regex for F32.
  dms#38 residual. Live Cortex still required to close the epic.

## 2026-09-05 - Constraint Cascade Ask binds ambiguous filters before L0 (EPIC-CCA)

- **Binder.** One matching rule for every cascade stage
  (`dms_executor/cca/binder.py`). A pack proposes canonical members and their
  spellings; a granted column's distinct landed values decide which exist.
  Matching is exact on a normalised form, never substring, so `MY` binds to
  Malaysia and `Crop Insurance Services` does not bind to agriculture. Members
  the data lacks are disclosed; values that match nothing come back as
  `unmatched_sample` for a steward to add on purpose.
- **Stages.** Sense lease/buy/housing-rent (CCA-02 #134), asset class
  commercial/residential (CCA-03 #135), the eleven Southeast Asian states with
  ISO-2/ISO-3 and alternate spellings (CCA-04 #136), and a 31-member industry
  segment taxonomy reaching plantations, crops, livestock, aquaculture and
  forestry (CCA-08).
- **Orchestrator.** The cascade runs on the ask path before L0 (CCA-05 #137).
  A stage that does not certify stops it: the ask returns ABSTAIN naming the
  missing binding and the engine is never asked. A certified prefix rides along
  on the answer with its coverage sentences in `assumptions`. `grain`,
  `ontology` and `sql` stay absent from the trace rather than claiming a
  certification the cascade did not earn.
- **Surface.** Audit paints CERTIFIED / ABSTAIN / REFUSE per stage with the
  candidate, binding, evidence and blocking reason (CCA-07 #139). An empty
  trace renders "no cascade ran", never an all-clear.
- **Guards against the opposite failure.** A question-side lexicon is now
  separate from the value-side pack: "capacity of warehouse A" abstained
  because a warehouse is both a commercial property type and this product's
  word for a location. Seven of the product's own questions are held to no
  engagement by test. Steward-registered verified queries run before the
  cascade and are not gated.
- **The ask-path hook ships OFF (`DMS_CCA_CASCADE=0`).** A second independent
  run measured the engagement rule in both directions against this product's
  own vocabulary: 46 of 106 ordinary questions engaged the cascade and then
  abstained, refusing answers the product gives today, and 35 of 37 asks that
  plainly name a filter were not recognised, so the stage recorded
  "(no recognised term)" as CERTIFIED and the trace went green over an
  unconstrained filter. Binding a term to landed values is solved; deciding
  from free text whether a question carries a filter is not, and a control that
  refuses 43 pct of ordinary work while silently passing 95 pct of the work it
  exists for makes the product worse in both directions. Everything is built,
  tested and reviewable behind the flag.
- **Polarity fails closed, in both directions.** Any polarity cue anywhere in a
  question stops a stage certifying. There is no carve-out for a result that
  already reads as an exclusion: the eval gate caught that exemption at once,
  because "excluding tax, commercial property revenue" derives
  exclude(Commercial) from a cue belonging to tax. Before this, "residential is
  excluded" certified `IN ('RES')` and "all of SEA other than Singapore"
  certified `country IN ('SG')` - confident answers to the opposite question.
- **Boundary fix.** The cascade read `tables or grantable_tables(...)` where
  `tables` is the request body's `grounded_tables`, unvalidated. The grant check
  caught it on the answering path, but a blocked cascade returns 200 before that
  check and its evidence carries up to twelve distinct values per scanned
  column. The grant now decides what may be opened; the request may narrow it
  and may never widen it, and `grounded_tables` on the envelope reports what was
  actually read.
- **Claim, narrowed after an independent run (R-0003).** The cascade certifies
  that an encoding exists and how the column spells it. It does **not** check
  that the executed query used that spelling, because DMS passes the question
  to Cortex unmodified. So the delivered guarantee is "abstains on a missing
  encoding, and discloses the landed spellings", not "never a confident wrong
  filter". Closing the rest is new work in its own ticket, not a widening of
  this epic. See `docs/subagents_findings/2026-09-05_cca-certifies-spelling-not-sql.md`.
- **Seven defects that run found, all fixed.** A `market` column of US city
  codes certified Laos out of `LA`; negation read backward only and inverted
  "residential excluded, commercial included"; a named-country exclusion was
  dropped and then contradicted; two granted columns produced a predicate
  naming one and listing both; "Not present in this data" was said of a
  spelling the pack merely did not know; a stage with no recognised term
  claimed the ask made no such constraint; and 25 of 36 ordinary domain
  questions engaged the cascade and then abstained. The last one is structural:
  `cca/intent.py` decides per alias whether a term names a filter anywhere or
  only next to a cue, one rule for all four stages.
- **RSF-02 (#140).** Typed research/segment/classify/filter artifact schema in
  `dms_core`, beside the CCA schemas, carrying `chosen_option` and a route
  decision trace. DMS half only; the Cortex consumer types are not in this repo
  and acceptance 3 stays open.

## 2026-09-04 - Studio register of Space-scoped verified Q→SQL (VQ-02)

- **Store.** Steward-certified question→SQL pairs persist in DuckDB
  `main._verified_queries`, keyed by Space. Not a global pack YAML rewrite.
  Hostile SQL and tables outside the Space grant are refused at register.
- **Ask.** `POST /v1/chat/ask` in that Space hits the asset as `L0_CERTIFIED`
  with executed rows. A foreign Space does not inherit the SQL. Cortex pack
  match (VQ-01) is unchanged.
- **Studio.** Register control on the Studio page for the active Space.
  `POST /v1/studio/verified-queries` calls `compliance_gate` before write.
  dms#40.

## 2026-09-03 - Promote receipts persist and are readable (EPIC-024 ticket 1)

- **Store.** Each silver/gold promote writes `main._promote_receipts` on the
  same DuckDB connection as the target (transaction: both commit or the run
  fails). Full `to_dict()` as JSON; `recorded_at` minted in Python UTC. Rejected
  homes: Postgres `dms` (Library must work without `DATABASE_URL`) and a JSON
  file (no transaction against the lake).
- **Read.** `GET /v1/pipelines/receipts?target=` is gated
  (`pipeline.receipts`, `enforce(mutation=False)`). `recorded` vs
  `no_receipt_yet` (never zeros, never a bare 404). Writer-held lake is
  `lake_busy` 503. Scope is named; targets still have no grant model.
- **Honest gap.** Promotes from before this merge were never stored; they
  answer `no_receipt_yet`. Nothing is rendered — tickets 2-4 own the UI.
  dms#113.

## 2026-09-03 - SQL source freshness is one watermark (EPIC-020 ticket 5)

- **One clock.** `extracted_at` is minted in Python at pull time and stored as a
  VARCHAR on the ingest registry (widened, not a sidecar). Receipt, bronze
  preview, Library tree node, and ask `sources[]` show that same string.
- **File vs SQL.** `source_kind` is `sql` when the registry filename is a
  `sqlserver://` or `mysql://` source, else `file`. Library copy says extracted
  vs uploaded. A table with no registry row shows `extracted_at: null`.

## 2026-09-03 - Studio SQL source extract (EPIC-020 ticket 4)

- **`POST /v1/studio/sources/sql`.** Steward posts connection details; F5 runs first
  (`studio.sql_source`, config actor). Rows land in bronze through the existing
  extract-only connector. The receipt names `source`, landed tables, `skipped`,
  and declared key counts - never the password, never `asdict` of the extract.
- **422 cannot echo secrets.** App-level `RequestValidationError` handler drops
  `input` and `ctx`. Three probes (over-long password, list body, int password)
  no longer leak `p;w}d`.

## 2026-09-03 - Studio ingest names the configured actor

- **DR-0004 Option A.** `POST /v1/studio/ingest` (and the other Studio hops)
  now pass `settings.dms_actor_user_id` into F5. They used to send `actor=None`,
  so Cortex recorded the literal default `"user"`. Identity still never comes
  from a request header.
- **F5 key.** `compliance_gate` forwards `X-API-Key` from `CortexClient.api_key`
  when one is set, and still sends none when it is not (fail closed, not spoof).
  Lifespan constructs the client with `settings.cortex_api_key`.

## 2026-09-03 - xlsx-orch paths stay inside the warehouse tree

- **Read-side allowlist.** `POST /v1/studio/xlsx-orch/{crosscheck,extract,golden}`
  used to open any caller-supplied absolute path. They now go through
  `resolve_allowlisted_file` (same roots as REVEAL-01: warehouse parent +
  `DMS_REVEAL_ROOTS`). Outside paths return `path_not_allowlisted` without a
  read. Mutation: the three new tests go red if the guard is skipped.
- **Write-side.** `artifact_dir` no longer keeps `.` in space/pack ids, so
  `space_id=..` cannot walk out of `space_docs`. Store/load also refuse a dest
  that does not resolve under the root.

## 2026-09-03 - Trust ask-path + Share fallback + viz CSV lock

- **Live reconfirm.** Hostile `score_answers` after API restart: precision
  100.00 pct (10/10), coverage 71.43 pct (10/14), 0 WRONG. Curated same
  10/14. Trust `/v1/trust/summary` attaches both packs and keeps Cortex
  `claim.supported` false (eval 404). Cream Ask still has Trust; Operate
  keeps Studio.
- **Share.** `copyText` falls back to `execCommand` when Clipboard API is
  denied. Spaces shows Copied / Copy failed per Space.
- **Viz bakeoff.** Envelope locked to certified sales01 CSV (Electronics /
  Home / Sports). Pointer channel fails closed if that CSV drifts.

## 2026-09-03 - hostile coverage 71 pct + grouped accuracy-check

- **Hostile two waves.** Named-sheet bronze intercept now does exact filters
  (`SKU-BETA` / `Kuala Lumpur` L0; `BETA` / `KL` hard-rule-12 abstain) and
  `TRY_CAST` so VARCHAR ingest still sums. Live Finance pack: wave 71.43 pct
  (10/14) then 64.29 pct (9/14 under lock), serial confirm 71.43 pct.
  Precision-on-answered 100.00 pct, 0 WRONG. RAG / F32 / encoding traps stay
  abstain. Do not start EPIC-022 while EPIC-017 is open.
- **CEO Check accuracy.** Grouped spend no longer treats the first country as
  a grand total. Browser: Match, 4 grouped values = row sum.
- **Trust.** Filters must use stored encoding (SKU-BETA, not BETA).

## 2026-09-03 - EPIC-016 DMS pack cross-check / extract / golden

- **#30 DMS half.** `POST /v1/studio/xlsx-orch/crosscheck` consumes the AirGPT
  D04 pack, schema-checks the source xlsx (OnTime + cost, refuse Summary
  theater), strengthens the pack, returns `awaiting_pointer_receipt`. Does not
  paste into Excel Copilot.
- **#31 DMS half.** `POST /v1/studio/xlsx-orch/extract` stores a Pointer-posted
  result xlsx byte-faithful under `space_docs/`. No path -> named
  `awaiting_pointer_receipt`. MCP/openpyxl producer refused.
- **#32 gate.** `POST /v1/studio/xlsx-orch/golden` asserts avg ~300.27 and
  ~184005/200000 on Analysis/Export, and fails when Export row count disagrees
  (theater trap). Live Copilot workbook still owed by Pointer.
- **Gate:** `tests/test_xlsx_orch.py` (11 passed). Pointer paste -> P-DMS-36.

## 2026-09-03 - bronze sync + Constructor Space routing

- **Hostile live after serving sync.** Cortex was down; `sync_bronze_to_serving.py`
  copied bronze (including hostile sheets) into `E:\Cortex\data\dms_demo.duckdb`.
  `score_answers --space Finance`: precision-on-answered 100.00 pct (6/6),
  coverage 54.55 pct (6/11), 0 WRONG. Five abstains are the traps (RAG, BETA,
  KL, F32 categoty, blank-band ungrantable). Added `sales01_widefill_top3`.
- **Constructor `--ask` routes by grant.** Shipments ask Warehouse Ops, alerts
  stay ungranted. Live: 5/5 grantable objects L0. Does not compile ontology.py.
- **Curated CEO pack.** 10/14 L0 including Ops shipment cost; 4 traps abstain;
  0 WRONG. Trust blurb: suggested asks are the walkthrough; a green typo is a fail.

## 2026-08-28 - F73 three accuracy/surface/delivery agents

- **Genie walkthrough analog.** `scripts/score_curated.py --live`: 9/13 L0
  certified hits, 4 traps abstain, precision-on-answered 100.00 pct, 0 WRONG.
  Constructor `--ask` maps catalog objects to those questions (4/6 L0;
  shipments + alerts abstain). Excel last-mile: `.tmp/curated_spend.xlsx`
  BarClustered matches Finance spend envelope (Malaysia longest).
- **Ask-mode dead links.** Cream Chat no longer points at Studio/Ontology/Audit;
  `ceoSafeHref` sends the CEO to Library or Trust.
- **Constructor ingest plan.** Catalog HTTP -> table list CSV
  (`bronze.constructor_objects`, 6 objects). `--ingest` posts to Studio.
  Does not import or compile `scripts/ontology.py`. Foundry dumps refused.
  Serving sync still locked while Cortex holds DuckDB.
- **CEO Library ground.** Ask mode has no Studio. Library preview now has
  **Ask about this table** (same Chat state as Studio). Cream hides Studio
  ingest links. Empty-state asks include live-curated spend-by-country.
- **Grounded Excel scope.** `live_ask` prefixes `Using only <bronze table>:`
  because contract AskRequest has no tables field. Manifest still refuses
  `FROM transactions`. Hostile score now grounds each workbook; 403
  `grounding_not_grantable` scores as abstain, not WRONG.
- **E12 over-abstain.** `total spend by country` is a grouped ask. `_PER_GROUP_ASK`
  now includes `by <token>` so E12 does not demote certified `GROUP BY` queries
  that match the question. Live: Finance spend `L0_CERTIFIED` 4 rows; Ops still
  abstains (`suppliers` not in manifest). Stock-by-category answers in both
  Spaces. `pytest` mapping/live/envelope/space-boundary: 66 passed.
- **Hostile live.** After uvicorn restart (stale process had no xlsx demote):
  `score_answers` PASS 0 WRONG, coverage 0/11. BETA `.xlsx` ask abstains instead
  of shipping 80M demo outbound revenue.
- **F73.** Founder `/goal` + `/create-subagent` routed to existing Wave 7
  (017/018/019), EPIC-016 last-mile, EPIC-003 mock honesty. No new epic.
  Project agents: `.cursor/agents/dms-accuracy.md`, `dms-surface.md`,
  `dms-delivery.md`.
- **F40 repro honesty.** `scripts/repro_refused_badge.py` LINK 2 now uses
  `map_ask_response_to_envelope` (the ask path). The old P0 used
  `build_answer_envelope` with no route and inverted abstain logic.
- **Product modes.** Cream = Ask (CEO nav: Chat, Spaces, Library, Trust;
  Claude-white). Graphite = Operate (full appliance). Dead search and
  `aminah@` stub removed. CEO empty-state asks include a typo trap.
- **Constructor source.** `scripts/constructor_source.py` stages GET
  `/cortex/constructor/ontology` (fixture when Cortex is down). Foundry
  CLI dumps refused. Does not import CortexOS or compile `ontology.py`.
- **Browser.** Ask mode: CEO nav (C/Sp/L/T) + "Ask your company's data".
  Operate mode: Studio/Ontology/Amend/Audit/Runs + role switcher.
- **Excel last mile.** `.tmp/viz_envelope.xlsx` BarClustered `Top3` from
  Sales oracle Electronics=1545366.4 / Home=1199018.49 / Misc=380948.33.

## 2026-08-28 - Playwright chrome/chat e2e

- **#102.** Chrome, Chat, Spaces/Studio/Amend smoke against a local demo
  stack (API `:8090` `DMS_ASK_MODE=demo` + UI `:3000`). 10/10 in this VM.
  Product abort/gate copy already landed in #99; this is the suite only.

## 2026-08-28 - E12 scalar ask vs ranking

- **E12 / ANS-02.** Live ask "What is total inventory quantity?" returned a
  10-row category ranking under `L2_VALIDATED` (stored query skill). Inverse of
  E10: a one-number ask with `GROUP BY` and 2+ rows demotes. A true one-row
  SUM stays certified (R-0005). Folded from #101 without its venv/tmp junk.
  HTTP `POST /v1/chat/ask` asserted. `INVARIANT-CHANGE` in envelope tests.

## 2026-08-27 - vendor Cortex OpenAPI 1.2.0 pin

- Copied `contract/openapi-1.2.0.json` + `.sha256` from Cortex origin/main
  via `scripts/sync_contract.py`. DMS does not author the spec. Pin
  `08efc36d84f976e1255ae33c4f19e563f50d52835833fab53cdb1837258bdb1b`.
  Pruned generation surface is unchanged (same 6 paths / 20 schemas), so
  `cortex_client.generated` was not regenerated.
- **#59 FF-03.** Cortex `SqlGateAbstain.__str__` on origin/main interpolates
  `violations` into the abstain reason (`L2 generation failed validation
  gate: {exc}`). DMS tests never asserted the old bare "exhausted retries"
  string; no test update required.

## 2026-08-26 - E9-02 ungrounded Wide_Fill + health abort

- **E9-02.** An ungrounded ask used DEMO_TABLES as `grounded_tables`, so F32
  demote never saw Sales vs Wide_Fill and a green ranking could ship. Executed
  SQL that names `stem_Sales` / `stem_Wide_Fill` now infers the sibling pair.
  Bare `FROM sales` is not a workbook pair. HTTP `POST /v1/chat/ask` asserts
  badge/text/rows without a client `grounded_tables` plant (rule 10/10a).
  `INVARIANT-CHANGE` in envelope tests. EPIC-018 stays queued.
- **UI health poll.** React StrictMode aborted the first `/api/health` fetch
  and the catch painted API offline over a live stack. Abort is not down.
  `gate_unavailable` copy names starting Cortex; mutations still fail closed.

## 2026-08-22 - FF-02 polarity guard (E11)

- **#57 FF-02.** A governed metric answered "warehouses that are not cold
  storage" with `SELECT COUNT(*) ... WHERE is_cold_storage = TRUE` (4 vs
  oracle 102,986) under `L1_GOVERNED_METRIC`. Ask and answer were both
  scalar, so E10 did not fire. Envelope now demotes when a closed-list
  negation (`not`, `non-`, `excluding`, `other than`) overlaps a filter
  that asserts the positive. Same class as E10: Cortex still matches;
  DMS refuses the governed badge. Positive "How many cold storage
  locations do we have?" still returns 4 under L1 (R-0005).
  `INVARIANT-CHANGE` in envelope tests.

## 2026-08-22 - S4 warehouse identity

- **Two DuckDB files were the remaining S4 gap** (TAS-DMS §6, measured
  2026-08-02). Studio ingest writes `DMS_WAREHOUSE_DB` (`data/dms_demo.duckdb`).
  Cortex answers from `CORTEX_HOME/data/dms_demo.duckdb`. An uploaded sheet was
  unreachable from `POST /v1/chat/ask` — a silent miss. dms#4/#5 (receipt
  honesty, grounding) stay closed; this is the warehouse-identity leftover.
- **Fix is an explicit bronze copy, not one file.** Demo seed uses
  `txn_type='outbound'`; the engine file uses `'OUT'`. Pointing ingest at the
  engine warehouse reseeds and drops its extra tables. `sync_bronze_to_serving`
  copies bronze user tables only.
- **Regression:** `tests/test_warehouse_identity.py` fails if an xlsx lands in
  ingest and serving cannot see it; `--check` exits 1 on that diverge.
- **Demo step:** `python scripts/sync_bronze_to_serving.py` (Start-DMSStack
  runs it before Cortex starts, while the serving file is unlocked).

## 2026-08-22 - extract-lab follow-up (pyarrow, migrate, AW_IMAGE)

- **pyarrow** is a declared runtime dep. `scripts/load_adventureworks.py --extract`
  writes Parquet via `pandas.DataFrame.to_parquet` and died mid-run when the
  extra was missing.
- **alembic upgrade head** runs on postgres bootstrap: API image entrypoint,
  API lifespan (already did), and `Start-DMSStack.ps1` after host-bound
  postgres is up. already-at-head is success. Fresh compose-postgres then has
  `dms.spaces` without a manual migrate.
- **AW_IMAGE** defaults to `mcr.microsoft.com/mssql/server:2025-latest`. A 2022
  tag cannot restore the shipped AdventureWorks*2025 backups (version 998).
  Script help, README, and a pre-RESTORE image/engine check say so.

## 2026-08-22 - CSV-01 deterministic download

- **CSV-01 (#18).** Download CSV is a pure serializer: UTF-8 BOM, RFC 4180
  quoting, CRLF, first-seen column union, raw JSON numbers (no `en-MY`
  thousands separators). Filename is `dms_answer_<answer_id>.csv` — no clock.
  No model on the path. Summary one-cell answers still fetch drill rows first.

## 2026-08-06 - working-tree recovery, SCORE-03, demo 31/31

- **Composition root recovered.** `apps/api/dms_api/wiring.py` had been
  truncated to zero bytes. It is the only module allowed to import
  `dms_executor` (`.importlinter`), so every route reaching the executor died at
  import and seven test modules failed to collect. Restored and extended with
  `reveal_origin_uri`, `search_document_chunks`, `list_document_chunks`;
  `warehouse_tables` now takes `space_id`. Chunk search resolves the Space
  filter in SQL, not by post-filtering rows.
- **RAG-01/02/04/05 + REVEAL-01 landed** with the `0003_document_chunks`
  migration, the L2 bakeoff record, the demo runbook, and the playground bank.
- **SCORE-03 (#42).** `f32_ambiguous_categoty_top3` — no sheet named, "categoty"
  left misspelled; fixture carries Sales truth (Electronics 1,545,366.40 / Home
  1,199,018.49 / Misc 380,948.33) against the Wide_Fill ranking the live stack
  returned under green (Home 383,803.56 / Sports 242,755.97 / Misc 228,548.84) —
  wrong rank *and* wrong magnitude. Plus `blank_hanging_rows_top3`: messy sheet
  must equal `Sales_Clean`. Both traps self-check inside `score_answers` and
  exit 1 rather than report green having tested nothing. Falsified per R-0007.
- **Two silent skips removed (R-0002).** `test_resolve_oracle_on_shipped_hostile_fixtures`
  returned early when the fixture dir was absent; `test_playground_pack`
  asserted ids and keys the bank never had, so it was testing nothing that
  existed. Now asserts ladder coverage L0-L5 and unique ids.
- **Demo verified live: 31/31** (`verify_demo_live.py`), twice consecutively.
- **#43 DEMO-COLD-01 filed.** The *first* run against a cold stack refused the
  freshly uploaded file as `grounding_not_grantable`; warm re-runs pass. Demo's
  own happy path. Candidate mechanism is the warehouse-read swallow at
  `demo_grants.py:90-98` turning an unreadable warehouse into a permission
  decision — unconfirmed, and not fixed here (unrouted product change).

## 2026-08-05 - Wave 7 land + hard-rule-12 + EPIC-019 start

- **E9-02 (#41 open — verify pending).** Ambiguous multi-sheet category ranking
  demotes at `build_answer_envelope` when competing Sales vs Wide_Fill (or
  cross-file sales) scopes disagree and the ask is not uniquely scoped.
  Uniquely scoped / single-grounded executed ranks still certify. F32 fixtures
  in `tests/invariants/test_envelope.py`.
- **E9-01 (#34 CLOSED).** Invent-totals demote on ask map path; CLAUDE rule 10a
  is E1-E9. Empty executed SQL result demotes to ABSTAIN (hard rule 12 —
  BETA/SKU-BETA empty-filter green). `INVARIANT-CHANGE` in envelope tests.
- **SCORE-01/02 (#36/#37 CLOSED).** Hostile 9-case pack +
  `tests/fixtures/hostile_score` + `--help` / DEMO_RUNBOOK live-stack recipe.
- **Cortex value-norm.** `city` in `VALUE_COLUMNS`; KL→Kuala Lumpur acronym
  ladder; literal_normalize unique cross-column resolve when hint missing.
- **VQ-01 start.** Certified assets accept curated `synonyms:` (exact normalize
  only). EPIC-019 filed #38; children #39/#40.
- **Playground.** `playground/` sample data + 13 mutable questions +
  `scripts/playground_ask.py`. L4/L5 are aspiration labels only (P-DMS-33).

## 2026-08-02 - demo-eve P0 sweep

- **P0-DEMO-01 (#4) fixed.** The first `.xlsx` into a fresh warehouse reported
  `ingested=0, parse_error:... _ingest_registry does not exist` while the rows
  were already in bronze. The registry is created before any path that renames a
  table into place, and the swap plus the registry write are one transaction, so
  no failure after the rename can produce a receipt the warehouse contradicts.
  Row counts are read back from the created table. Fixture 15 is the first
  non-CSV ingest fixture; all 14 before it were CSV, which is why this shipped.
- **ACL-01 (#2) fixed.** `live_ask` minted from `demo_acl()`, which allowlisted
  every demo table regardless of `space_id`. The DR-0002 grant split is now
  seeded in `dms_executor.demo_grants` behind the `SessionStore` port, so the
  boundary holds without Postgres. Wiring it exposed a second leak: the bound
  session id varied by grounding scope but not by Space, so switching Space in
  one chat was served under whichever manifest bound first.
- **P0-DEMO-03 (#5) fixed.** Grounding on an uploaded table widened the manifest
  to all six demo tables while the UI read "Grounded in 1 file". Uploads are
  grantable from the ingest registry, and a selection that cannot be granted is
  refused by name rather than dropped. The envelope now carries
  `grounded_tables`, so the count a viewer reads comes from the minted manifest.
- **Demo Spaces renamed** to DR-0002's `Finance` and `Warehouse Ops`.
- **Space refusals render as answers**, not raw `path_not_allowed` 403s.
- **`Start-DMSStack.ps1` binds Postgres to the host** via the hostdb overlay;
  without it the container was healthy and unreachable, the API fell back to the
  in-process Space store, and 18 control-plane tests errored instead of running.
- **CI-02 (#3)**: workflow now reads `CORTEX_CONTRACT_TOKEN`. Still 404 - the
  token itself cannot see `Netie-AI/Cortex`.

Verified live (`scripts/verify_demo_live.py`): 18/18 against DMS + Cortex +
OpenVault. Full corpus 188 passed.
