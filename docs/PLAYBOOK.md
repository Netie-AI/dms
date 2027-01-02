# Playbook

A playbook is the approved context one company Space answers from. A consultant fills one file per customer during onboarding. The playbook agent (`DMS_PLAYBOOK_AGENT=1`, default off) loads it into a cached system prefix. The model writes the SQL and the answer. The playbook does not.

Off, nothing in this file is read and the live ask path is unchanged.

## File

Path: `$DMS_PLAYBOOK_DIR/<space_id>.yaml`, else `playbooks/<space_id>.yaml`, else `playbooks/default.yaml`.

Format id: `playbook/1`.

```yaml
format: playbook/1
company: Millbrook Components
space: millbrook
rules:
  - id: R1
    text: Net sales exclude orders whose status is cancelled.
definitions:
  - name: net sales
    text: Sum of line_amount on orders whose status is not cancelled.
columns:
  - table: orders
    column: status
    text: Order state. Stored values are open, shipped, and cancelled.
value_examples:
  - table: orders
    column: status
    values: [open, shipped, cancelled]
joins:
  - left: orders.customer_id
    right: customers.customer_id
    text: Each order belongs to one customer.
date_formats:
  - table: orders
    column: ordered_on
    format: YYYY-MM-DD
examples:
  - question: How many orders have shipped?
    sql: SELECT COUNT(*) AS n FROM orders WHERE status = 'shipped'
```

Approved company rules (`DMS_COMPANY_RULES=1`) join the same prefix. Every live approved rule is sent until the rules block hits 24,000 characters, as PR 1164 does. Past that budget the prefix keeps file order so it stays byte-identical for the cache, and it names how many were left out. `lookup_rule` still searches every approved rule.

The Space's current company documents join the same prefix, within their own 24,000 character budget. A definition the extractor did not turn into an approved rule is still in context. Eval questions are never read into the prefix.

When a proposed rule defines a group as the rest of a set (`every other`, or `every` / `all` with `except`) and a source passage names an exception the rule does not, the playbook and the rule list flag it for a steward. The rule text is not rewritten.

The prefix also names the SQL engine and dialect, with that engine's regex and date-function notes.

Examples are retrieved context. They are never replayed as stored answers.

## What to write

1. Rules the steward has approved, in the company's words.
2. Definitions of measures the company uses (net sales, on-time, active customer).
3. Column descriptions where the name is not enough.
4. Value examples for short coded columns, with the spellings the data stores.
5. Join paths the steward has verified.
6. Date formats as stored.
7. A few approved question-to-SQL examples that show the house style.

Do not put scored-pack questions, held-out eval questions, or gold SQL from a benchmark in the file.

## How the agent uses it

The prefix is marked `cache_control: ephemeral` so a later call on the same Space can reuse it. Schema and samples come from the Space catalog, including in-place sources. SQL runs through `execute_space_sql`. Tools: `list_tables`, `describe_table`, `sample_values`, `run_sql`, `lookup_rule`, `lookup_example`, `ask_person`, `return_answer`. After a query returns rows, the tool result carries one review of grain, projection, limits, ties, counts, and units. The final executed result is the answer: exactly the rows and columns the question asks for. A simple query may return the answer in the same turn. `return_answer` may name an earlier retained result and its output columns. The common case is two or three model calls.

A failed check (read-only SQL, grant, unverified join, join fan-out, currency unit, personal data, result shape, figure not in the rows) comes back as a tool error. The agent repairs the SQL or asks one specific question. Ask only when the question and the playbook give no defensible default. Personal data is classified once per source column and masked or aggregated. An aggregate is not refused because the question names a person. A model timeout or an exhausted turn budget is not reported as a missing provider reply.

## Run

```
DMS_PLAYBOOK_AGENT=1
DMS_PLAYBOOK_DIR=/path/to/playbooks
```

Offline check on the invented mill company:

```
python scripts/eval_playbook.py --self-check
```
