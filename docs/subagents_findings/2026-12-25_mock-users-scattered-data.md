# Mock users over scattered, live and large data (2026-12-25)

Eleven people of an invented company, played by Sonnet 5.6, brought 50 needs. The data: an ERP
(PostgreSQL, 14.6 million rows), a CRM (MariaDB), a legacy database (60 cryptic tables), three
office files and one 138 MB export. The truth was worked out in SQL, never by a model.
Kit: `scripts/verify/mock_users.py`, `scripts/verify/mock_company/`.

Release head `482e236f`: 30 of 30 needs asked were right. The other 20 were right on
`6db8df69`, or on `bd480e69` where the later head did not ask them. First round, on
`b278936e`: 43 marked right, one of those wrongly, 6 unanswered.

| Expected | Actual before | Root cause class | Repro |
|---|---|---|---|
| 10 customers have no cases | 60 | A filter sent to a source before an outer join | `tests/test_split_sources_same_answer_01.py` |
| 107.62 hours to close | 0.00125 | A library translation that runs and means something else | `tests/test_same_meaning.py` |
| Rows the statement asks for | Extra blank rows | SQL of the model rewritten by DMS (against DR-0012) | `tests/test_left_zero_01.py` |
| A refusal, or an answer | API killed for memory | No cap on rows read here to join | `tests/test_link_measured_01.py` |
| Three branches behind target | Refused | A table no longer visible after GROUP BY counted as repeating | `tests/test_targets_against_sales_01.py` |

Invariants that apply: assert what the customer receives; fix the class, not the symptom; a
control that blocks legitimate work is itself a failure.

What held: hidden pay was never shown, and no refusal was turned into a figure.

Worth keeping: two needs marked WRONG were right when checked in the database (a person had
narrowed the question; the mock data had goods received in the future). Read every WRONG
before believing it, and every "right" too: one of those had not answered the question.
