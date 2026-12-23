# CLIENT-REHEARSAL-01: a mock sale end to end on the NAS

Date: 2026-12-23. Writer: Claude family (Claude Code). Not PASS. Not verified by a second session.
Lane: CLI shim on the NAS (model "claude"), people and steward played by "haiku". Synthetic company.
Repeat: `sh scripts/fde/rehearsal.sh` on the NAS host. The first results below come from steps run
one at a time while defects were being fixed.

## Result

Not ready to sell. No false figure was served in the hand-reviewed runs, but too many answerable
questions were refused, every join ask-back button is dead, and all four simulated buyers said not
yet.

| Demo, hand reviewed (28 questions) | Run 1, normal load | `all` pass, load 15 to 43 |
|---|---|---|
| Right | 12 | 10 |
| Partial and said so | 2 | 0 |
| Refused rightly | 5 | 5 |
| Refused wrongly | 7 | 11 |
| Answered without asking, or needs review | 2 | 2 |
| False figure served | 0 | 0 |

- The `all` pass ran from zero to the buyer verdicts in one command on the fixed code (about 46
  minutes of steps after the image build). 19 of 165 model calls in it failed (502 or 503).
- Ontology (7 tables), same in both: objects 7/7. Links derived 1/6, drafted 6/6 plus 1 to the Excel
  price list. After the steward 5/6 plus 1 in run 1 and 6/6 plus 1 in the `all` pass. Money measures
  drafted 4/4 and approved 0/4 in run 1 (no currency stated). State spellings recorded 0/18.
  PII 3/3 plus ssm_no.
- Four other scenario companies, both runs: links precision and recall 1.0 with keys declared and
  with none. Objects equal tables.
- Restart: the Space answered the same before and after. Lane down: abstained with no figure, but did
  not say the AI service was down. ERP change: not noticed.

## Fixed here (each with a test that failed first)

- The appliance image had no pyarrow or PyMySQL, no scripts/ops, compose passed no flags and kept no
  lake volume.
- The CLI shim dropped `response_format`, so the AI compile drafted 1 object.
- Table grants on a landed SQL source were lost on restart.
- Pulling the same database again locked every table for good.
- An engine refusal was offered to the customer as the suggested question.

## Open: ask path (not edited here)

1. Clarify cards built in plain_path (join candidates, ungranted table) are never stored, so
   `/v1/chat/clarify/pick` answers 404 `clarify_unknown`. Every join button is dead.
2. The join candidates make no sense (a credit note number equal to a currency). Invoice to fx_rate
   needs currency and month together, so no total in ringgit can be produced.
3. Reconfirm shows Yes and No with an empty suggested question. No ends in "not found in the
   database", also for data that exists and for "where does our data go".
4. The model said which table was not granted; the customer saw "I could not complete a query".
5. A price read straight from the price list was refused by the figure check.
6. Listing how a state is spelled was refused and region counts were given instead.
7. With the AI lane down the answer does not say the AI service is unreachable.

## Slow lane run

A second run used the other shim lane on a loaded host (load about 25). Median model call 19.5 s,
8 calls failed with 502. 7 of the first 17 questions ended in `serving_deadline_exceeded` although
the deadline was 120 s, and the customer read "not found in the database". A slow or failing model
is reported to the user as missing data.

`DMS_HARNESS_SEC` was off in every run here. A customer deploy is meant to set it to 1, so the
rehearsal says nothing about the harness with it on.

## Open: product and docs

- A new ERP row and column are not noticed. `derive` re-reads the landed copy, reports verified, and
  the answer does not say how old the data is.
- AI compile stored 4 of 7 objects and reported no gap.
- `/health` reports build sha "unknown", so a customer cannot prove what is running.
- Excel files with a title row are reported quarantined and ingested at the same time.
- The default 24.55 s serving deadline is too short for a slow model lane (now in the runbook).
- Studio was not opened: nothing was published beyond loopback.
