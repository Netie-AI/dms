# Release train 2026-12-23: PR and issue triage

**Main idea:** one tested candidate on `claude/release-train-20261223` (draft #1067), base main `1d378c78`. Nothing is merged to main.

Counts: train 53, needs work 30, superseded 17, founder decision 10, stale 8

CI and conflict columns are per PR head against main at the start of the session. Risk is by the paths touched. "Refs" is what the PR says it closes, else the first numbers it names.

| PR | Writer | Tier | CI | Conflicts | Refs | Risk | Verdict | Note |
|---|---|---|---|---|---|---|---|---|
| #601 | Cursor/Grok | full (no label) | green | 5 | - | high | founder decision | auth or grant change held for objection window |
| #672 | Cursor/Grok | full (no label) | green | 8 | #634 #671 | high | founder decision | auth or grant change held for objection window |
| #713 | Claude | full | green | 2 | #640 #704 | high | founder decision | new FORECAST badge changes the envelope |
| #739 | unclear | fast | green | 0 | - | low | stale | docs or handoff snapshot |
| #805 | unclear | full (no label) | green | 0 | #679 | medium | founder decision | governance handoff file |
| #806 | unclear | full (no label) | green | 0 | #505 #545 | low | stale | docs or handoff snapshot |
| #812 | Cursor/Grok | full (no label) | none | 3 | #5 #638 | high | needs work | old branch, code conflicts with the newer plain path |
| #813 | Cursor/Grok | full (no label) | none | 8 | - | high | needs work | old branch, code conflicts with the newer plain path |
| #815 | Cursor/Grok | full (no label) | green | 3 | #814 | high | superseded | #862 |
| #816 | Cursor/Grok | full (no label) | green | 2 | #812 #813 | medium | superseded | #853 |
| #819 | Cursor/Grok | full (no label) | green | 3 | - | medium | train | merged |
| #821 | Cursor/Grok | full (no label) | none | 3 | #66 | medium | superseded | #854 |
| #826 | Cursor/Grok | full (no label) | green | 2 | #824 | high | founder decision | publishes images |
| #827 | Cursor/Grok | full (no label) | green | 2 | #680 #830 | medium | needs work | 3-week-old UI or harness branch, conflicts |
| #833 | Cursor/Grok | full (no label) | none | 4 | #690 | high | superseded | #856 |
| #834 | Cursor/Grok | full (no label) | green | 4 | #821 | medium | superseded | #857 |
| #839 | Cursor/Grok | full (no label) | red | 4 | #834 | medium | superseded | #860 |
| #845 | Cursor/Grok | full (no label) | green | 3 | #638 | high | needs work | conflict in space_ontology; join-check fix not yet re-proven |
| #849 | Claude | full (no label) | green | 0 | #265 #653 | medium | train | merged |
| #853 | Cursor/Grok | full | green | 2 | #816 | medium | needs work | 3-week-old UI or harness branch, conflicts |
| #854 | Cursor/Grok | full | green | 3 | #821 | medium | founder decision | held-out vault needs paid eval arms |
| #855 | Cursor/Grok | full | red | 9 | #825 | high | superseded | main #825 |
| #856 | Cursor/Grok | full | green | 4 | #833 | high | needs work | 3-week-old UI or harness branch, conflicts |
| #857 | Cursor/Grok | full | green | 4 | #821 #834 | medium | needs work | 3-week-old UI or harness branch, conflicts |
| #858 | Cursor/Grok | full | green | 2 | #852 | high | needs work | 3-week-old UI or harness branch, conflicts |
| #859 | Cursor/Grok | fast | green | 0 | #67 #217 | low | stale | docs or handoff snapshot |
| #860 | Cursor/Grok | full | green | 4 | #834 #839 | medium | founder decision | DeepSeek arm: paid run, data egress |
| #862 | Cursor/Grok | full | green | 3 | #815 | high | needs work | strict flag readers; code conflicts |
| #867 | Cursor/Grok | full (no label) | green | 3 | #852 #858 | medium | needs work | 3-week-old UI or harness branch, conflicts |
| #868 | Cursor/Grok | full | red | 3 | #844 | medium | needs work | CI red and conflicts |
| #869 | Cursor/Grok | full | green | 4 | #841 | medium | needs work | 3-week-old UI or harness branch, conflicts |
| #870 | Cursor/Grok | full | green | 3 | #842 | medium | needs work | 3-week-old UI or harness branch, conflicts |
| #871 | Cursor/Grok | full | red | 4 | #843 | medium | needs work | CI red and conflicts |
| #872 | Cursor/Grok | full | red | 4 | #520 #524 | high | needs work | CI red and conflicts |
| #873 | Claude | full (no label) | green | 0 | #836 #838 | high | train | contained in #890 |
| #880 | Cursor/Grok | full (no label) | green | 1 | #601 #634 | low | stale | docs or handoff snapshot |
| #881 | Cursor/Grok | full (no label) | green | 0 | #808 #864 | high | superseded | main #959 |
| #882 | Cursor/Grok | full (no label) | green | 1 | #452 #634 | low | stale | docs or handoff snapshot |
| #883 | Cursor/Grok | full (no label) | green | 1 | - | medium | stale | docs or handoff snapshot |
| #885 | Claude | full (no label) | green | 0 | #527 #647 | high | train | contained in #890 |
| #886 | Cursor/Grok | full (no label) | green | 2 | #902 #958 | high | needs work | merged then reverted: new abstain codes from other PRs have no explain sentence |
| #887 | Cursor/Grok | full (no label) | green | 3 | - | high | needs work | old branch, code conflicts with the newer plain path |
| #888 | Cursor/Grok | full (no label) | green | 1 | - | medium | needs work | 3-week-old UI or harness branch, conflicts |
| #889 | Cursor/Grok | full (no label) | green | 0 | - | medium | stale | docs or handoff snapshot |
| #890 | Claude | full (no label) | green | 0 | #647 #845 | high | train | merged |
| #914 | Claude | fast | green | 0 | #284 #318 | low | train | merged |
| #915 | Claude | full (no label) | red | 0 | #318 #679 | high | train | merged; tag routes now call compliance_gate in their body |
| #923 | Claude | full | green | 1 | #916 | high | superseded | main d2971cd9 refuses the same reads; only refusal wording differs |
| #925 | Claude | full | red | 1 | #917 | high | train | merged; live PII-to-model leak under an alias (#917) |
| #927 | Claude | full | green | 1 | #38 #893 | high | train | merged; flag column miscount (#897) |
| #928 | Claude | full | green | 0 | #926 | high | train | merged |
| #930 | Claude | full | green | 0 | #762 #920 | high | train | merged |
| #933 | Claude | full | green | 1 | #771 #922 | low | train | merged |
| #934 | Claude | full | green | 1 | #924 #932 | medium | train | merged |
| #935 | Claude | full | green | 0 | #931 | high | train | merged |
| #936 | Claude | full | green | 0 | #762 #920 | high | train | contained in #943 |
| #938 | Claude | fast | green | 1 | #937 | low | needs work | merged then its test removed: written for the old tool wire |
| #941 | Claude | full | green | 3 | #939 | high | superseded | main serves row sentences instead of abstaining |
| #942 | Claude | full | green | 1 | #762 #920 | high | train | merged |
| #943 | Claude | full | green | 0 | #647 #762 | high | train | merged |
| #945 | Claude | full | green | 1 | #944 | medium | train | merged |
| #949 | Claude | full | green | 1 | #948 | medium | train | merged |
| #952 | Claude | full | green | 5 | #33 #884 | high | superseded | main #1017 |
| #955 | Claude | full (no label) | green | 0 | #284 #679 | high | train | merged |
| #964 | Claude | full | green | 1 | #826 | medium | train | merged |
| #977 | Claude | full (no label) | green | 0 | #539 #957 | high | superseded | wording clashes with #955 test |
| #979 | Claude | full | green | 1 | #557 #976 | high | train | merged; upload 500 on a held warehouse (#976) |
| #984 | Claude | full | green | 0 | #585 | high | train | merged |
| #985 | Claude | full | green | 2 | #981 | high | train | merged |
| #987 | Claude | full | green | 2 | #508 #531 | high | superseded | its door-guard test passes on main |
| #988 | Claude | full | green | 7 | #919 #939 | high | superseded | main #991 has the check |
| #990 | Claude | full | green | 0 | #517 #986 | medium | superseded | already in main |
| #992 | Cursor/Grok | full (no label) | green | 2 | - | medium | needs work | old branch, code conflicts with the newer plain path |
| #993 | Cursor/Grok | full (no label) | green | 5 | #991 #1003 | high | needs work | old branch, code conflicts with the newer plain path |
| #994 | unclear | full (no label) | green | 1 | #991 #993 | high | superseded | its test passes on main |
| #995 | Cursor/Grok | full (no label) | green | 2 | - | high | superseded | contained in #1000 |
| #997 | Cursor/Grok | full (no label) | green | 5 | - | high | needs work | old branch, code conflicts with the newer plain path |
| #998 | Cursor/Grok | full (no label) | green | 3 | - | high | needs work | 3-week-old UI or harness branch, conflicts |
| #999 | Claude | full (no label) | green | 1 | - | high | founder decision | merged then reverted: new code-execution boundary, no security review |
| #1000 | Cursor/Grok | full (no label) | green | 4 | #995 | high | needs work | old branch, code conflicts with the newer plain path |
| #1013 | Cursor/Grok | full (no label) | green | 12 | #1009 #1010 | high | train | contained in #1061 |
| #1020 | Claude | full | green | 0 | #755 #761 | low | train | merged |
| #1021 | Claude | full | green | 0 | #496 #692 | high | train | merged |
| #1023 | Cursor/Grok | full (no label) | green | 5 | #1013 #1029 | high | needs work | conflicts with main (plain_figures, ci.yml) |
| #1024 | Cursor/Grok | full (no label) | green | 2 | - | medium | founder decision | DMS would hold a provider key (rule 14) |
| #1025 | Claude | full (no label) | green | 0 | - | low | stale | docs or handoff snapshot |
| #1026 | Claude | full (no label) | green | 0 | #2 | medium | train | contained in #1061 |
| #1027 | Claude | full (no label) | green | 1 | - | high | train | contained in #1061 |
| #1028 | Claude | full (no label) | green | 0 | #1013 | medium | train | contained in #1061 |
| #1029 | Cursor/Grok | full (no label) | green | 5 | #1013 | high | train | contained in #1061 |
| #1030 | Cursor/Grok | full (no label) | green | 7 | #1013 #1029 | high | train | contained in #1061 |
| #1031 | Claude | full (no label) | green | 1 | - | high | train | contained in #1061 |
| #1032 | Claude | full (no label) | red | 0 | #716 #1028 | high | train | contained in #1061 |
| #1033 | Claude | full (no label) | green | 4 | #1023 | high | needs work | conflicts with main (plain_figures, ci.yml) |
| #1034 | Cursor/Grok | full (no label) | green | 0 | #992 #1026 | medium | train | merged |
| #1035 | Cursor/Grok | full (no label) | green | 0 | #647 #992 | high | train | merged |
| #1037 | Cursor/Grok | full (no label) | green | 1 | #992 #1026 | high | train | merged |
| #1040 | Claude | full (no label) | green | 0 | - | medium | train | merged |
| #1041 | Claude | full (no label) | red | 0 | #1034 #1035 | high | needs work | CI red (MySQL dialect) |
| #1042 | Claude | full (no label) | red | 0 | - | high | needs work | merged then reverted: abstain built outside build_abstain |
| #1044 | Cursor/Grok | full (no label) | green | 0 | #1034 #1043 | high | train | merged; DISAGREE posted, rule 16 gap fixed on the train |
| #1045 | Cursor/Grok | full (no label) | green | 2 | #1034 #1043 | high | train | merged; DISAGREE posted, rule 16 gap fixed on the train |
| #1046 | Cursor/Grok | full (no label) | green | 0 | - | high | founder decision | connectors that call external endpoints; also conflicts in StudioPage |
| #1047 | Cursor/Grok | full (no label) | green | 0 | - | high | train | merged |
| #1048 | Cursor/Grok | full (no label) | green | 0 | #1042 #1043 | high | train | merged |
| #1049 | Cursor/Grok | full (no label) | green | 0 | - | medium | train | merged |
| #1050 | Cursor/Grok | full (no label) | green | 0 | - | high | train | merged |
| #1051 | Cursor/Grok | full (no label) | green | 0 | #1034 #1046 | high | train | merged |
| #1052 | Cursor/Grok | full (no label) | green | 1 | #1043 | medium | train | merged |
| #1053 | unclear | full (no label) | red | 1 | - | high | needs work | CI red, envelope conflict |
| #1056 | Claude | full (no label) | green | 1 | #3 | low | needs work | test file conflicts |
| #1060 | Claude | full (no label) | green | 0 | - | medium | train | merged |
| #1061 | Claude | full | green | 0 | #1013 #1026 | high | train | merged; conflict with #925 resolved in plain_path |
| #1062 | Claude | full | green | 0 | #1061 | high | train | merged |
| #1063 | Claude | full (no label) | green | 0 | - | high | train | merged |
| #1065 | Claude | full (no label) | green | 0 | - | high | train | merged, newest head |
| #1066 | Claude | full | green | 0 | - | high | train | merged, newest head |
| #1064 | Claude | full (no label) | red | 0 | #1061 | high | train | merged |

## Issues (166 open at the start)

- Closed, fix in main and its test run on 1d378c78 (20): #258 #260 #262 #289 #297 #301 #347 #348 #377 #386 #387 #517 #520 #524 #527 #540 #692 #755 #894 #919.
- Fixed on the train, open until it merges: #897, #917, #976.
- Everything else stays open with no new comment. Not every open issue was reproduced.

## Founder questions

1. May DMS hold an Anthropic API key for the fallback hop (#1024)?
2. Do we ship a Python code sandbox after a security review (#999)?
3. Should a forecast get its own badge in the answer envelope (#713)?
4. Turn on the parsed-nothing guard `DMS_PARSE_COVERAGE` (#947)?
5. Do SCIM and in-app sign-in (#672, #601) go in?
6. Pay for the held-out and DeepSeek eval runs (#854, #860)?
7. Publish the DMS images (#826, and `dms-api` plus `studio:` on merge)? Manual run only until you say.
8. Allow connectors that call outside endpoints (#1046)?
9. Should organisation and institution names stop being masked? HARNESS-PRECISION-01 (#1030, in via #1061) added that exemption. The train masks them as main does until you decide.

## Merge order (tier:full is serial, each needs a CLEAR and an opposite-family AGREE on its exact head)

1. Safety fixes first: #925, #927, #928, #935, #979, #964, #955.
2. Other Claude fixes: #890, #915, #914, #930, #933, #934, #942, #943, #945, #949, #984, #985, #1020, #1021, #849.
3. Harness: #1061, then #1063, #1064, #1062, #1065, #1066, #1060.
4. Default-off Cursor features: #1034, #1035, #1037, #1040, #1047, #1048, #1049, #1050, #1051, #819, #1052, then #1044 and #1045 with the rule 16 commit.

Or merge #1067 once as a whole, after one AGREE from a non-Claude reviewer on its head. The conflict fixes exist only on #1067, so merging PRs one by one means redoing them.

## Fixed after the fresh verifier's review

- Gated rows (workflows recommend, board deck, skills, steward preview) are masked by source column. An output that cannot be traced is masked (PII-LINEAGE-02).
- Removed train-added rules that read the question's words: `projection_trim_reason` (#1030), `shape_reason` (HARNESS-SHAPE-01, #1061), the wider list and top-N regexes, and the narrower PII ask refusal.
- Skill proof compares whole figures. Run history needs a Space and passes the gate.
- `dms-api` and `studio:` images publish by manual run only.
- People-map entries no longer count as a data grant.
- Merged the newer heads of #1062, #1063, #1065.

## Correction and state after #1072

- Organisation names: the report said they were masked as before. They were not: the #1030 exemption stayed in `pii.py` and reached main with #1072. #1067 now restores the earlier masking. Merging it is the founder's choice to keep masking.
- Everything else under "Fixed after the fresh verifier's review" is on main through #1072, except the MySQL reading note, which main handles with one dialect parse.
- Shard 1 hit the 30 minute cap on 8f01f795 with no failing test. #1067 refreshes `scripts/ci_test_durations.json`; main does not have it yet.
- `tests/test_insight_asker_surface_01.py` can fail at random: it asserts `999` is absent from a body that holds a random table suffix. Not changed here.
- #1070 and #1071 are not included.

## Customer-visible changes that are on by default

- SQL from a caller, a skill or a workflow now passes the same join rule as chat, and personal source columns are masked. Some outputs that showed before are masked or refused.
- Chat prompt: return exactly the asked columns; write SQL from the schema and do not ask the person to name tables. It no longer says to state what is missing instead of guessing. A first reply with no SQL is sent back once.
- A total over a join that would count a row twice is refused.
- A `*_ending` date column stays visible.
- `/api/onto-readiness/*` and `/api/ml-insights/*` are mounted with no flag. Their sign-in and gate coverage was not reviewed.
- Compose points at OpenVault on port 5080.
- With `DMS_HARNESS_SEC=1`: a daily model-call limit, 200 by default.

## Review packs for a Grok or Cursor reviewer

| Group | Files | Risk | Try to break |
|---|---|---|---|
| Masking | `plain_path.py` (`_mask_cell`, `_Lineage`) | names or emails reach the model | aliases, CTE rename, concat, dotted output names, peek_sql, shape retry |
| Grants | `plain_levers.py`, `plain_path._is_granted` | a bare grant covers another schema | `hr.people` with a `people` grant, value hints |
| Flag values | `stated_values.py`, pick cards | one spelling counted as all | N/No/false/0 columns, "Yes" on a card |
| Caller SQL | `verified_queries.run_gated_sql`, `wiring.run_gated_sql` | fan-out figure on a card | joins, UNION, CTE self-join through skill runner and workflows |
| Harness | `plain_path.py` fan-out refusal, first-hop nudge, `prompts/plain` | a rule that writes the answer (DR-0012) | is each new check a limit, or does it steer one benchmark? |
| Output lineage | `output_lineage.py` | a personal value in an output it calls clean | correlated subqueries, lateral aliases, struct and list functions, schema-qualified names |
| Tag routes | `routes/ontology.py` | write before the gate | gate deny, flag off |
| New routes | `routes/writeback.py`, `universal_connectors.py` | not mounted in app.py; actor comes from a header | mount them and try to approve your own write |
| Upload lock | `lake_registry.py`, `app.py` | hang or wrong 409 | hold the warehouse during an upload |

## Not verified

One SQLite case behaves differently by host: without the DuckDB sqlite extension (offline install) a COUNT DISTINCT over a personal column is refused, with it the figure is served. No live model, no live stack, no Postgres control-plane tests. Full suite ran only in CI. The UI was not looked at. #1061/#1062 harness changes were not reviewed against DR-0012.
