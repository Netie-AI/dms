---
status: direction accepted (founder's words, 2026-11-30); this text, Appendix A and the retirement gate are proposed until the founder answers Q1 to Q4. PRD ledger row F-TBD-19, amendment AMEND-F-TBD-19 (PROPOSED)
date: 2026-11-30
decision-makers: founder (2026-11-30, Claude Code session on this repo), recorded by Claude Code
outcome: DMS builds the harness around the provider model, not the solution. Hand-built answer logic is retired one measured ticket at a time. FDEs land customers with an agent and the guides in docs/fde/.
---

# DR-0012 - DMS is a governed harness, not a hand-built solution

## Context and Problem Statement

The founder, 2026-11-30, verbatim: "dms has been doign so wrong correct everywhere so we only buidl ahrness and fundamental prompt engineer guide et cetera end up still need open and agent to go deploy, ontolgoise and we want fde guides all thsoe". Earlier the same day: "focus on improve it to real use AI to solve things mindset raw ai is better and more coverage our harness and prompts are like shit now".

What main looked like at `d7fcee1`:

- The default ask path answers from rule lanes. `DMS_RULES_LEGACY` is on unless it is the digit 0 (`packages/executor/dms_executor/rules_legacy.py:18-24`). On the stub 52 every served answer came from a rule path: correct=43, ai=0, rule=43 (STATUS.md, 2026-11-28).
- The model harness is off by default: `DMS_AI_FLOOR`, `DMS_AI_FIRST`, `DMS_SCHEMA_CONTEXT`, `DMS_VQ_RAG` and the definitions and steward-notes context. The Compose appliance sets only `DMS_ASK_MODE`, `DMS_DEMO_FALLBACK` and `DMS_INSIGHTS_TIMEOUT_S` (`deploy/compose/docker-compose.yml:63-65`), so a customer install gets the rule lanes.
- The default answer text is a template, `Found N row(s).` plus key=value lines (`generative_ask.py:1110-1114`). No model writes it.
- Question-word regexes decide abstains and lanes before any model call (for example `keyword_routes.py:38-41`, Appendix A).

Months of tickets added rules, ladders and gates around the model to make particular questions pass. The founder's reading is that this made answers slow, narrow and wrong, and that the provider model, given the data, is broader and better.

## Decision

1. **DMS builds the harness only.** That is: context (schema, Space ontology, steward definitions, verified examples, document retrieval, earlier attempts, returned rows); prompts written to [docs/PROMPT_GUIDE.md](../PROMPT_GUIDE.md), which follows Anthropic's official guidance; tools with clear descriptions and strict schemas; governance and limits enforced in code; a judge that checks every figure against executed rows; and the user surfaces (Studio, Create, review, sign, disclose). Cortex runs the workflows. OpenVault routes every model call and holds every key.
2. **DMS stops building solution logic.** No new keyword, phrase or regex rule that decides intent, lane or abstain. No SQL templates per question type. No rule ladder that serves an answer without the model. No special case for one dataset, demo or benchmark. No fixed replies standing in for the model. This extends RULES.md item 2 from "word rules" to every hand-built answer mechanism.
3. **The safety that stays.** Grants and Space scope; read-only, extract-only SQL (DR-0005); no stated figure without an executed query (CLAUDE.md rule 10a, E9) and figure tracing; value-encoding checks (rule 12); secrets and routing in OpenVault (rule 14); audit and the one Cortex ledger (rule 3); approvals for actions (DR-0008); PII masking; WRONG = 0 as the measured outcome, per case. These are limits on what the model may do, not answers written for it.
4. **Retire, measured, one at a time.** Each hand-built mechanism in Appendix A is removed or flipped by its own `tier:full` PR, one flag per PR, with an attic copy of what it removes. Proposed gate (Q2): the PR carries a `gate_cost` row (AI-FLOOR-01, dms#647) and an ablation row (MEASURE-ABLATION-01, dms#638) on unseen packs (a BIRD subset, the FDE practice companies, a tenant's held-out half), with a raw single-shot model as the control. A flip may not raise WRONG on any pack and may not leave DMS below the raw control. Cases are posted, not only counts. No blind sweep: a mechanism that holds a WRONG at bay is replaced by context or a judge check, not just deleted. The first flip proposed is `DMS_RULES_LEGACY=0`.
5. **Every review asks one question.** "Is this context, a tool, a limit or a check, or does it write the answer?" (PROMPT_GUIDE.md section 1). A PR that adds solution logic is not merged, whatever it scores on a pack.
6. **The FDE lands a customer with an agent.** The FDE opens Claude Code in a checkout of this repository and runs the project skills `/fde-deploy` and `/fde-ontologise` (`.claude/skills/`). They drive the existing kit and routes, propose and never approve, and stop at every human gate. The guide is [docs/fde/README.md](../fde/README.md). This is an operator tool, not a product feature and not a second answer orchestrator (PRD-001 one-orchestrator clause; Q4). `.claude/skills/` is agent configuration, like `.cursor/agents/` (F73 precedent), and is not a sixth document file under the file law.

## Consequences

- CLAUDE.md gains a "Product frame" section that points here. Rule 15 keeps "the model writes the SQL" and drops the ladder as a goal in itself. Rule 16 (verified-ontology joins) stays in force until the founder answers Q3.
- STATUS.md "Direction", handoff/RULES.md, `.cursorrules` and `.cursor/agents/` carry the same frame, so Cursor and Grok writers see it before they write.
- The 52 pack is not the goal (founder, 2026-11-30). Until Q2 is answered, RULES.md items 3 and 5 still apply: flag off stays byte-identical and every PR reports its 52 counts.
- Until the retirements land, a customer install still answers from rule lanes. The FDE guide says so, and the tenant pack measures what the customer actually gets.
- Native tool use is cross-repo: the AI floor pastes its tool schema into the prompt and parses the call back with a regex (`ai_floor.py:56-74, 388-395`). Passing provider tool calls through OpenVault needs an OpenVault change and a contract check.

## Open questions for the founder

These match the PRD agent's routing of F-TBD-19.

- **Q1. Claude as the default.** F110 made Claude an opt-in escalation tier with free pins as the default, and BANK-03 (dms#270) keeps outside models off by default. Should Claude, through OpenVault, be the default answer provider at a paid cost per ask? It is an OpenVault route and spend decision. ("Claude API first" is in the earlier session notes, not in today's verbatim words.)
- **Q2. The retirement gate.** Is it `gate_cost` plus ablation on unseen packs, with the 52 kept only as a regression floor (decision 4)? This amends RULES.md items 3 and 5 and AI_SQL_SHIFT Stage 4.
- **Q3. Rule 16.** `unverified_join` and `no_declared_measure` abstain beyond the three safeties (grants, read-only, no invented figures). Keep them as a judge check that ends in a reconfirm, or retire them so the model joins and discloses "join not verified by your steward"?
- **Q4. The FDE agent.** An operator tool (skills plus the kit, as built here) or an in-product feature? Recommended: operator tool.
- **Timing.** The default flip should not land before the demo on 2026-12-01. Recommended: after it, as the first measured `tier:full` PR.

## Appendix A: inventory at d7fcee1

From a read-only audit of the ask and Create paths. Line numbers are at `d7fcee1`. The rows marked (checked) were re-read by hand for this DR; the rest are the audit's reading. H = hand-built, S = safety (keep), N = harness (keep or turn on).

| Mechanism | Where | Default | Class | Proposed action |
|---|---|---|---|---|
| Rule-lane master switch (checked) | `rules_legacy.py:18-24` | rule lanes on | - | flip the default (question a) |
| Compose appliance flags (checked) | `deploy/compose/docker-compose.yml:63-65` | harness lanes off | - | ship the harness flags on with the flip |
| Decline-chip rewrite (checked) | `demo_ask.py:213-240` `normalize_ask_question` | always runs | H, demo-specific | delete |
| Follow-up regex | `session_followup.py:28-29, 223-262` | on | H | prior turn goes to the model as context |
| Verified-query exact replay | `verified_queries.py`, `__init__.py:1446-1468` | on while `DMS_VQ_RAG` is off | borderline | examples as retrieved context (`DMS_VQ_RAG`) |
| L1 phrase pack | `demo_pack.py:35-80` | on | H | delete |
| Bronze sheet phrase gate | `bronze_sheet_ask.py:30-45, 85-119` | regex gate on | H trigger on an S check | delete; the manifest enforces the grant |
| Vague, year and predictive word gates (checked) | `keyword_routes.py:38-41`, `generative_ask.py:3220-3247`, `demo_ask.py:74-95` | on | H | delete; the model asks back |
| Rank-window, multi-grain and ranking compiles | `generative_ask.py:1614-1899, 3907-3919, 3999-4024`, `cortex_client/qualifiers.py` | on | H | flag off, then delete |
| Short retrieve context and keyword measure lock | `semantic_retrieve.py:50-54`, `keyword_routes.py:92-138` | 2400 chars, 6 tables, 8 columns | starved N with H parts | give the model the granted schema |
| Qualifier, currency and stated-value gates | `generative_ask.py:1210-1222`, `sql_currency.py`, `stated_values.py` | on | H judge (stated values is data-backed) | model judge with the rows |
| Envelope question-word gates (E10, E11, E12, xlsx, year, forecast) | `envelope.py:470-603, 827-860, 1555-1652` | on | H | move to the judge; E4 and E9 figure tracing stay (S) |
| Templated answer text (checked) | `generative_ask.py:1110-1114` | on | gap | the model writes the answer, the judge checks it |
| Demo-only lanes run with no Space (checked) | `demo_grants.py:121-127` `is_demo_space(None)` | on | H | no Space means pick a Space |
| AI floor, schema, examples, definitions | `ai_floor.py`, `ai_floor_direct.py`, `schema_context.py`, `ground_defs.py`, `space_knowledge.py` | off | N | default on with the flip |
| AI floor tool call in prompt text (checked) | `ai_floor.py:56-74, 388-395` | off | degraded N | provider-native tool use through OpenVault (cross-repo) |
| Create plain path drops `create_prompts/v1.json` and tools | `create_generator.py:298-339` | `DMS_CREATE_OV_TOOLS` off | degraded N | tools and provider Skills on |
| DMS reads provider keys (checked) | `create_generator.py:800-806` `_cursor_key` (`CURSOR_API_KEY`, env then secrets port, `cursor_api` generator), `cca/proposer.py:281` (`ANTHROPIC_API_KEY`) | on when those paths run | breaks rule 14 | route both through OpenVault by role (cross-repo) |
| Create page-count regex and DMS renderer | `create_files.py:27-29, 82-187` | on (Create off) | H, minor | the model and the provider file Skills decide |
| Grants, read-only, EXPLAIN, untyped numeric, join verify, PII and ungranted scrubs, compliance gate (on the ask an audited pass: F5 has no read rule until founder decision F21) | `generative_ask.py:804-912`, `__init__.py:1156-1201, 1319-1364`, `routes/chat.py:343-401` | on | S | keep |

Not determinable from this repo: the prompt Cortex builds inside `/v1/insights` and the contract ask. That review belongs in Cortex.
