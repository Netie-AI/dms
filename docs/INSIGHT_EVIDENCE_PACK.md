# Insight evidence pack

The insight evidence pack is the contract between DMS answers and the generators
(the deck engine and the app engine). One pack covers one Space and a list of
management questions. For each question it holds what was asked, the SQL that ran,
every result row, the figures the answer states, and the evidence that the figures
come from those rows. It can also include saved prediction runs.

You can build on the pack using only this page. You do not need to read DMS code.

Schema name `dms.insight_evidence_pack`, version `1.0.0`. The JSON Schema at the
end of this page is authoritative. `tests/test_insight_evidence_01.py` fails if it
differs from `PACK_SCHEMA` in `packages/executor/dms_executor/insight_evidence.py`.

## How to get one

The endpoint is behind `DMS_INSIGHT_EVIDENCE`, and only the exact digit `1` turns it
on. When the flag is off, the route is not mounted: you get a 404 and it does not
appear in the OpenAPI document.

```
POST /v1/insight-evidence/pack
{
  "space_id": "<space id>",
  "questions": ["What was revenue by quarter?", "..."],   // 1 to 20
  "ml_run_ids": ["<32 hex run id>"],                      // optional, 0 to 10
  "session_id": "insight-evidence",                       // optional
  "inline_full_rows": true                                // optional, default true
}
```

- The call is gated as `insight_evidence.pack` through Cortex F5 and fails closed:
  a deny, or no decision, is a 403. An unknown Space is a 404.
- Each question then goes through the same ask path as `POST /v1/chat/ask`. That
  includes its own `chat.ask` gate, the governance guards, and one ask-audit row.
  If one question fails, that question becomes an `error` answer and the rest of
  the pack is still built.
- Each `ml_run_ids` entry must be a modelling-studio run (`/v1/studio/ml/runs`)
  that the same actor started in the same Space. Any other run is a 404, and the
  pack is not built.
- The pack is checked against the schema before it is returned. A pack that fails
  the check is a 500 `insight_evidence_schema`. You never receive a pack that
  breaks this contract.

## Guarantees

1. **Full results.** `result.full.rows` holds every row of the result, read back
   from the DMS result store, which stores each executed result as Parquet with no
   injected LIMIT. Nothing is cut at 50, 1000 or any other count.
   `result.display_preview` is a separate block of the first 50 rows. It has
   `is_preview: true` and is only for display. Never compute from the preview.
2. **By reference for huge results.** With `inline_full_rows: false`,
   `full.rows` is `null`, `full.inline` is `false`, and `full.download` names the
   stored Parquet (`/v1/results/{id}/download?format=parquet`). The download is
   behind its own gate. `row_count`, `file_sha256` and the verdict still cover
   every row, so this is not a cut. Only the preview is masked in this mode, and
   `pack_rows_sha256` is `null`. The downloaded file is the stored result before masking.
   Check it with `verification.file_sha256`.
3. **Completeness is stated.** `full.complete` is `true` only when the rows came
   from the result store and the stored row count matched what was read. If an
   answer path served rows without a stored result, you get `source: "envelope"`
   and `complete: false`, and that answer is never `verified`.
4. **PII is masked.** Text, rows, figures and SQL use the same masking rules as the
   ask envelope (`dms_core.pii.mask_payload`). Any column the served answer had
   already masked stays masked in every row. Masked cells are tokens such as
   `DMSMASK_email_01`, and `result.masked_columns` lists the masked columns. The
   same value gets the same token everywhere in one answer.
5. **No secrets.** Every string passes the DMS secret redactor, which replaces
   bearer and provider-looking tokens with `[redacted]`. The pack holds no keys,
   credentials or connection strings.
6. **Dataset-agnostic.** DMS does not derive anything in the pack from column
   names, table names or question wording. A unit appears only when the answer
   stated it.

## Answer fields

| Field | Meaning |
|-------|---------|
| `status` | `answered`, `abstained` or `error` |
| `error_code` | A stable code when `status` is `error`, such as `live_ask_timeout` or `policy_denied`. Otherwise `null` |
| `answer_text` | The answer as served, masked |
| `sql` | The statement that produced the stored rows, masked |
| `served_sql` | The SQL the answer cited. When it differs from `sql`, the answer is `unverified` |
| `result.columns`, `result.dtypes` | Column order and types for the rows |
| `result.row_count` | The exact number of rows in the full result |
| `figures[]` | Each figure the answer states (see below) |
| `verification` | Checksums and the verdict (see below) |

### Figures

| Field | Meaning |
|-------|---------|
| `value` | The number, as the answer stated it |
| `unit` | The unit as stated in the answer, such as `MYR` or `%`, or `rows` for a row count. `null` when the answer stated no unit. DMS never guesses a unit |
| `unit_source` | `envelope`, `row_count` or `null` |
| `column`, `row_index` | The first cell in `full.rows` that backs the figure |
| `match` | `exact`, `rounded` (the cell rounded to the figure's decimals), `row_count`, or `null` when nothing backs it |
| `traced` | `true` when `match` is not `null` |

## Verification

| Field | Meaning |
|-------|---------|
| `row_count`, `row_count_verified` | The stored count, and whether every stored row was read back |
| `stored_sha256` | The result-set hash recorded when the SQL ran, before masking. It is equal across re-runs of the same SQL on the same data |
| `file_sha256`, `file_sha256_verified` | The sha256 of the stored Parquet bytes, re-hashed when the pack was built |
| `pack_rows_sha256` | The hash of `result.columns` and `full.rows` exactly as they appear in this pack, after masking. `null` when the rows are by reference (`inline_full_rows: false`); use `file_sha256` then |
| `full_result_inline` | `true` when `full.rows` is inline and complete |
| `judge.verdict` | `verified`, `unverified`, `abstained` or `error` |
| `judge.reasons` | Why the answer is not `verified`. Possible reasons: `no_stored_result`, `stored_result_missing`, `file_checksum_mismatch`, `row_count_mismatch`, `served_rows_exceed_stored`, `sql_differs_from_served`, `figure_not_traced:<ids>`, `demo_fallback`, or the error code |
| `judge.badge`, `judge.abstained`, `judge.abstain_reason` | As DMS served them |

An answer is `verified` only when all of these hold:

- it was not abstained;
- its full result came from the store, and the count and file hash match;
- the SQL that ran is the SQL the answer cited;
- every figure is backed by a cell, or is the row count;
- it was not a demo fallback.

**Generators should show only `verified` figures as facts.**

### Checksum algorithm (`pack_rows_sha256`)

```
h = sha256()
h.update(json(columns))                 # compact: separators (",", ":")
for row in rows:                        # result order
    h.update(b"\n")
    h.update(json([row[c] for c in columns]))   # compact, ensure_ascii=False, UTF-8
hex = h.hexdigest()
```

Python reference: `json.dumps(x, separators=(",", ":"), ensure_ascii=False, default=str)`.
For `columns` itself, `ensure_ascii` is left at its default (true). Recompute this
from the pack and compare. If one cell changes, the hash changes.

### `content_sha256`

`content_sha256` is the sha256 of the canonical JSON of `schema_version`, `space`,
`questions`, `answers` and `predictions`, using `sort_keys`, compact separators and
`ensure_ascii=False`. It leaves out `pack_id`, `generated_at` and
`content_sha256` itself. Two packs built from the same answers have equal
`content_sha256` values.

## Predictions

Each `predictions[]` entry is a saved modelling-studio run. It carries:

- `task`, `proven_solution`, `winner` and `baseline`;
- `result_metric` and `baseline_metric` from the held-out split;
- `row_count`, the grouped rows the model was fitted on;
- `forward` for a forecast: `horizon`, `predicted`, and the `low` and `high` bands;
- `backtest`;
- `models[]` (`name`, `held_out`);
- `sql_sha256` of the planning SQL;
- `insights`, the model's paragraph.

It never contains source rows. Show `proven_solution: true` as proven. Any other
value means the model did not beat its baseline on held-out data.

## Schema (JSON Schema 2020-12)

<!-- schema:begin -->
```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://netie.ai/schemas/dms/insight_evidence_pack/1.0.0",
  "title": "DMS insight evidence pack",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "schema",
    "schema_version",
    "pack_id",
    "generated_at",
    "space",
    "questions",
    "answers",
    "predictions",
    "summary",
    "content_sha256"
  ],
  "properties": {
    "schema": {
      "const": "dms.insight_evidence_pack"
    },
    "schema_version": {
      "const": "1.0.0"
    },
    "pack_id": {
      "type": "string"
    },
    "generated_at": {
      "type": "string"
    },
    "space": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "id",
        "name"
      ],
      "properties": {
        "id": {
          "type": "string"
        },
        "name": {
          "type": [
            "string",
            "null"
          ]
        }
      }
    },
    "questions": {
      "type": "array",
      "items": {
        "type": "string"
      }
    },
    "answers": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "index",
          "question",
          "status",
          "error_code",
          "answer_id",
          "audit_id",
          "badge",
          "answer_text",
          "sql",
          "served_sql",
          "result",
          "figures",
          "verification"
        ],
        "properties": {
          "index": {
            "type": "integer",
            "minimum": 0
          },
          "question": {
            "type": "string"
          },
          "status": {
            "enum": [
              "answered",
              "abstained",
              "error"
            ]
          },
          "error_code": {
            "type": [
              "string",
              "null"
            ]
          },
          "answer_id": {
            "type": [
              "string",
              "null"
            ]
          },
          "audit_id": {
            "type": [
              "string",
              "null"
            ]
          },
          "badge": {
            "type": [
              "string",
              "null"
            ]
          },
          "answer_text": {
            "type": "string"
          },
          "sql": {
            "type": [
              "string",
              "null"
            ]
          },
          "served_sql": {
            "type": [
              "string",
              "null"
            ]
          },
          "result": {
            "type": [
              "object",
              "null"
            ],
            "additionalProperties": false,
            "required": [
              "result_id",
              "columns",
              "dtypes",
              "row_count",
              "masked_columns",
              "full",
              "display_preview"
            ],
            "properties": {
              "result_id": {
                "type": [
                  "string",
                  "null"
                ]
              },
              "columns": {
                "type": "array",
                "items": {
                  "type": "string"
                }
              },
              "dtypes": {
                "type": "array",
                "items": {
                  "type": "string"
                }
              },
              "row_count": {
                "type": "integer",
                "minimum": 0
              },
              "masked_columns": {
                "type": "array",
                "items": {
                  "type": "string"
                }
              },
              "full": {
                "type": "object",
                "additionalProperties": false,
                "required": [
                  "complete",
                  "source",
                  "inline",
                  "rows",
                  "download"
                ],
                "properties": {
                  "complete": {
                    "type": "boolean"
                  },
                  "source": {
                    "enum": [
                      "result_store",
                      "envelope",
                      "none"
                    ]
                  },
                  "inline": {
                    "type": "boolean"
                  },
                  "rows": {
                    "type": [
                      "array",
                      "null"
                    ],
                    "items": {
                      "type": "object"
                    }
                  },
                  "download": {
                    "type": [
                      "string",
                      "null"
                    ]
                  }
                }
              },
              "display_preview": {
                "type": "object",
                "additionalProperties": false,
                "required": [
                  "is_preview",
                  "rows",
                  "rows_shown",
                  "of_row_count"
                ],
                "properties": {
                  "is_preview": {
                    "const": true
                  },
                  "rows": {
                    "type": "array",
                    "items": {
                      "type": "object"
                    }
                  },
                  "rows_shown": {
                    "type": "integer",
                    "minimum": 0
                  },
                  "of_row_count": {
                    "type": "integer",
                    "minimum": 0
                  }
                }
              }
            }
          },
          "figures": {
            "type": "array",
            "items": {
              "type": "object",
              "additionalProperties": false,
              "required": [
                "id",
                "label",
                "value",
                "unit",
                "unit_source",
                "column",
                "dtype",
                "row_index",
                "match",
                "traced"
              ],
              "properties": {
                "id": {
                  "type": "string"
                },
                "label": {
                  "type": "string"
                },
                "value": {
                  "type": [
                    "number",
                    "string",
                    "null"
                  ]
                },
                "unit": {
                  "type": [
                    "string",
                    "null"
                  ]
                },
                "unit_source": {
                  "enum": [
                    "envelope",
                    "row_count",
                    null
                  ]
                },
                "column": {
                  "type": [
                    "string",
                    "null"
                  ]
                },
                "dtype": {
                  "type": [
                    "string",
                    "null"
                  ]
                },
                "row_index": {
                  "type": [
                    "integer",
                    "null"
                  ],
                  "minimum": 0
                },
                "match": {
                  "enum": [
                    "exact",
                    "rounded",
                    "row_count",
                    null
                  ]
                },
                "traced": {
                  "type": "boolean"
                }
              }
            }
          },
          "verification": {
            "type": "object",
            "additionalProperties": false,
            "required": [
              "row_count",
              "row_count_verified",
              "stored_sha256",
              "file_sha256",
              "file_sha256_verified",
              "pack_rows_sha256",
              "full_result_inline",
              "figures_total",
              "figures_traced",
              "judge"
            ],
            "properties": {
              "row_count": {
                "type": [
                  "integer",
                  "null"
                ],
                "minimum": 0
              },
              "row_count_verified": {
                "type": "boolean"
              },
              "stored_sha256": {
                "type": [
                  "string",
                  "null"
                ],
                "pattern": "^[0-9a-f]{64}$"
              },
              "file_sha256": {
                "type": [
                  "string",
                  "null"
                ],
                "pattern": "^[0-9a-f]{64}$"
              },
              "file_sha256_verified": {
                "type": "boolean"
              },
              "pack_rows_sha256": {
                "type": [
                  "string",
                  "null"
                ],
                "pattern": "^[0-9a-f]{64}$"
              },
              "full_result_inline": {
                "type": "boolean"
              },
              "figures_total": {
                "type": "integer",
                "minimum": 0
              },
              "figures_traced": {
                "type": "integer",
                "minimum": 0
              },
              "judge": {
                "type": "object",
                "additionalProperties": false,
                "required": [
                  "verdict",
                  "reasons",
                  "badge",
                  "abstained",
                  "abstain_reason"
                ],
                "properties": {
                  "verdict": {
                    "enum": [
                      "verified",
                      "unverified",
                      "abstained",
                      "error"
                    ]
                  },
                  "reasons": {
                    "type": "array",
                    "items": {
                      "type": "string"
                    }
                  },
                  "badge": {
                    "type": [
                      "string",
                      "null"
                    ]
                  },
                  "abstained": {
                    "type": [
                      "boolean",
                      "null"
                    ]
                  },
                  "abstain_reason": {
                    "type": [
                      "string",
                      "null"
                    ]
                  }
                }
              }
            }
          }
        }
      }
    },
    "predictions": {
      "type": "array",
      "items": {
        "type": "object",
        "required": [
          "run_id",
          "status",
          "question",
          "models",
          "sql_sha256",
          "task",
          "proven_solution",
          "winner",
          "baseline",
          "result_metric",
          "baseline_metric",
          "row_count",
          "forward",
          "backtest",
          "insights",
          "reason"
        ],
        "properties": {
          "run_id": {
            "type": "string"
          },
          "status": {
            "type": "string"
          },
          "question": {
            "type": "string"
          },
          "models": {
            "type": "array",
            "items": {
              "type": "object"
            }
          },
          "sql_sha256": {
            "type": [
              "string",
              "null"
            ]
          },
          "task": {
            "type": [
              "string",
              "null"
            ]
          },
          "proven_solution": {
            "type": [
              "boolean",
              "null"
            ]
          },
          "winner": {
            "type": [
              "string",
              "null"
            ]
          },
          "baseline": {
            "type": [
              "string",
              "null"
            ]
          },
          "result_metric": {
            "type": [
              "object",
              "null"
            ]
          },
          "baseline_metric": {
            "type": [
              "object",
              "null"
            ]
          },
          "row_count": {
            "type": [
              "integer",
              "null"
            ],
            "minimum": 0
          },
          "forward": {
            "type": [
              "object",
              "null"
            ]
          },
          "backtest": {
            "type": [
              "object",
              "null"
            ]
          },
          "insights": {
            "type": [
              "object",
              "array",
              "string",
              "null"
            ]
          },
          "reason": {
            "type": [
              "string",
              "null"
            ]
          }
        }
      }
    },
    "summary": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "questions",
        "verified",
        "unverified",
        "abstained",
        "errors",
        "predictions"
      ],
      "properties": {
        "questions": {
          "type": "integer",
          "minimum": 0
        },
        "verified": {
          "type": "integer",
          "minimum": 0
        },
        "unverified": {
          "type": "integer",
          "minimum": 0
        },
        "abstained": {
          "type": "integer",
          "minimum": 0
        },
        "errors": {
          "type": "integer",
          "minimum": 0
        },
        "predictions": {
          "type": "integer",
          "minimum": 0
        }
      }
    },
    "content_sha256": {
      "type": "string",
      "pattern": "^[0-9a-f]{64}$"
    }
  }
}
```
<!-- schema:end -->
