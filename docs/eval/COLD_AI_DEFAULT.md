# Cold AI default (DMS-COLD-AI-DEFAULT-01)

Flag `DMS_COLD_AI_ONLY`, default off, digit `1` only. Off, the ask path is
byte-identical to main. On, a cold Space cannot be served by a legacy rule
lane after the AI path misses.

This is not a live accuracy score.

## Cold, structurally

A Space is **cold** when all of these are true for that Space id:

1. No steward-approved structural ontology item (`object`, `link`, `measure`,
   `grain`) whose version is bound to this Space, or tenant-wide.
2. No row in `_verified_queries` for this Space on the serving warehouse.
3. No learned SQL example stored for this Space (`DMS_LEARNED_MEMORY=1`).

Proposed or revoked ontology does not count. PII marks and `non_personal`
tags do not count. Another Space's items do not count, even when
`DMS_ONTO_SPACE_SCOPE` is off. An empty or missing Space id is not cold.
`DMS_EVAL_MODE=1` hides VQs and learned rows, so that case cannot prove
cold and is treated as not cold. A store read failure is not cold: the ask
keeps today's rule fall-through.

The in-code demo L1 pack is a rule lane, not a store. A demo Space with an
empty store is cold under the flag.

## Where a cold database can still be rule-served today

Ask order in `Executor._live_ask` (`packages/executor/dms_executor/__init__.py`):

| Path | File:line | Serves a figure? | Cold + flag on |
|------|-----------|------------------|----------------|
| Grant / ungranted table | `__init__.py:1554-1577` | No (refuse) | Unchanged |
| In-place ask (Space ops) | `inplace_ask.take_inplace_ask` via `__init__.py:1582-1611` | Yes, if Space ops | Unchanged (not a rule lane) |
| Plain AI path | `plain_path.take_plain` `__init__.py:1613-1633`; fall-through `plain_path.py:203-204,307-309,483-486` | Yes if model hop works; `None` if off, no model, or first hop fails | Still runs first |
| AI floor / sell | `__init__.py:1635-1703` | Yes when those flags are on | Still runs (AI) |
| **Cold AI hold** | `cold_ai.take_cold_ai` inside `if allow_gen and granted` `__init__.py:1705-1719` | Named abstain `ai_path_unavailable` | **New** (not run when grants are empty) |
| Follow-up | `session_followup.maybe_followup` `__init__.py:1725` | Can serve | Held (never reached) |
| Verified queries | `maybe_verified_ask` `__init__.py:1741` | Yes (L0) | Cold has none; curated still hits |
| L1 phrase pack | `maybe_pack_ask` `__init__.py:1796`; held by `hold_rule_serve` `__init__.py:1774` | Yes (`rule_served`) | Held |
| Uncertified refuse | `maybe_uncertified_refuse_ask` `__init__.py:1831` | Refuse | Held |
| Cascade | `__init__.py:1860` | Can abstain/serve | Held |
| Bronze sheet lane | `maybe_bronze_sheet_ask` `__init__.py:1918` | Yes (word lane) | Held |
| Ontology compile / Insights generate | `maybe_generative_ask` `__init__.py:2001`; compile hold `generative_ask.py:1793-1795` | Yes (compile or model SQL) | Held |
| Contract Cortex ask | `__init__.py:2073` | Yes | Held after a granted AI miss; empty grant still reaches it (GRANT-READ-02) |
| Demo router (not live_ask) | `Executor.demo_ask` `__init__.py:798-816`; `chat.py:685` when `dms_ask_mode=demo` | Yes (word / pack) | **Not this flag** |
| Demo fallback after live error | `chat.py:627-638,705-708` | Yes when `DMS_DEMO_FALLBACK` | **Not this flag** |
| Question-word locker | `keyword_routes.locked_measure` | Compile input | Held on live_ask |

Flags (unchanged defaults):

- `DMS_PLAIN_PATH`: on unless the raw value is `0` (`plain_path.py:115-130`).
- `DMS_RULES_LEGACY`: on unless the digit `0` (`rules_legacy.py:20-26`).
- Pytest pins `DMS_PLAIN_PATH=0` (`tests/conftest.py:48,111,126`).

`take_plain` returns `None` when the path is off, there is no model, or the
first hop fails or times out (`plain_path.py:183-204`). Then, on main, L1 /
compile / word lanes can serve. `scripts/verify/generality.py` counts that
as `rule_served` (a failure for generality).

## Product defaults: is a cold DB routed to the AI path?

Yes, first: `DMS_PLAIN_PATH` is on, so `take_plain` runs before every rule
lane. If a model is configured and the first hop works, a cold DB is answered
by the AI path.

No, not exclusively: if that hop is missing or dead, main falls through to
legacy rules. That is the 7/98 vs 72/98 gap (dms#647 @ `77fcad37`). A default
flip of `DMS_COLD_AI_ONLY` would abstain those misses instead of serving a
rule answer. That needs a founder call: every cold Space must have a working
model, or those asks become `ai_path_unavailable`. This PR does not flip it.

This PR does not change `DMS_PLAIN_PATH` or `DMS_RULES_LEGACY`.

## Safety

The hold sits after grant checks and after the AI path, and only when
``allow_gen and granted`` was true (``take_plain`` was entered). An empty
grant on the product lane still reaches the Cortex ask (GRANT-READ-02).
It does not bypass read-only SELECT, Space-scoped grants, verified joins
(rule 16), local PII masking, route stamps, or envelope checks.
