"""Flag off is byte-equal to main on the 73-ask set, shadow fields included.

The stub binds the session, then runs one canned SELECT. Several asks
serve L2 from that SQL. Planted and pre-gate asks abstain. The stub
does not route on question words.

Wall-clock fields are placeholders. Every other key and value is
compared, including ``served_check_shadow``. A key main does not send
fails the test. The ROUTE-STAMP-01 keys (``served_route`` and
``ladder_rung``) and the DMS-CALIB-01 ``confidence`` object are
removed before the compare; ``plan_origin``, ``served_model`` and
``abstain_reason`` stay compared.

Against main 57d85c52, as_of stays masked. ``checker_version`` is not
masked: it may differ, it must equal the sha256 of the current
``sql_grounds.py``, and it is the only field that may differ.

The fixture bytes were captured from ce08153, then plan_origin was set
to generate_sql on model-SQL abstains that left the origin empty. That
origin is what stops an ontology_plan abstain beside a served model from
reading as a compile. checker_version is the sha256 of sql_grounds.py,
which now reads SERVING_DIALECT. Every other field is that capture.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import Manifest, QueryResult
from dms_executor import Executor, sql_grounds
from dms_executor.demo_warehouse import connect_file, ensure_demo_warehouse
from dms_executor.manifest import ManifestMinter, SessionAcl
from gold_leak_keyed import assert_not_fixture_served, fixture_keyed

_FIXTURE = Path(__file__).resolve().parents[0] / "fixtures" / "c_loop_b" / "flag_off_main.json"
_BASELINE = "ce08153c7f74418db33a38c0372d675e567d7040"
# Main 57d85c52 fixture. Swapping the live checker hash back to this value
# reproduces that file byte for byte. The grant check does not own the stamp.
_MAIN_CHECKER = "5d5a8179d2938cfe57d30ebda7004e400ea86653aeba391244c252d7f1281d61"
_MAIN_FIXTURE_SHA = "f08f02b5dc200e355a96d812a0cc36a6a5364462b7bedca87684eca12dc275f9"
_CHECKER_FIELD = "served_check_shadow.checker_version"
_SQL = "SELECT location_code FROM locations WHERE is_cold_storage = TRUE"
_CLOCK = {
    "as_of",
    "engine_as_of",
    "engine_as_of_after",
    "engine_timezone",
    "engine_timezone_after",
}


def _questions() -> list[str]:
    root = Path(__file__).resolve().parents[1]
    questions_path = root / "tests/fixtures/curated_ceo/questions.yaml"
    pack = yaml.safe_load(questions_path.read_text(encoding="utf-8"))
    out = [str(row["question"]) for row in pack["questions"]]
    out.extend(
        [
            "List chemicals in inventory",
            "What chemicals do we have in stock?",
            "top 5 SKUs by sales",
            "show the five best-selling SKUs",
            "top 3 categories by value",
            "show top 3 categoty sales",
            "which supplier audits are overdue",
            "what's the freight cost by destination",
            "what's the bottom three categories by stock value",
            "which three categories are sitting on the least inventory value",
            "give me the lowest five categories by stock value",
            "the three cheapest categories by stock",
            "who is the third-lowest category by stock value",
            "are there any chemicals expiring in November 2026",
            "can you list the chemicals we carry",
            "show me our top five SKUs by sales",
            "top 3 categoty by value",
            "which supplier audits are overdue",
            "what's freight looking like by destination",
            "how many florbs did wibble sell last quarter",
            "what is the meaning of life for this warehouse",
        ]
    )
    return out


def _norm(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for key, val in obj.items():
            name = str(key)
            if name in _CLOCK and isinstance(val, str):
                out[name] = "CLOCK"
            else:
                out[name] = _norm(val)
        return out
    if isinstance(obj, list):
        return [_norm(v) for v in obj]
    if isinstance(obj, float):
        return round(obj, 6)
    return obj


def _freeze(env: dict[str, Any]) -> dict[str, Any]:
    frozen = json.loads(json.dumps(_norm(env), sort_keys=True, default=str))
    assert isinstance(frozen, dict)
    return frozen


# New in ROUTE-STAMP-01. Main never sends them. Nothing else is masked.
# Route stamps are ROUTE-STAMP-01. run_id is RUNID-SURFACE-01: the SQL submit's
# Cortex run id, added after this capture.
_NEW_ROUTE_KEYS = frozenset({"served_route", "ladder_rung", "run_id", "confidence"})


def _drop_new_route_keys(env: dict[str, Any]) -> dict[str, Any]:
    return {key: item for key, item in env.items() if key not in _NEW_ROUTE_KEYS}


#: SERVED-ATTR-02 (dms#305): a generate leg names the model Cortex sent, or
#: says why it cannot. Dropped only where main's leg lacks the key.
_LEG_ATTR_KEYS = frozenset({"served_model", "served_provider", "served_reason"})


def _drop_added_leg_attr(env: dict[str, Any], main: dict[str, Any]) -> dict[str, Any]:
    legs = env.get("generate_legs")
    main_legs = (main.get("generate_legs") or {}).get("legs") or []
    if not isinstance(legs, dict) or not isinstance(legs.get("legs"), list):
        return env
    kept = []
    for i, leg in enumerate(legs["legs"]):
        base = main_legs[i] if i < len(main_legs) and isinstance(main_legs[i], dict) else {}
        if isinstance(leg, dict):
            leg = {k: v for k, v in leg.items() if k not in _LEG_ATTR_KEYS or k in base}
        kept.append(leg)
    return {**env, "generate_legs": {**legs, "legs": kept}}


def _extra_keys(main: Any, got: Any, path: str = "") -> list[str]:
    """Keys present on got that main never sends. Values are ignored."""
    found: list[str] = []
    if isinstance(main, dict) and isinstance(got, dict):
        for key in got:
            here = f"{path}.{key}" if path else str(key)
            if key not in main:
                found.append(here)
            else:
                found.extend(_extra_keys(main[key], got[key], here))
    elif isinstance(main, list) and isinstance(got, list):
        for index, (left, right) in enumerate(zip(main, got, strict=False)):
            found.extend(_extra_keys(left, right, f"{path}[{index}]"))
    return found


def _changed_fields(left: Any, right: Any, path: str = "") -> list[str]:
    """Paths whose values differ. Clock fields stay masked. checker_version does not."""
    if isinstance(left, dict) and isinstance(right, dict):
        found: list[str] = []
        for key in sorted(set(left) | set(right)):
            here = f"{path}.{key}" if path else str(key)
            if key not in left or key not in right:
                found.append(here)
                continue
            if key in _CLOCK:
                continue
            found.extend(_changed_fields(left[key], right[key], here))
        return found
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return [path or "$"]
        found = []
        for index, (a, b) in enumerate(zip(left, right, strict=True)):
            found.extend(_changed_fields(a, b, f"{path}[{index}]"))
        return found
    if left != right:
        return [path or "$"]
    return []


class _Cortex:
    def __init__(self, db: Path) -> None:
        self._db = db

    def compute_insights(self, question: str, **_kwargs: Any) -> dict[str, Any]:
        del question
        return {
            "phase": "generate",
            "query_sql": _SQL,
            "served_model": "stub-model",
            "served_provider": "stub-provider",
            "ov_key_id": "ovk-stub",
            "generative": {"sql": _SQL, "ok": True, "stamp": {"impl": "stub"}},
        }

    def submit(self, req: Any) -> QueryResult:
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind == "session_bind":
            return QueryResult(ok=True, status="bound", run_id="run_flag_bind")
        body = getattr(req, "body", None)
        sql = str(body.get("sql") or "") if isinstance(body, dict) else ""
        con = connect_file(self._db)
        try:
            cur = con.execute(sql)
            cols = [str(c[0]) for c in (cur.description or [])]
            rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
            rows.sort(key=lambda row: json.dumps(row, sort_keys=True, default=str))
        finally:
            con.close()
        return QueryResult(ok=True, status="ok", run_id="run_flag", output={"rows": rows})

    def ledger_append(self, _req: LedgerAppendRequest) -> LedgerAppendResponse:
        return LedgerAppendResponse(entry_id="led_flag", hash="hash_flag")

    def ask(self, req: AskRequest) -> AskResponse:
        del req
        return AskResponse(
            answer="There are 5 locations.",
            badge="certified",
            sql_used="SELECT COUNT(*) AS location_count FROM locations",
            rows=[{"location_count": 5}],
            audit_id="aud_flag",
            route="sql",
        )


def _executor(db: Path) -> Executor:
    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-09-26T00:00:00+00:00",
            expires_at="2026-09-26T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    minter.mint_manifest = _mint  # type: ignore[method-assign]
    minter.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    minter.close = lambda: None  # type: ignore[method-assign]
    minter.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    return Executor(cortex=_Cortex(db), minter=minter, warehouse_path=db)  # type: ignore[arg-type]


def _flags_off(monkeypatch: pytest.MonkeyPatch | None = None) -> None:
    names = (
        "DMS_CLOOP_B",
        "DMS_LANE_ONTOLOGY_RANKED",
        "DMS_LANE_BRONZE_SHEET",
        "DMS_SERVED_ATTR_DIAG",
        "DMS_CCA_CASCADE",
        "DMS_HARNESS_ASK_PATHS",
    )
    if monkeypatch is None:
        for name in names:
            os.environ.pop(name, None)
        os.environ["DMS_DEMO_FALLBACK"] = "0"
        return
    for name in names:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")


def run_envelopes(db: Path) -> list[dict[str, Any]]:
    exe = _executor(db)
    rows: list[dict[str, Any]] = []
    for question in _questions():
        env = exe.live_ask(question, session_id="ses_flag")
        rows.append({"question": question, "envelope": _freeze(env)})
    return rows


def test_flag_off_envelopes_match_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags_off(monkeypatch)
    assert os.environ.get("DMS_CLOOP_B") is None
    db = tmp_path / "flag.duckdb"
    ensure_demo_warehouse(db)
    golden = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    assert golden["baseline"] == _BASELINE
    expected = golden["asks"]
    source = Path(sql_grounds.__file__).resolve().read_bytes()
    live_hash = hashlib.sha256(source).hexdigest()
    fixture_bytes = _FIXTURE.read_bytes()
    assert live_hash.encode() in fixture_bytes
    main_bytes = fixture_bytes.replace(live_hash.encode(), _MAIN_CHECKER.encode())
    assert hashlib.sha256(main_bytes).hexdigest() == _MAIN_FIXTURE_SHA
    main_asks = json.loads(main_bytes)["asks"]
    got = run_envelopes(db)
    assert len(got) == len(expected) == len(main_asks) == 73
    l2 = 0
    abstain = 0
    canned = 0
    version_diffs = 0
    extras_all: list[tuple[str, list[str]]] = []
    keyed = {
        i
        for i, row in enumerate(expected)
        if fixture_keyed(row["envelope"], row["question"])
    }
    # 22 of the 73 captures read the scoring fixture (GOLD-LEAK-01).
    assert len(keyed) == 22, sorted(keyed)
    for index, question in enumerate(_questions()):
        main = expected[index]["envelope"]
        env = _drop_added_leg_attr(_drop_new_route_keys(got[index]["envelope"]), main)
        assert expected[index]["question"] == question
        if index in keyed:
            assert_not_fixture_served(question, env, main)
            continue
        extras = _extra_keys(main, env)
        if extras:
            extras_all.append((question, extras))
    assert extras_all == [], extras_all
    for index, question in enumerate(_questions()):
        main = expected[index]["envelope"]
        env = _drop_added_leg_attr(_drop_new_route_keys(got[index]["envelope"]), main)
        if index in keyed:
            continue
        assert env == main, question
        shadow = env.get("served_check_shadow")
        if isinstance(shadow, dict) and "checker_version" in shadow:
            assert shadow["checker_version"] == live_hash, question
        changed = _changed_fields(main_asks[index]["envelope"], env)
        bad = [path for path in changed if path != _CHECKER_FIELD]
        assert bad == [], (question, bad)
        if _CHECKER_FIELD in changed:
            version_diffs += 1
        if env.get("badge") == "L2_VALIDATED":
            l2 += 1
        if env.get("abstained") is True:
            abstain += 1
        sql_used = str(env.get("sql_used") or "")
        if env.get("badge") == "L2_VALIDATED" and "is_cold_storage" in sql_used:
            canned += 1
    assert any("served_check_shadow" in row["envelope"] for row in got)
    assert version_diffs >= 1, version_diffs
    assert l2 >= 5, l2
    assert abstain >= 1, abstain
    assert canned >= 3, canned


def _capture(dest: Path) -> None:
    import tempfile

    _flags_off()
    with tempfile.TemporaryDirectory() as raw:
        db = Path(raw) / "flag.duckdb"
        ensure_demo_warehouse(db)
        rows = run_envelopes(db)
    badges: dict[str, int] = {}
    for row in rows:
        badge = str(row["envelope"].get("badge"))
        badges[badge] = badges.get(badge, 0) + 1
    payload = {"baseline": _BASELINE, "asks": rows}
    dest.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"n": len(rows), "badges": badges, "out": str(dest)}))


if __name__ == "__main__":
    _capture(Path(sys.argv[1]) if len(sys.argv) > 1 else _FIXTURE)
