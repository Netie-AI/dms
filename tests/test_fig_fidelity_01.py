"""FIG-FIDELITY-01 (dms#508), part B: rendered figures match their rows; envelope E14.

Live @ ebe65ccd, Warehouse Ops, "Show shipment cost by destination": a green
L1_GOVERNED_METRIC whose text read ``total_cost_myr=1610511.DMSMASK_phone_01``
over a row holding 1610511.0500000012, printed float noise
(``1517620.660000002``), and said "Found 20 row(s)" over a listing of 12.
``assert_envelope_valid`` passed it.

Hard rules 10/10a: the answer-path cases go through POST /v1/chat/ask and
assert the rendered text and the returned rows, with ``assert_envelope_valid``.
Part A (the scanner guard in pii.py) is not in this file: masking is not
narrowed here, and the A4 cases below hold it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import Manifest, QueryResult
from dms_api.app import create_app
from dms_executor import Executor
from dms_executor.demo_pack import SHIPMENT_COST_Q, SHIPMENT_COST_SQL
from dms_executor.envelope import _close, assert_envelope_valid, build_answer_envelope
from dms_executor.manifest import ManifestMinter, SessionAcl
from fastapi.testclient import TestClient

WAREHOUSE_OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
_LIVE = Path(__file__).parent / "fixtures" / "fig_fidelity_01" / "q04_ops_shipment_cost.json"


def _saved() -> dict[str, Any]:
    return json.loads(_LIVE.read_text(encoding="utf-8"))


#: The 20 executed rows of the live answer, unmasked, exactly as Cortex returned them.
ROWS: list[dict[str, Any]] = _saved()["rows"]


@dataclass
class _RowsCortex:
    """Pack submit returns fixed rows: the governed metric as Cortex executed it live."""

    rows: list[dict[str, Any]]
    asks: list[AskRequest] = field(default_factory=list)
    submits: list[Any] = field(default_factory=list)

    def submit(self, req: Any) -> QueryResult:
        self.submits.append(req)
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind == "sql":
            return QueryResult(
                ok=True,
                status="ok",
                run_id="run_fig_fidelity",
                output={"rows": [dict(r) for r in self.rows]},
            )
        return QueryResult(ok=True, status="bound", run_id="run_fig_bind")

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        return LedgerAppendResponse(entry_id="led_fig", hash="hash_fig_not_entry")

    def ask(self, req: AskRequest) -> AskResponse:
        self.asks.append(req)
        return AskResponse(
            answer="Cannot answer from this Space.",
            badge="abstain",
            abstained=True,
            audit_id="aud_fig_miss",
            route="abstain",
        )


@pytest.fixture()
def warehouse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from dms_executor import demo_warehouse as dw
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    path = tmp_path / "fig.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    dw._SEEDED.clear()
    ensure_demo_warehouse(path)
    return path


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    m = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    monkeypatch.setattr(m, "mint_manifest", _mint)
    m.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    m.close = lambda: None  # type: ignore[method-assign]
    m.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    key = MagicMock()
    key.kid = "test-kid"
    key.sign.return_value = "dGVzdA"
    return m


def _ask(
    warehouse: Path,
    minter: ManifestMinter,
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], _RowsCortex]:
    from dms_api import settings as settings_mod
    from dms_executor.demo_grants import DemoSessionStore

    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    settings_mod.get_settings.cache_clear()
    cortex = _RowsCortex(rows=rows)
    app = create_app()
    app.state.ask_service = Executor(
        cortex=cortex,  # type: ignore[arg-type]
        minter=minter,
        warehouse_path=warehouse,
        session_store=DemoSessionStore(uploads=lambda: ()),
    )
    app.state.cortex = cortex
    r = TestClient(app).post(
        "/v1/chat/ask",
        json={
            "question": SHIPMENT_COST_Q,
            "space_id": WAREHOUSE_OPS,
            "session_id": "ses_fig_fidelity",
        },
    )
    assert r.status_code == 200, r.text
    return r.json(), cortex


def _listed(text: str) -> list[str]:
    return [line[4:] for line in text.split("\n") if line.startswith("  - ")]


def _assert_submitted_metric(cortex: _RowsCortex) -> None:
    sql = [
        s
        for s in cortex.submits
        if isinstance(getattr(s, "plan", None), dict) and s.plan.get("kind") == "sql"
    ]
    assert sql, "the governed metric must be Cortex-submitted"
    body = sql[0].body
    assert (body.get("sql") if isinstance(body, dict) else body.sql) == SHIPMENT_COST_SQL
    assert cortex.asks == []


# ---------------------------------------------------------------------------
# A1-A3 on POST /v1/chat/ask
# ---------------------------------------------------------------------------


def test_a1_governed_metric_prints_cells_without_noise_or_mask(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert 1610511.0500000012 in [r["total_cost_myr"] for r in ROWS]
    assert 1578918.4499999997 in [r["total_cost_myr"] for r in ROWS]
    env, cortex = _ask(warehouse, minter, monkeypatch, ROWS)

    assert_envelope_valid(env)
    assert env["badge"] == "L1_GOVERNED_METRIC", env["text"]
    assert env["abstained"] is False
    # Rows are the executed cells, unchanged: rounding is the text's business only.
    assert env["rows"] == ROWS
    text = env["text"]
    assert "location_code=WAREHOUSE C, total_cost_myr=1610511.05\n" in text
    assert "location_code=WH-N, total_cost_myr=1578918.45\n" in text
    assert "DMSMASK_" not in text
    for noise in ("1610511.0500000012", "1578918.4499999997", "1517620.660000002"):
        assert noise not in text
    assert "1517620.66" in text
    assert env["values"]
    _assert_submitted_metric(cortex)


def test_a2_a_cut_listing_says_showing_12_of_20(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, _ = _ask(warehouse, minter, monkeypatch, ROWS)

    assert_envelope_valid(env)
    assert env["abstained"] is False, env["text"]
    assert len(env["rows"]) == 20
    assert env["text"].startswith("Found 20 row(s). Showing 12 of 20.\n")
    assert len(_listed(env["text"])) == 12


def test_a2_a_full_listing_does_not_say_showing(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, _ = _ask(warehouse, minter, monkeypatch, ROWS[:5])

    assert_envelope_valid(env)
    assert env["abstained"] is False, env["text"]
    assert env["rows"] == ROWS[:5]
    assert env["text"].startswith("Found 5 row(s).\n")
    assert "Showing" not in env["text"]
    assert len(_listed(env["text"])) == 5


def test_a3_every_listed_number_round_trips_to_its_cell(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, _ = _ask(warehouse, minter, monkeypatch, ROWS)

    assert_envelope_valid(env)
    assert env["abstained"] is False, env["text"]
    lines = _listed(env["text"])
    assert len(lines) == 12
    for line, row in zip(lines, env["rows"], strict=False):
        assert line.startswith(f"location_code={row['location_code']}, total_cost_myr=")
        shown = line.rsplit("total_cost_myr=", 1)[1]
        cell = row["total_cost_myr"]
        # A plain decimal at the money column's natural precision, ROUND of its cell.
        assert re.fullmatch(r"\d+(?:\.\d{1,2})?", shown), line
        places = len(shown.split(".", 1)[1]) if "." in shown else 0
        assert abs(float(shown) - cell) <= 0.5 * 10**-places + 1e-9, line
        assert _close(float(shown), cell), line


# ---------------------------------------------------------------------------
# E14 negative cases: the validator fails them, the builder demotes them
# ---------------------------------------------------------------------------


def _old_render(rows: list[dict[str, Any]]) -> str:
    """The renderer on ebe65ccd: raw ``str(float)``, cut at 12 without saying so."""
    text = f"Found {len(rows)} row(s)."
    if rows:
        text += "\n" + "\n".join(
            "  - " + ", ".join(f"{k}={v}" for k, v in row.items()) for row in rows[:12]
        )
    return text


def _built(text: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    return build_answer_envelope(
        answer_id="ans_fig_e14",
        text=text,
        badge="L1_GOVERNED_METRIC",
        abstained=False,
        rows=rows,
        sql_used=SHIPMENT_COST_SQL,
        audit_id="aud_fig_e14",
        ask_mode="live",
        route="governed_metric",
        question=SHIPMENT_COST_Q,
        grounded_tables=["shipments", "locations"],
    )


def _assert_named_figure_fidelity_abstain(env: dict[str, Any]) -> None:
    from dms_executor.gen_path_refuse import GAP_REASONS

    assert_envelope_valid(env)
    assert env["badge"] == "ABSTAIN"
    assert env["abstained"] is True
    assert env.get("abstain_reason") == "figure_fidelity"
    assert "figure_fidelity" in GAP_REASONS
    assert "gap: figure_fidelity" in env["text"]
    assert not re.search(r"\d", env["text"]), env["text"]
    assert "DMSMASK_" not in env["text"]
    assert env["rows"] == []
    assert env["values"] == []
    assert any("figure_fidelity" in str(a) for a in env["assumptions"])


def _good_env() -> dict[str, Any]:
    rows = [dict(r) for r in ROWS[:3]]
    env = _built(
        "Found 3 row(s).\n"
        + "\n".join(
            f"  - location_code={r['location_code']}, total_cost_myr={round(r['total_cost_myr'], 2)}"
            for r in rows
        ),
        rows,
    )
    assert env["abstained"] is False, env["text"]
    assert_envelope_valid(env)
    return env


def test_e14a_mask_token_inside_a_number_fails_the_validator() -> None:
    env = _good_env()
    env["text"] = env["text"].replace("1610511.05", "1610511.DMSMASK_phone_01")
    assert "1610511.DMSMASK_phone_01" in env["text"]
    with pytest.raises(AssertionError, match=r"E14"):
        assert_envelope_valid(env)


def test_e14a_masker_corrupting_a_float_demotes_to_a_named_abstain() -> None:
    """Every row listed, so only the mask inside 1610511.0500000012 is wrong."""
    text = _old_render(ROWS).replace("Found 20 row(s).", "Found 12 row(s).")
    env = _built(text, [dict(r) for r in ROWS[:12]])
    _assert_named_figure_fidelity_abstain(env)


def test_e14b_listed_value_matching_no_cell_fails_the_validator() -> None:
    env = _good_env()
    env["text"] = env["text"].replace("1610511.05", "1610511.15")
    with pytest.raises(AssertionError, match=r"E14"):
        assert_envelope_valid(env)


def test_e14b_bare_integer_matching_no_cell_demotes_to_a_named_abstain() -> None:
    """A bare integer slips E4. E14 reads it back to the cell."""
    rows = [{"sku": "SKU-A", "qty": 5}, {"sku": "SKU-B", "qty": 3}]
    env = _built("Found 2 row(s).\n  - sku=SKU-A, qty=7\n  - sku=SKU-B, qty=3", rows)
    _assert_named_figure_fidelity_abstain(env)


def test_e14b_decimal_matching_no_cell_demotes_to_a_named_abstain() -> None:
    rows = [dict(r) for r in ROWS[:2]]
    text = (
        "Found 2 row(s).\n"
        f"  - location_code={rows[0]['location_code']}, total_cost_myr=1517620.66\n"
        f"  - location_code={rows[1]['location_code']}, total_cost_myr=1586542.99"
    )
    env = _built(text, rows)
    _assert_named_figure_fidelity_abstain(env)


def test_e14c_wrong_found_n_fails_the_validator() -> None:
    env = _good_env()
    env["text"] = env["text"].replace("Found 3 row(s).", "Found 4 row(s).")
    with pytest.raises(AssertionError, match=r"E14"):
        assert_envelope_valid(env)


def test_e14c_wrong_found_n_demotes_to_a_named_abstain() -> None:
    rows = [dict(r) for r in ROWS[:2]]
    text = "Found 3 row(s).\n" + "\n".join(
        f"  - location_code={r['location_code']}, total_cost_myr={round(r['total_cost_myr'], 2)}"
        for r in rows
    )
    env = _built(text, rows)
    _assert_named_figure_fidelity_abstain(env)


def test_e14c_silent_cut_listing_demotes_to_a_named_abstain() -> None:
    """20 rows, 12 listed, no "of 20": the live shape with the mask taken out."""
    rows = [{"location_code": f"WH-{i:02d}", "total_cost_myr": 1000.25 + i} for i in range(20)]
    env = _built(_old_render(rows), rows)
    _assert_named_figure_fidelity_abstain(env)


def test_e14_regressed_renderer_on_the_ask_path_is_a_named_abstain(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Put the ebe65ccd renderer back: the customer reads figure_fidelity, not a green figure."""
    monkeypatch.setattr("dms_executor.demo_pack.render_rows", _old_render, raising=False)
    env, _ = _ask(warehouse, minter, monkeypatch, ROWS)

    _assert_named_figure_fidelity_abstain(env)
    assert "1610511" not in env["text"]


# ---------------------------------------------------------------------------
# Replay of the saved live envelope
# ---------------------------------------------------------------------------


def test_replay_live_envelope_fails_e14_as_saved() -> None:
    env = _saved()
    assert env["badge"] == "L1_GOVERNED_METRIC" and env["abstained"] is False
    assert "total_cost_myr=1610511.DMSMASK_phone_01" in env["text"]
    with pytest.raises(AssertionError, match=r"E14"):
        assert_envelope_valid(env)


def test_replay_live_rows_rerendered_pass_e14() -> None:
    """The same 20 cells through the fixed L1 renderer."""
    from dms_executor.demo_pack import PACK_METRICS, envelope_from_pack_submit

    metric = next(m for m in PACK_METRICS if m.metric_id == "cq_cost_by_destination")
    env = envelope_from_pack_submit(
        metric=metric,
        result=QueryResult(ok=True, status="ok", run_id="run_replay", output={"rows": ROWS}),
        question=SHIPMENT_COST_Q,
        space_id=WAREHOUSE_OPS,
        audit_id="aud_replay",
    )
    assert_envelope_valid(env)
    assert env["badge"] == "L1_GOVERNED_METRIC" and env["abstained"] is False
    assert env["rows"] == ROWS
    assert "location_code=WAREHOUSE C, total_cost_myr=1610511.05" in env["text"]
    assert "Showing 12 of 20" in env["text"]
    assert "DMSMASK_" not in env["text"]


# ---------------------------------------------------------------------------
# The other renderers print the same way (L0 verified, L2 generated)
# ---------------------------------------------------------------------------


def test_verified_query_renderer_prints_without_noise() -> None:
    from dms_executor.verified_queries import envelope_from_verified_submit

    env = envelope_from_verified_submit(
        asset_id="vq_fig",
        sql_text=SHIPMENT_COST_SQL,
        result=QueryResult(ok=True, status="ok", run_id="run_vq", output={"rows": ROWS}),
        question=SHIPMENT_COST_Q,
        audit_id="aud_vq_fig",
    )
    assert_envelope_valid(env)
    assert env["badge"] == "L0_CERTIFIED" and env["abstained"] is False
    assert env["rows"] == ROWS
    assert env["text"].startswith("Found 20 row(s). Showing 12 of 20.\n")
    assert "total_cost_myr=1578918.45" in env["text"]
    assert "DMSMASK_" not in env["text"]


def test_generated_renderer_prints_without_noise() -> None:
    import dms_executor.generative_ask as ga
    from dms_executor.ontology import NO_SILENT_PAD, Coverage

    env = ga._l2_envelope(
        sql=SHIPMENT_COST_SQL,
        result=SimpleNamespace(ok=True, output={"rows": ROWS}),
        question=SHIPMENT_COST_Q,
        space_id=None,
        session_id=None,
        audit_id="aud_l2_fig",
        notes=(),
        coverage=Coverage(include=("rows",), exclude=(NO_SILENT_PAD,), unsure=()),
    )
    assert_envelope_valid(env)
    assert env["badge"] == "L2_VALIDATED" and env["abstained"] is False, env["text"]
    assert env["rows"] == ROWS
    assert env["text"].startswith("Found 20 row(s). Showing 12 of 20.\n")
    assert "total_cost_myr=1610511.05" in env["text"]
    assert "DMSMASK_" not in env["text"]


# ---------------------------------------------------------------------------
# A4 privacy must-hold: masking is not narrowed by part B
# ---------------------------------------------------------------------------

_PHONES = ("03-5555 0101", "Tel.0355550101", "+60 12-345 6789")


def test_a4_phone_strings_still_mask_on_the_ask_path(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows: list[dict[str, Any]] = [
        {"location_code": p, "total_cost_myr": 1517620.660000002} for p in _PHONES
    ]
    # Float of a phone-shaped integer in a column whose name does not say phone.
    rows.append({"location_code": "WH-Z", "total_cost_myr": 60123456789.0})
    env, _ = _ask(warehouse, minter, monkeypatch, rows)

    assert_envelope_valid(env)
    blob = json.dumps(env)
    for phone in _PHONES:
        assert phone not in blob
    assert "0355550101" not in env["text"]
    assert "12-345 6789" not in env["text"]
    assert "60123456789" not in env["text"]
    if not env["abstained"]:
        assert env["text"].count("DMSMASK_phone_") >= 4, env["text"]
        listed = [r["location_code"] for r in env["rows"]]
        assert all(str(c).startswith("DMSMASK_phone_") for c in listed[:3]), listed


def test_a4_phone_strings_in_prose_still_mask() -> None:
    prose = "Call 03-5555 0101 or Tel.0355550101 or +60 12-345 6789; ref 60123456789.0."
    env = build_answer_envelope(
        answer_id="ans_fig_a4",
        text=prose + "\nFound 1 row(s).\n  - n=1",
        badge="L1_GOVERNED_METRIC",
        abstained=False,
        rows=[{"n": 1}],
        sql_used="SELECT 1 AS n",
        audit_id="aud_fig_a4",
        ask_mode="live",
        route="governed_metric",
    )
    assert_envelope_valid(env)
    for raw in (*_PHONES, "0355550101", "60123456789"):
        assert raw not in env["text"]
