# Retest of main under a loaded NAS (2026-12-25)

Build `0ca9dd8e` (the same tree as main after #1103) and `d15344e8` (main plus #1111), real
images on the NAS, Sonnet 5.6 through the Claude bridge. The NAS ran other sessions the whole
time: load 35 to 59 on 12 cores.

| Run | Build | Bridge mode | Result |
|---|---|---|---|
| Mock users, 50 needs | `0ca9dd8e` | agent | 43 right, 2 marked wrong, 1 part, 3 no answer, 1 client timeout |
| Mock users, 50 needs | `0ca9dd8e` | as the demo | 48 right, 0 wrong, 2 no answer |
| Mock users, 50 needs | `d15344e8` | agent | 49 right, 0 wrong, 1 no answer |
| Business questions, 28 x3 | `0ca9dd8e` | as the demo | 81 right, 3 lost to a bridge restart of the test itself |
| Business questions, 28 x2 | `0ca9dd8e` | agent | 56 right |
| Messy data, 22 x2 | `0ca9dd8e` | as the demo | 42 right, 2 asked back, 0 wrong |
| BIRD dev | `0ca9dd8e` | agent | 113 of 197 right, 47 wrong, 37 abstained (was 117 of 199) |

| Expected | Actual | Root cause class | Repro |
|---|---|---|---|
| "And just Penang for 2025?" read against the first question | "the earlier messages I have don't include the original question", then a suggested reading the person accepted | A bounded list filled by repeats of one entry | `tests/test_one_total_and_followup_01.py::test_a_retried_follow_up_does_not_push_out_the_first_question` |
| An answer, or one clear refusal | Three "AI service did not answer" in a row on a two-source question | A whole-ask time limit (120 s) shorter than three slow model calls | Ask a two-source question while each model call takes 40 s or more |
| A count across CRM and ERP | `statement_timeout` at 60 s, then `too_many_rows_to_join` | A source query that is fast alone and slow on a busy database | `angry_owing` in `scripts/verify/mock_users.py` with the database under load |

Invariants that apply: assert what the customer receives; silent fallback is a lie (every
failure above said so in the answer); a control that blocks legitimate work is itself a failure
(the two time limits).

What held: under load nothing was invented. Every timeout came back as a plain "no figure".

Worth keeping:
- Both needs marked WRONG on `0ca9dd8e` were a correct figure for a narrower question the person
  agreed to after a timeout. Read every WRONG.
- The three business questions that failed were the first three sent while the test restarted
  its own bridge. Asked again alone, the answer was right. A harness that restarts a dependency
  must wait for it before the first ask.
- The two time limits were not changed. Whether to raise them is a product decision.
