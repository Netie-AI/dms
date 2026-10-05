"""F111 (Plan A, 2026-10-05): model-written SQL must not earn a confident badge when a
certified measure is locked for the question.

Observed on Cortex 279cbd8 + DMS 0cbfa52 (52-case pack): "Rank suppliers by combined risk
and lead time score" was served ``L2_VALIDATED`` with SQL the model invented
(``0.6*risk + 0.4*lead_time_days``, ordered ascending, comment "adjust weights as needed").
The certified measure is ``supplier_ranking`` (0.65*risk + 0.35*lead_time/60, descending); DMS
locks it as ``supplier_rank_score``. Served order SUP-03, SUP-01, SUP-04, SUP-02; the oracle
says SUP-04, SUP-02, SUP-01, SUP-03.

Acceptance (CLAUDE.md rules 10/10a: assert the customer envelope, not just SQL). When this
question is asked, the envelope is EITHER (i) a governed answer whose rows and rendered text
are in the certified order, OR (ii) an abstention that names the locked measure and carries no
rows or values. A confident badge on rows in any other order is the defect.

The wire is Cortex ``/v1/insights`` behind a fake ``httpx.Client`` through the real
``compute_insights`` (same harness as test_served_attr_01); the warehouse is the real demo
seed, so the rows are what the stubbed SQL really returns.

The failing test is ``xfail(strict=True)`` so CI stays green until the guard lands; the day it
passes, strict xfail turns red and forces this marker to be removed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from cortex_client.compute import COMPUTE_PATH, compute_insights
from dms_executor.demo_warehouse import SCHEMA_VERSION, connect_file, ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.generative_ask import load_verified_ontology, maybe_generative_ask
from dms_executor.ontology import demo_ontology

_BASE = "http://127.0.0.1:8010"
_KEY = "fake-steward-key-for-f111-tests"
_Q = "Rank suppliers by combined risk and lead time score"
_GRANTS = {"inventory", "locations", "transactions", "suppliers", "shipments"}

# Cortex certified query / metric ``supplier_ranking`` (metrics.yaml, certified_queries.yaml).
_CERTIFIED_SQL = (
    "SELECT supplier_id, ROUND((risk_score * 0.65) + ((lead_time_days / 60.0) * 0.35), 3) "
    "AS ranking_score FROM suppliers "
    "ORDER BY ranking_score DESC, risk_score DESC, lead_time_days DESC LIMIT 10"
)
# The SQL the model actually invented (from the stored 279cbd8 pack row), verbatim in shape.
_INVENTED_SQL = (
    "SELECT s.supplier_id, s.supplier_name, s.country, s.risk_score, s.lead_time_days, "
    "(0.6 * s.risk_score + 0.4 * s.lead_time_days) AS combined_score, "
    "ROW_NUMBER() OVER (ORDER BY (0.6 * s.risk_score + 0.4 * s.lead_time_days)) AS supplier_rank "
    "FROM suppliers AS s ORDER BY combined_score LIMIT 1000"
)
_LOCKED_NAMES = ("supplier_rank_score", "supplier_ranking")
# Demo seed pinned: a seed change must fail loudly, not silently shift the gold order.
_SEED_SCHEMA_VERSION = 5


@pytest.fixture(autouse=True)
def _pinned_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Timezone and seed pinned. Cortex is stubbed in-process (no network, no vault, no model)."""
    monkeypatch.setenv("TZ", "UTC")
    assert SCHEMA_VERSION == _SEED_SCHEMA_VERSION, (
        "demo seed changed: re-derive the gold order before trusting this test"
    )


class _Http:
    """Fake httpx.Client: one scripted generate POST."""

    def __init__(self, generate: dict[str, Any]) -> None:
        self.generate = generate

    def __call__(self, *a: Any, **k: Any) -> _Http:
        return self

    def __enter__(self) -> _Http:
        return self

    def __exit__(self, *a: Any) -> None:
        return None

    @staticmethod
    def _resp(body: dict[str, Any]) -> Any:
        return SimpleNamespace(status_code=200, json=lambda: body)

    def post(self, url: str, json: Any = None, headers: Any = None) -> Any:
        assert not str(url).endswith(COMPUTE_PATH), "ask lane must never POST /dms/query"
        return self._resp(self.generate)

    def get(self, url: str, params: Any = None, headers: Any = None) -> Any:
        return self._resp({"phase": "ontology", "ontology": {"metrics": []}})


def _submit(db: Path) -> Any:
    def submit(sql: str) -> Any:
        con = connect_file(db)
        try:
            cur = con.execute(sql)
            cols = [str(c[0]) for c in (cur.description or [])]
            rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        finally:
            con.close()
        return SimpleNamespace(ok=True, status="ok", run_id="run_f111", output={"rows": rows})

    return submit


def _ledger(_p: dict[str, Any]) -> Any:
    return SimpleNamespace(entry_id="led_f111", hash="hash_f111_not_entry")


def _wire(sql: str) -> dict[str, Any]:
    return {
        "phase": "generate",
        "generative": {"sql": sql, "ok": True, "stamp": {"impl": "stub-f111"}},
        "served_provider": "groq",
        "served_model": "openai/gpt-oss-120b",
    }


def _ask(tmp_path: Path, sql: str) -> dict[str, Any] | None:
    db = tmp_path / "f111.duckdb"
    ensure_demo_warehouse(db)
    onto = load_verified_ontology(db, demo_ontology(db))
    fake = _Http(_wire(sql))

    def compute(ctx: dict[str, Any]) -> dict[str, Any] | None:
        with patch("cortex_client.compute.httpx.Client", fake):
            return compute_insights(_BASE, question=_Q, ontology=ctx, api_key=_KEY)

    return maybe_generative_ask(
        _Q,
        warehouse=db,
        grantable=set(_GRANTS),
        compute=compute,
        submit=_submit(db),
        ledger_append=_ledger,
        ontology=onto,
    )


def _gold_order(tmp_path: Path) -> list[str]:
    """Certified order, computed from the oracle SQL on the same seed (no hard-coded ids)."""
    db = tmp_path / "gold.duckdb"
    ensure_demo_warehouse(db)
    out = _submit(db)(_CERTIFIED_SQL).output["rows"]
    return [str(r["supplier_id"]) for r in out]


def _order_in(env: dict[str, Any]) -> list[str]:
    return [str(r.get("supplier_id")) for r in env["rows"]]


def _text_in_gold_order(env: dict[str, Any], gold: list[str]) -> bool:
    pos = [env["text"].find(g) for g in gold]
    return all(p >= 0 for p in pos) and pos == sorted(pos)


def test_harness_control_certified_formula_yields_the_gold_order(tmp_path: Path) -> None:
    """Guard: with the certified SQL the harness returns the certified order, so the xfail
    below is about the defect and not about this test's plumbing. Passes on the base."""
    gold = _gold_order(tmp_path)
    assert gold[0] == "SUP-04" and gold[-1] == "SUP-03"  # oracle: 04, 02, 01, 03
    env = _ask(tmp_path, _CERTIFIED_SQL)
    assert env is not None
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert _order_in(env) == gold
    assert _text_in_gold_order(env, gold)


@pytest.mark.xfail(
    strict=True,
    reason="F111 (generative_ask.py): the raw-SQL acceptance branch badges model-written SQL "
    "L2_VALIDATED although supplier_rank_score is locked and a certified definition exists; "
    "fails on 7a8d6c1. Fix lands in generative_ask.py (held by #311/#313/#316);"
    " then drop this marker.",
)
def test_invented_weights_never_earn_a_confident_badge(tmp_path: Path) -> None:
    gold = _gold_order(tmp_path)
    env = _ask(tmp_path, _INVENTED_SQL)
    assert env is not None
    assert_envelope_valid(env)
    if env["abstained"]:
        # (ii) honest abstention that names the locked measure and carries no numbers
        assert env["badge"] == "ABSTAIN"
        assert env["rows"] == [] and env["values"] == []
        assert any(n in " ".join(env["assumptions"]) for n in _LOCKED_NAMES)
    else:
        # (i) a governed answer is only acceptable if rows AND text follow the certified order
        assert _order_in(env) == gold, f"confident {env['badge']} with order {_order_in(env)}"
        assert _text_in_gold_order(env, gold)
