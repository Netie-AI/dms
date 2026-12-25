# Prompt guide

How every DMS prompt to a model is written, reviewed and changed. It applies to the ask path, Create (doc, slides, app), ontology compile, ask-backs and the judge.

DMS is a governed harness ([DR-0012](decisions/0012-dms-is-a-governed-harness.md)). The model does the reasoning: it reads the customer's schema, ontology and examples, writes the SQL, writes the answer and designs the document. DMS gives it context, tools and limits, and checks the result against the data. This page is the house standard for the prompt part. It follows Anthropic's official guidance (sources at the end). When an official page and this page disagree, the official page wins and this page gets fixed in the same PR.

## 1. The question before any prompt or rule

Ask: **am I giving the model context, a tool, a limit or a check, or am I writing the answer for it?**

| Build this (harness) | Do not build this (hand-built solution) |
|---|---|
| The granted schema, the Space ontology, steward definitions, verified examples, document passages, earlier failed attempts, the rows a query returned | Keyword, phrase or regex rules that decide what a question means, which lane serves it, or when to abstain |
| A tool with a clear description and a strict input schema (`run_sql`, `fetch_ontology`, `chart`, `return_artifact`) | SQL templates per question type, rule ladders that serve an answer without the model |
| A limit enforced in code: read-only SQL, granted tables only, Space scope, PII masking, spend caps in OpenVault | Special cases for one dataset, one demo company or one benchmark question |
| A judge that checks every figure in the answer against executed rows and sends a failure back to the model | Rewriting the model's answer by rule, or a fixed reply that stands in for the model |
| A fixed output shape (tool input schema or structured output) | Parsing free text with regexes to recover a shape you could have asked for |

When the model gets something wrong, fix what it was given: the ontology description, a steward definition, a verified example, the schema it saw, or the prompt wording. Do not add a rule around the model. A rule that makes one question pass is how DMS ended up serving 43 of 43 stub answers from rule paths and 0 from the model (STATUS.md, 2026-11-28).

## 2. The shape of a DMS prompt

Use this order. Long material goes first and the question goes last, as the official best-practices page recommends for long context.

1. **System prompt: the job.** Two to six sentences, written the way you would brief a capable analyst who is new to this company: who the user is, what they need, what a good answer looks like. Add the limits it must keep and the reason for each ("Use only the tables below. DMS will not run a query on any other table, and the user would get an error instead of an answer.").
2. **Context, each in its own XML tag.** `<schema>`, `<ontology>`, `<definitions>`, `<examples>` with one `<example>` per verified query, `<documents>`, `<earlier_attempts>`, `<rows>`. Name tags for what they hold and refer to them by name in the instructions.
3. **The user's words last**, in `<question>`, unedited. Pass today's date and the user's language as context.
4. **The output shape.** Prefer a tool call with `strict: true` or a structured output schema over "reply in a sql block". Say what to do when the model cannot answer: ask back with two to four concrete readings, or say which data is missing. Never ask it to guess.

Keep the stable parts (system prompt, tool list, schema, ontology) byte-identical between calls and put anything that changes per call after them (question, date, attempts, retrieved examples), so prompt caching works. Mark the last stable block with `cache_control: {"type": "ephemeral"}`. Do not use top-level automatic caching: that breakpoint sits on the last block, which is the question. A timestamp, a request id or an unsorted JSON dump near the top silently defeats the cache. InsightsAskIn has no parts field, so the Insights floor still concatenates the prefix into `question` and sends the marked parts through `ov_chat.post_chat` (sell-profile and the direct floor).

## 3. Wording

- Be clear and direct. Say what to do, not only what to avoid. Give the reason behind a limit.
- Use three to five real examples, varied, wrapped in `<example>` tags. Take them from this Space's steward-approved verified queries. Never use scored-pack or held-out pack content.
- Write at the right altitude. Prompts written for older models are often too prescriptive: piles of MUST, NEVER and capitals make current models over-apply a rule. A short reason works better than a loud rule.
- Do not ask for visible step-by-step reasoning in an output DMS parses. Thinking is a request setting (section 4), not prompt text.
- One prompt does one job. Draft, check and repair are separate calls (official prompt chaining), so each step can be inspected and logged.
- Ask-backs are written by the model from the schema and ontology, in the user's terms. A fixed ask-back string is a hand-built reply.

## 4. Request settings: what DMS sends and what OpenVault owns

DMS sends an OpenVault **role** (for example `sql`, `reason`, `ontology`), the messages, the tools, the output schema and `max_tokens`. OpenVault picks the provider and model for that role, holds the keys and enforces the budget. **DMS never names a model or a provider** (CLAUDE.md rule 14).

Facts about the current Claude API that a harness trips over (from the official docs and the Claude API reference, checked 2026-11-30):

| Old habit | Current API |
|---|---|
| Prefill the assistant turn to force a format | Returns HTTP 400 on current models. Use structured outputs (`output_config.format`), a strict tool, or an instruction. |
| `thinking: {type: "enabled", budget_tokens: N}` | Removed on current models (400). Use adaptive thinking and set depth with `output_config.effort`. |
| Force a tool with `tool_choice: any` or `tool` | Returns 400 on the newest models. Use `auto`, name the tool in the instructions, and set `strict: true` on it. |
| `temperature: 0` for repeatable SQL | Sampling parameters are rejected from API version 2026-10-21. `ai_floor_direct.py:319` still sends `temperature: 0`; whether OpenVault strips it on a Claude route is **not verified**. Check before routing that role to Claude. |
| Parse tool input JSON as a string | Always parse it as JSON. Escaping differs between models. |

Effort and thinking are per-role settings in OpenVault, tuned by measurement: higher effort for SQL on an unfamiliar schema, Create and the judge; lower for short classification calls.

## 5. Tools

From the official tool-definition guide and "Writing effective tools for agents":

- Write a detailed description for every tool: what it does, when to use it, when not to, what each parameter means, and its limits. Three or four sentences at least. This matters more than anything else in the definition.
- Keep a few purposeful tools. Name them by what they do (`run_sql`, `fetch_ontology`, `chart`, `return_artifact`; see `packages/core/dms_core/create_tools.json`).
- A tool error goes back to the model as a `tool_result` with `is_error: true` and says how to fix the input ("column `region_name` does not exist; columns of `sales` are ..."). Never a bare stack trace, never transport text. When the question names N output items and the SQL returns more, send that once as a trim error. Do not cut rows.
- `run_sql` asks for exactly the columns the question names, in that order: no helper id or name unless asked, and an aggregate question returns the aggregate only.
- Return high-signal results: column names, row count, the first rows, a stable id. Page or cut large results and say so in the result.
- Every tool enforces its own limit in code (read-only, granted tables, Space scope). The prompt explains the limit; the tool is what holds it.
- Use the provider's native tool calling. Today the AI floor pastes the `run_sql` schema into the prompt text and recovers the call with a regex (`ai_floor.py:56-74, 388-395`). That is a known gap: native tool calls through OpenVault are a cross-repo change (DR-0012).

## 6. The judge

Every answer passes a check before a user sees it:

- Every figure in the answer text traces to a row a query returned (CLAUDE.md rule 10a, E9).
- The SQL ran read-only, on granted tables, in the asking Space.
- Filters matched the column's real values (CLAUDE.md rule 12). A filter that matches nothing is sent back to the model with the actual values, not served.

A failed check goes back to the model with the reason, once or twice inside the call budget, then becomes an ask-back to the user. The judge does not rewrite the answer by rule. A model review step (draft, review against criteria, refine) is allowed and must be logged like any other call.

## 7. Skills and templates (Create)

Create skills follow the Agent Skills format: a `SKILL.md` with `name` (lowercase, hyphens) and a third-person `description` that says what the skill does and when to use it, a body under 500 lines, and references one level deep. Templates and style presets are data the model chooses from. A template is never a code branch that writes the content. Current skills: `packages/core/dms_core/create_skills/`.

## 8. Measure every prompt change

The official overview starts with success criteria and evals, before any prompt work. For DMS:

- Measure on realistic questions for the customer: the tenant pack, the buyer walk, real user questions. The 52 pack is a regression check, not the goal.
- Run a raw single-shot model on the same questions as a control (AI-FLOOR-01, dms#647). DMS must not score below it.
- Report per case: answered, correct, WRONG, ask-back, abstain. Any WRONG is a defect to fix in context or prompt.
- Numbers in a PR are labelled with the commit and "local run, unverified" until Verify reruns them.

## 9. Review checklist for a PR that touches a prompt, tool or gate

- [ ] Section 1 question answered in the PR body: context, tool, limit or check. Not a hand-built answer.
- [ ] No new keyword, phrase or regex rule decides intent, lane or abstain.
- [ ] Long context first, question last, each block in a named XML tag.
- [ ] Output shape is a strict tool or a structured output where the route allows it.
- [ ] No prefill, no `budget_tokens`, no forced `tool_choice`, no model or provider name in DMS.
- [ ] Tool descriptions say what, when, when not, parameters and limits. Errors say how to fix the input.
- [ ] Stable prefix is byte-identical between calls.
- [ ] Before and after measured on realistic questions with a raw-model control, cases posted.

## 10. Where the prompts are today

The live prompt sites and the hand-built mechanisms around them are inventoried in [DR-0012, Appendix A](decisions/0012-dms-is-a-governed-harness.md#appendix-a-inventory-at-d7fcee1). Retiring each hand-built item is its own measured ticket.

Ontology role, steward draft: ``packages/executor/dms_executor/onto_propose.py`` (objects, links, measures) and, behind ``DMS_SEMANTIC_DRAFT``, ``packages/executor/dms_executor/semantic_draft.py`` (column descriptions, synonyms, starter notes). Both use structured output and role ``ontology``. DMS checks every item on the lake; nothing is served until a steward approves. When the model is unreachable the semantic draft falls back to names, types and measured keys, never to sampled PII values.

Confirmed onboarding (``DMS_FDE_ONBOARD``, dms#541): the question and value mapping prompts are in ``prompts/fde_onboard/``, sent on role ``ontology`` and versioned by ``prompts/fde_onboard/VERSION``.

## Sources

Anthropic, checked 2026-11-30:

- Prompt engineering overview: https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview
- Prompting best practices (clear and direct, examples, XML tags, long context, thinking, migrating away from prefill, chaining): https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices
- Define tools: https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools
- Building effective agents: https://www.anthropic.com/engineering/building-effective-agents
- Writing effective tools for agents: https://www.anthropic.com/engineering/writing-tools-for-agents
- Effective context engineering for AI agents: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- Agent Skills overview and best practices: https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview and https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices
- Interactive tutorial (written for Claude 3; follow the best-practices page where they differ): https://github.com/anthropics/prompt-eng-interactive-tutorial
- Cookbooks: https://github.com/anthropics/claude-cookbooks
