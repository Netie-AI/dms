# BIRD Mini-Dev: which release we measured, and what the 28 Oct 2026 update changed

Written 2026-12-17 (NL-105 lane 92). Read from the official pages on that date.
Question text, gold SQL and databases are not in this repo and are not quoted here.

## Answer in one paragraph

Our 100-question sample (the 23/100 and 33/100 scores) came from the **original
2024-06 official zip** (`minidev.zip`, Last-Modified 2024-06-20). Its
`mini_dev_sqlite.json` is byte-identical to the file under `/work/context/bird100/`
(sha256 `4ba5fa8d...0fc43b`). BIRD's **2026 update of 28 Oct 2026 changed both
questions and gold SQL**: only 13 of its 500 questions are word-for-word the same as
the 2025-07-04 release, and 11 of those 13 keep the same gold SQL. So scores on our
2024-06 sample are **not comparable** with the current Mini-Dev leaderboard. They line
up with the leaderboard's "BIRD Mini Dev Legacy" table, which BIRD says is not directly
comparable with the new one.

## Sources

| What | Link | What it says |
|---|---|---|
| BIRD site | https://bird-bench.github.io/ | "2026 update" announced Oct. 28, 2026: corrected annotations and replaced selected instances across SQLite, MySQL and PostgreSQL after community feedback and human-in-the-loop review. Earlier: re-upload Jul. 10, 2025 (three dialects); original release Jun. 27, 2024. Leaderboard reflects the 2026 update; a separate "Legacy" table holds the previous version and is not directly comparable. |
| Mini-Dev GitHub | https://github.com/bird-bench/mini_dev | Release history: 2025-07-04 data on Hugging Face as canonical; 2025-07-22 V2 (780 instances); 2026-10-28 corrected annotations and replaced instances. It does not list which ids changed. |
| Hugging Face dataset | https://huggingface.co/datasets/birdsql/bird_mini_dev | `data/` is the 2026 update (500 aligned ids per dialect, ids 0 to 499). `archive/bird_mini_dev_2025-07-04/` is the older release. Card text: clarified output contracts, corrected reference SQL, replaced instances, removed evidence that leaked schema links, query plans or answers. Repo last modified 2026-10-27T18:19:04Z per the HF API. |
| HF manifest | https://huggingface.co/datasets/birdsql/bird_mini_dev/blob/main/data/manifest.json | `release: "Mini-Dev 1024"`, `revision: colleague_review_fixes_20261025`, `annotations_modified: true`, 12 `owner_authorized_corrected_ids` (57, 62, 86, 101, 235, 258, 259, 260, 332, 383, 385, 389), 1500 queries run, 0 errors, 1500 non-empty. |
| Official zip (SQLite DBs) | https://bird-bench.oss-cn-beijing.aliyuncs.com/minidev.zip | Content-Length 800943648, Last-Modified 2024-06-20, ETag `7BEB6DAB11E65F0FDE563E644A1EA319`. |

**Date check.** The BIRD site says 28 Oct 2026. The HF card gives no date, and the HF
repo was last modified 27 Oct 2026 (UTC), the day before. I take the 28 Oct date from the
BIRD site and the GitHub page. I could not find a changelog of which ids changed.

## What I measured (hashes of what I fetched, 2026-12-17)

| File | sha256 | Size |
|---|---|---|
| `minidev.zip` (2024-06) | `cc48ba16838204e4e214512030cb572eeb5f7bcdd999bae4b9b6ff12ec13b92f` | 800943648 |
| `mini_dev_sqlite.json` (inside the zip; same as bird100) | `4ba5fa8de55856222f484d380d2ba872b380bf79d825de70478e2120cb0fc43b` | 278486 |
| HF `data/mini_dev_sqlite.jsonl` (2026 update) | `926af2a0d1b47e5d0d15a7aa8a34d4721007f4550a881555b6a89496b54a2606` | 471159 |
| HF `archive/.../mini_dev_sqlite-00000-of-00001.json` (2025-07-04) | `88ceb0710163cae46a256ecea8f0a8c98286599530b60587fda5c3cfe57d45d2` | 278513 |
| HF `data/manifest.json` | `66ddb0e39e4ee6a443abff8e8f915674ec1602a36e9f1c763f4750414bcf4611` | 2195 |

SQLite databases in the zip (`minidev/MINIDEV/dev_databases/<db>/<db>.sqlite`):

| db_id | sha256 | bytes |
|---|---|---|
| california_schools | `c0903eec662e63068fd1d14403d3d6c1d473287fc10c4356333ea58f878db983` | 11116544 |
| card_games | `c98bdb57fe7474da798b407785544b9af0daaad5d61fd21e2a73309493bc1227` | 261820416 |
| codebase_community | `92101be6d2a9f6adceea59d38f6d1c556087f9eea1432432a21268cb1348036d` | 481419264 |
| debit_card_specializing | `b3d149ad05746dbbe5116e229e17e18f09c39db43cf117d9ef3441753608b691` | 34635776 |
| european_football_2 | `f72f5c9b990371417288a67b27a02e601ef904d45525c2c9f7931fb01001c536` | 597754880 |
| financial | `d15d89cdb068a202b6f2b99342af44dffc1d52545b39ceaf62efdc0ba570101e` | 71294976 |
| formula_1 | `79770caf966707e35516fa566e24b40ae515c74ec1ec4631235245645b87b24d` | 22360064 |
| student_club | `eb89bcfe97eefa386a27904ec5aa15159811a7eac894ec659a36e48fa9f76b77` | 2641920 |
| superhero | `75e94a2c3236ee3bb2c01fb97a1c4b4c1c269bcefd4eab1d04be323d2d0825b1` | 237568 |
| thrombosis_prediction | `87583183c3dc472fba04de702965560a9d7c0a548836613f242317e0eeb83f00` | 7327744 |
| toxicology | `35ef27ae6bdfda530e125ed369666ac0abb8bc8c0bcc0ad09407f547ecb61a93` | 2678784 |

Files live in `/work/context/bird-minidev-full/` (outside the repo, never committed).

## Comparison results

Counts only, by script, no text quoted.

- **bird100 file vs the zip's file:** identical hash. 500 rows, but only **498 distinct
  `question_id`s**: ids 137 and 138 each appear twice (two different `financial`
  questions per id). The runner keyed on the id would score 498, not 500. The loader now
  renames the later row `137#2` / `138#2` (see "Runner changes").
- **bird100 vs HF 2025-07-04 archive (matched by `question_id`):** 0 differences in
  question, evidence, db_id or difficulty. Gold SQL differs on 2 rows by id (1322 in
  student_club, 879 in formula_1), after the archive fixed the repeated ids. So the
  2025-07-04 release is the 2024-06 set with a few SQL and id fixes.
- **bird100 (or 2025-07-04) vs the 2026 update:** the 2026 file renumbers ids to 0..499.
  Of 500 questions, **13** are verbatim the same as 2025-07-04, and **11** of those have
  the same gold SQL. **487 of the 2026 questions are not in the 2025-07-04 set.** The ids do not
  line up across the two files (2024-06 ids run 5 to 1533, 2026 ids run 0 to 499), so I
  matched by question text only.
- **Distribution moved.** 2026 per database: thrombosis_prediction 86, card_games 69,
  formula_1 55, superhero 50, california_schools 49, financial 46, student_club 37,
  toxicology 32, codebase_community 31, european_football_2 31, debit_card_specializing 14.
  2026 difficulty: challenging 460, moderate 32, simple 8. The 2024-06 set is simple 148,
  moderate 250, challenging 102 (the GitHub page's 30/50/20 split). The GitHub page still
  quotes the old per-database counts. A 2026 EX number is therefore a much harder mix.
- **Databases.** The zip holds the 2024-06 SQLite files. The HF repo ships no databases;
  it points at Docker Hub images (`3036197201/bird-mini-dev-sqlite`). I could not pull
  Docker images here (no docker allowed), so **I cannot confirm the 2026 questions are
  evaluated against the same SQLite bytes as the zip.** Do not run the 2026 file on
  the zip databases and quote the result as a 2026 score until the image is diffed.

## Which release the full run uses

The full 500 run uses the **2024-06 file inside the zip**, with the zip's databases:
it is the same release as our 23/100 and 33/100 scores, so the delta is real, and the
databases are provably the matching ones. The runner also loads the 2026 `.jsonl`
(`bench.bird.corpus.load_questions`), and the report pins the file hash and names the
release, so a later 2026 run is one flag away once the database question is settled.
Published scores must be matched to the release: pre-28-Oct-2026 papers and the
Legacy table use the older set; the live leaderboard uses 2026.

## Runner changes (scripts/bench/bird)

- `load_questions` reads `.json` and the 2026 `.jsonl`, and renames a repeated
  `question_id` (`137`, `137#2`) so all 500 are scored and resume cannot merge two rows.
- `bench.bird.report` builds the JSON and Markdown report: pinned file hash and release
  label, overall, per difficulty (simple, moderate, challenging), per database.
  Every id in the question file is in the denominator; a partial run shows `ran` of `n`
  and is `INCOMPLETE`. EX is the existing official set comparison (`bench.bird.ex`).
- Commands (flag `DMS_BIRD_HARNESS=1` for `run`):

```
python scripts/bench/bird/__main__.py run --arm dms --concurrency 2 \
  --questions $D/mini_dev_sqlite.json --db-root $D/dev_databases --spaces spaces.json \
  --out run.jsonl --report-json rep.json --report-md rep.md      # resumable: reruns skip done ids
python scripts/bench/bird/__main__.py report --jsonl run.jsonl --questions $D/mini_dev_sqlite.json \
  --report-json rep.json --report-md rep.md                      # rebuild from the JSONL
```

## Open items

1. Diff the Docker Hub SQLite image against the zip databases to decide whether 2026
   can run on the zip files.
2. Ask BIRD (or read the repo history) for the list of replaced ids; none is published
   in the places I could read.
