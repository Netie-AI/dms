# Pilot scorecard: the customer's own questions, one Excel file

The scorecard is what a pilot customer keeps. It asks DMS the customer's own questions through the normal ask route (`POST /v1/chat/ask`, the route the chat screen uses), and writes one `.xlsx` file. For each question it records the answer, the query and one of four outcomes. Use it once the Space is granted and the steward has approved the ontology (runbook step 4 or 5), and again at handover.

## 1. Get the questions

Ask the customer for a CSV (Excel "Save as CSV UTF-8" is fine). Start from [`scripts/fde/templates/scorecard_questions.csv`](../../scripts/fde/templates/scorecard_questions.csv).

| Column | Needed | What goes in it |
|---|---|---|
| `question` | yes | The question as a person would type it. |
| `id` | no | A short label, unique in the file. Give one if the wording may change later. |
| `right_answer` | no | The right answer if someone knows it. One value: `1200`, `1,200.50`, `North`. Several rows: JSON, `[["North", 1200], ["South", 900]]`. A flat list `["North", "South"]` is one value per row. Write text exactly as the data holds it. |
| `should_refuse` | no | `yes` for a question DMS must not answer (data it does not hold, a forecast it cannot make, a change to the data). Leave `right_answer` empty on these rows. |
| `ordered` | no | `yes` when the row order is part of the answer (a top-5 list). |

Do not edit the questions to suit DMS, and do not drop the ones it gets wrong.

## 2. Run it

```bash
export DMS_API_TOKEN=...        # the pilot user's token, typed by you, never in the CSV
DMS_FDE_KIT=1 python scripts/fde/kit.py scorecard \
  --dms https://<dms address> --space <space id> \
  --questions acme/scorecard/questions.csv
```

The file is written next to the CSV as `questions-scorecard.xlsx` (`--out` picks another `.xlsx` path). Other options: `--token-env NAME` reads the token from another variable, `--timeout 120` sets the seconds per question, and `--limit N` asks at most N new questions this run.

| Exit | Meaning |
|---|---|
| 0 | Every question has an answer. The file is complete. |
| 1 | The file is written, but some questions are not asked yet or got no answer. Rerun. |
| 2 | Bad input or the flag is off. Nothing was asked. The message names the CSV row. |

## 3. Stop and carry on

Each answer is saved to `<out>.progress.jsonl` as soon as it arrives. If the run stops (Ctrl-C, a laptop lid, a network drop), run **the same command** again. A question with a stored answer is never asked again. `--retry-errors` asks again only the questions DMS gave no answer to. Keep the progress file with the xlsx, because it holds the full envelopes. If you add a right answer to the CSV later, the next run grades it from the stored answer without asking again. If you change the text of a question that has an `id`, the run stops with code 2. Give the question a new id, or use a new `--out`.

## 4. Read it

The first sheet, **Counts**, holds right / wrong / refused / needs a person, then graded, not asked yet, and the reasons behind each "needs a person". **Questions** has one row per question: the question, the outcome and why, the answer text, the SQL, the right answer from the CSV, the badge, the number of rows returned and the audit id. **Returned rows** has every row DMS returned, per question. **Long text** appears only when an answer or a query is longer than one cell can show, and nothing is cut.

| Outcome | When |
|---|---|
| right | A confident answer whose rows match `right_answer` (numbers to the cent, row order only if `ordered`), or a refusal or ask-back on a `should_refuse` question. |
| wrong | A confident answer whose rows differ, a confident answer to a `should_refuse` question, demo numbers, or an answer that fails the DMS answer checks (E1-E14), whatever its rows. |
| refused | DMS refused or asked back on a question that should be answered. **A refusal is never right unless the CSV says `should_refuse`.** |
| needs a person | No `right_answer` in the CSV, DMS gave no answer, or the right figure is in a one-row answer next to other columns. Never counted as right. |

Under **300 graded questions** the file and the console show counts only, never a percentage. A share of 40 questions says little and gets quoted as if it said a lot.

## When it goes wrong

- **Exit 2, a CSV row named.** Fix that row. Common causes are a repeated `id`, `should_refuse` that is not yes or no, or a `right_answer` that starts with `[` but is not JSON.
- **Every question is "needs a person: DMS gave no answer (http 401)".** The token is missing or expired. Set it, then rerun with `--retry-errors`.
- **http 404 or no connection.** Check `--dms` with `DMS_FDE_KIT=1 python scripts/fde/kit.py inspect --engagement <folder>/`.
- **A wrong answer.** Treat it as the FDE guide says: read the SQL and the rows, then fix the context, not the question or the right answer. Rerun with a new `--out` so the old answers are not reused.
- **Many "needs a person" for shape.** The answer has more columns than the right answer. A person reads those rows. Do not loosen the right answer to make them match.

The token is sent to DMS only and is never written to the xlsx, the progress file or the console. A user name or password in the `--dms` address is not written either. The scorecard never names a model. Routing stays in OpenVault.
