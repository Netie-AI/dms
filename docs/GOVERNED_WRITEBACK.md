# Governed write-back (NL-113)

Foundry-style operational write-back behind `DMS_GOVERNED_WRITEBACK`. Off unless
the value is the exact digit `1`. With the flag off, the router is not mounted
and behaviour is unchanged.

This is a DMS harness around a write: the model may draft an `ActionSpec` from
plain language; DMS validates the JSON against the target schema, previews a
dry-run diff, tests a sandbox copy, enforces a blast-radius policy, requires a
human confirmation token, snapshots affected rows, applies, verifies, and can
roll back in one step. Every step is appended to a file-backed SHA-256 hash
chain. This ledger is not the Cortex product ledger (`packages/ledger`); it is
local JSONL under `DMS_WRITEBACK_DIR`.

## Flag

| Name | On | Default |
|------|----|---------|
| `DMS_GOVERNED_WRITEBACK` | exact digit `1` | off |
| `DMS_WRITEBACK_DIR` | directory for actions, snapshots, confirmations, `ledger.jsonl` | required when on |

## Mount (not applied in this PR)

`apps/api/dms_api/app.py` is not edited here. Coordinated later:

```python
from dms_api.routes import writeback as writeback_routes
writeback_routes.mount_if_enabled(app)
```

`mount_if_enabled` returns True only when the flag is `1`.

## Lifecycle

`draft -> dry_run -> sandbox_tested -> policy_checked -> confirmed -> applied -> (rolled_back)`

1. **Draft.** `ActionSpec`: target, operations (`insert` / `update` / `delete` /
   `upsert`), selector, changes, reason, requested_by. Optional `plain_text`
   goes to the pure-AI planner. Model output is validated structurally against
   the target schema and is never executed directly.
2. **Dry-run.** Before/after for every affected record. No write. Returns
   counts, sample diffs, affected fields, `diff_sha256`.
3. **Sandbox.** Apply to a clone (in-memory copy or SQLite temp file). Verify
   post-conditions. The real target is not touched.
4. **Policy.** Deterministic blast-radius: `max_rows`, optional `max_spend` on a
   named numeric field, `allowed_targets`, `allowed_operations`, `deny_delete`.
5. **Confirm.** Token bound to `action_id + diff_sha256 + policy result +
   expiry`. Single use. A changed diff invalidates the token.
6. **Snapshot.** Exact before-state of affected records (and etags) with
   `snapshot_sha256`, before any write.
7. **Apply.** Write, re-read, verify against the preview. Mismatch restores the
   snapshot and appends `apply_mismatch`.
8. **Rollback.** One call restores the snapshot. Restored hash must equal
   `snapshot_sha256`. If the target changed after apply, refuse unless `force`
   from an authorised actor.

## Planner hops

Meaning is the model's job. Provider order:

1. NAS Claude Code Sonnet shim (`dms_core.ov_chat.post_chat`, local CLI shim) —
   `hop=shim`
2. Claude API (Sonnet) via `post_chat` / OpenVault routing — `hop=claude_api`
   (keys stay in OpenVault; never logged)
3. Cursor shim (`post_chat`, local) — `hop=cursor_shim`

Each result records `provider`, `model`, `hop`, `fallback_used`,
`prompt_sha256`, `response_sha256`, `latency_ms`. If every hop fails: typed
`harness_failed`. No keyword fallback. Raw rows are not sent unless
`include_samples` is true (masked strings).

## API (`/v1/writeback`)

- `POST /actions`
- `POST /actions/{id}/dry-run`
- `POST /actions/{id}/sandbox`
- `POST /actions/{id}/policy-check`
- `POST /actions/{id}/confirm` (returns token once; not stored in the ledger)
- `POST /actions/{id}/apply` (token required)
- `POST /actions/{id}/rollback`
- `GET /actions/{id}`
- `GET /ledger/verify`

Mutation routes call `compliance_gate` then `enforce`.

## Ledger

Append-only JSONL. Each entry: `seq`, `ts`, `actor`, `action_id`, `event`,
`payload_sha256`, `prev_hash`, `entry_hash = sha256(prev_hash + canonical JSON
without entry_hash)`. `verify()` recomputes the chain and reports the first
broken `seq`. No secrets in entries.

## Tests

```
DMS_SKIP_CONTROL_PLANE_TESTS=1 python -m pytest tests/test_governed_writeback_nl113.py -q -p no:cacheprovider
```

Offline only. No network, no real credentials.
