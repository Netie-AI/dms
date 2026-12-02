# Judge loop decision

Draft. The live pack was not run. This machine has no OpenVault key and no
DMS API, so the numbers below are not a measurement. The stub fixture proves
the loop grades rows and writes a lesson. It is not a pure-API score.

Stop rule: `N = 3` lesson iterations (`DMS_JUDGE_LOOP_N` when that value is a
positive integer, otherwise 3). A person reviews the proposed prompt diff,
applies it by hand, and reruns with `--label after`. The script does not
apply the diff.

Go: pure-API `correct/total` is `n/n` and `WRONG` is 0, on the pack just run,
after at most N of those iterations.

No-go: if that bar is missed, stop researching this pure-API harness and adopt
a hosted agent harness (the Claude Agent SDK or the Cursor API agent).

## Pure-API accuracy

| | correct/total | WRONG | ask-back |
|---|---|---|---|
| Before lessons | not run | not run | not run |
| After lessons | not run | not run | not run |

Before is a run with `--label before` on the unchanged prompts. After is a
later run with `--label after`, only after a person has applied a reviewed
diff. `applied` in the script output stays false. The script never edits
`scenario_plan.py` or `clarify.py`.

Recorded context, not this loop: the FDE hr+retail pack at DMS `6762eead`
was 3/37 right, 6 WRONG, 28 ask-back (dms#638 comment 7336870430, written up
on the open NL-61 PR). That run had no judge-user loop. It is not the before
row above.

## What a no-go switch needs

The hosted agent writes the SQL and the answer. DMS stays the harness:

1. Grants, read-only SQL, and the row check stay in DMS. The agent does not
   get a path around them.
2. One of the Claude Agent SDK or the Cursor API agent. Keys stay in
   OpenVault. DMS does not store them and does not name the serving model.
3. The same packs (the 37, the 52, and a BIRD-style held-out file) graded by
   executed-row equivalence. WRONG stays a separate count from abstain.
4. Ask-back choices are a tool the agent calls. DMS does not add a phrase
   rule that picks the option.
5. A spend stop (OpenVault 402) before the agent can loop.
6. Do not port the agent's reasoning into DMS code.

## Live command

On a box with OpenVault and a running DMS API. The key is already in the
environment. Do not paste it into the command.

```
DMS_JUDGE_LOOP=1 \
DMS_JUDGE_MODEL='<judge model id, different from the serving model>' \
DMS_API_URL='http://127.0.0.1:8000' \
python scripts/verify/judge_loop.py --pack fde --explore-all --label before
```

Each company keeps the space id on its own questions. One `--space-id` is
refused when the pack names two companies. The judge request sends that
model with `strict: true` and `X-OpenVault-Strict: true`. If the hop that
answers is not that model, the question is `infra_error` `judge_pin_miss`
and the reply is not used. If the hop is the serving model, the question is
abstain `same_model`. A 4xx, a 5xx, or a transport failure is `infra_error`
and is left out of the accuracy denominator. An empty Yes is a `failure`,
not a click. The role sent to OpenVault defaults to `reason`.
`DMS_JUDGE_ROLE` overrides the role. It does not choose the model.

The 52 pack is `--pack 52`. A BIRD-style file is `--pack heldout.jsonl
--db-root <sqlite root>`. After a reviewed diff is applied by hand, rerun
the same command with `--label after`. Offline proof, no OpenVault:
`python scripts/verify/judge_loop.py --self-check`.
