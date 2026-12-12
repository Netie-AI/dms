# EX suite (BIRD 98 and Spider 2.0-Lite SQLite 135)

EX-SUITE-01. One command. Measurement only. Not a product change and not a
score to quote as PASS.

The live corpora are loaded at run time and are never committed. `--dry-run`
uses a two-question sqlite fixture in a temp dir.

## Flag

`DMS_EX_SUITE` defaults off. Only the digit `1` turns a live run on. Off, the
command sends no ask and writes no artifact. `--dry-run` does not need the
flag. This flag does not sit on `POST /v1/chat/ask`.

## Command

```
python scripts/bench/ex_suite/__main__.py --dry-run

DMS_EX_SUITE=1 python scripts/bench/ex_suite/__main__.py \
    --dataset bird98 \
    --questions /data/mini_dev_sqlite.json \
    --db-root /data/bird_sqlite \
    --spaces /data/spaces.json \
    --out .tmp/ex --runs 3

DMS_EX_SUITE=1 python scripts/bench/ex_suite/__main__.py \
    --dataset spider2_lite_sqlite \
    --root /data/spider2-lite \
    --spaces /data/spaces.json \
    --out .tmp/ex --runs 3
```

`--runs` defaults to 3. `--limit N` is smoke and is not a dataset score. A
BIRD file that is not the 98 ids 0 through 97 is refused unless `--limit` is
set. A Spider sqlite slice that is not 135 scored questions is refused the
same way.

There is no default host.

## Arms

Both arms use the same questions. `pass` stays false. `target` is null.

`dms` posts `{"question", "space_id"}` to `/v1/chat/ask`. `DMS_API_BASE` is
required. Gold EX executes `sql_used` read-only on the source sqlite file.

`baseline` is one shot on the pluggable model endpoint: schema text plus three
sample rows, then the question. The returned SQL is executed on the same
source file and graded by the same EX function.

## Model endpoint

Set these. The key value is never printed and is not stored on the artifact.

```
DMS_BENCH_MODEL_URL       OpenAI-compatible or Anthropic-compatible base URL
DMS_BENCH_MODEL_KIND      openai | anthropic
DMS_BENCH_MODEL_KEY_ENV   name of the env that holds the key
DMS_BENCH_MODEL           model id for the baseline arm only
```

DMS does not send a provider or a model id on `/v1/chat/ask`. OpenVault still
routes the product path. Point that route at the same model you name for the
baseline arm.

## Score

Official EX is `set(predicted_rows) == set(gold_rows)`, the Mini-Dev
comparison. Column order is the tuple order. Duplicate rows collapse.

EX is reported as `x/N` and is never rounded up. Across runs the headline `x`
is the floor of the mean correct count. Each run is also printed as `x/N`.
The 95 percent interval is Student's t on the N run-level EX rates. One run
has no interval.

Latency p50 and p95 are nearest-rank seconds over every ask of that arm.

Tokens and cost are sums of numbers the endpoint already returned (`usage`).
Absent stays null. This runner does not invent a price.

Completeness is whether gold fetchall and predicted fetchall have the same
row count, and whether a DMS envelope was clipped (`truncated`, `row_cap_hit`,
or fewer envelope rows than fetchall).

The JSON and markdown store ids and counts. They do not store question text,
SQL, row values, or keys.

## 52 pack

This runner does not change the ask path. The stub 52 is the byte-identical
check if you also run grade52 on the same SHA.
