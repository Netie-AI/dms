"""UX-GRANT-DATA-01. Flag default off. On, a scope miss is a grant card.

The card has no rows and no figures. A steward allow is the only grant.
That allow re-runs the original question. A filed measure is not an answer.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dms_core.control_plane.connect_grants import (
    audit_rows,
    granted_tables,
    register_source,
)
from dms_core.control_plane.connect_grants import (
    reset as reset_grants,
)
from dms_core.control_plane.onto_data import OntologyDataStore
from dms_executor.abstain import build_abstain
from dms_executor.gen_path_refuse import customer_abstain_text
from dms_executor.grant_askback import (
    apply_action,
    consider,
    enabled,
    reset_pending,
    steward_may_grant,
)
from dms_executor.schema_retry import _catalog_columns
from dms_executor.verified_queries import (
    PROVENANCE_GRANT_PROPOSAL,
    lookup_verified_query,
    retrieve_verified_examples,
)

QUESTION = "What were total sales by month last year?"
REASON = "unknown_measure:revenue_total"
SPACE = "11111111-1111-4111-8111-111111111111"
ACTOR = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_DIGIT = re.compile(r"\d")
_EMPTY = SimpleNamespace(measures={})


@pytest.fixture(autouse=True)
def _books() -> None:
    reset_grants()
    reset_pending()
    yield
    reset_grants()
    reset_pending()


def _lake(path: Path) -> None:
    import duckdb

    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE sales (amount DOUBLE, sold_on DATE)")
    con.execute("CREATE TABLE orders (id INTEGER)")
    con.close()


def _stack(path: Path) -> None:
    _lake(path)
    register_source(
        source_id="src_sales",
        space_id=SPACE,
        connector_id="erp",
        exposed=["sales"],
        actor=ACTOR,
        token_id=ACTOR,
    )


def _abstain(reason: str = REASON) -> dict[str, Any]:
    return build_abstain(
        reason=reason,
        question=QUESTION,
        stage="generative",
        answer_id="ans_grant_test",
        text=customer_abstain_text(reason),
        rows=[],
        values=[],
        sql_used=None,
        assumptions=[f"GEN-01: {reason}"],
        as_of="2026-11-28T00:00:00Z",
        space_id=SPACE,
        session_id="sess",
        ask_mode="live",
        route="generated",
        abstain_reason=reason.split(":", 1)[0],
    )


def _embed(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for index, text in enumerate(texts):
        if index == 0 or "sales.amount" in text:
            out.append([1.0, 0.0])
        else:
            out.append([0.0, 1.0])
    return out


def _propose(spec: dict[str, Any]) -> dict[str, str]:
    table = spec["table"]
    column = spec["column"]
    return {
        "need": "Sales by month",
        "formula": f"SUM({table}.{column})",
        "sql_preview": f"SELECT SUM({table}.{column}) AS value FROM {table}",
    }


def _no_figures(env: dict[str, Any]) -> None:
    assert env["rows"] == []
    assert env["values"] in ([], None)
    assert not env.get("sql_used")
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert not _DIGIT.search(str(env.get("text") or ""))
    assert "grant_askback" not in env
    card = env.get("access_needed")
    if isinstance(card, dict):
        assert card["served"] is False
        assert not _DIGIT.search(json.dumps(card["candidates"]))


def test_flag_defaults_off_and_only_the_digit_turns_it_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DMS_GRANT_ASKBACK", raising=False)
    assert enabled() is False
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "true")
    assert enabled() is False
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    assert enabled() is True


def test_flag_off_envelope_is_byte_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DMS_GRANT_ASKBACK", raising=False)
    _stack(tmp_path / "lake.duckdb")
    env = _abstain()
    snap = json.dumps(env, sort_keys=True)
    out = consider(
        env,
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=tmp_path / "lake.duckdb",
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    assert out is env
    assert json.dumps(env, sort_keys=True) == snap
    assert "access_needed" not in env
    assert "grant" not in {row["action"] for row in audit_rows()}


def test_flag_on_fake_stack_shows_grant_card_without_figures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    columns = _catalog_columns(lake)
    assert ("sales", "amount") == (columns[0][0], columns[0][1]) or any(
        row[0] == "sales" and row[1] == "amount" for row in columns
    )
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    _no_figures(env)
    card = env["access_needed"]
    assert card["kind"] == "grant"
    assert card["table"] == "sales"
    assert card["column"] == "amount"
    assert card["source"] == "erp"
    assert card["granted_in_spaces"] == []
    assert card["can_request"] is False
    assert card["served"] is False
    assert card["candidates"][0] == {
        "id": "sales.amount",
        "kind": "column",
        "name": "amount",
        "table": "sales",
        "column": "amount",
        "source": "erp",
        "granted": False,
        "can_grant": True,
    }
    assert card["token"].startswith("gak")
    assert env["text"] == (
        "Sales by month needs sales.amount from erp, which this Space can't see yet."
    )
    assert "amount" in card["formula"]
    assert "sales" in card["sql_preview"].lower()
    assert not _DIGIT.search(card["formula"])
    assert not _DIGIT.search(card["sql_preview"])
    assert granted_tables(SPACE) == ()


def test_bm25_ranks_the_connected_column_without_an_embedder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=None,
        propose=None,
    )
    _no_figures(env)
    card = env["access_needed"]
    assert card["table"] == "sales"
    assert card["column"] == "amount"
    assert "revenue total" in env["text"]
    assert granted_tables(SPACE) == ()


def test_ask_does_not_grant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    assert "grant" not in {row["action"] for row in audit_rows()}
    assert granted_tables(SPACE) == ()


def test_approval_re_runs_the_question_and_does_not_auto_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    token = env["access_needed"]["token"]
    store = OntologyDataStore()
    with pytest.raises(PermissionError):
        apply_action(
            token=token,
            action="grant",
            allow=False,
            role="steward",
            actor=ACTOR,
            token_id=ACTOR,
            store=store,
            rerun=lambda *_a, **_k: _abstain(),
        )
    assert granted_tables(SPACE) == ()
    seen: list[str] = []

    def rerun(question: str, *, space_id: str | None, session_id: str | None) -> dict[str, Any]:
        assert "grant" in {row["action"] for row in audit_rows()}
        assert question == QUESTION
        assert space_id == SPACE
        assert session_id == "sess"
        seen.append(question)
        out = _abstain()
        out["answer_id"] = "ans_regate"
        return out

    result = apply_action(
        token=token,
        action="grant",
        allow=True,
        role="steward",
        actor=ACTOR,
        token_id=ACTOR,
        store=store,
        rerun=rerun,
    )
    assert seen == [QUESTION]
    assert result["answer_id"] == "ans_regate"
    _no_figures(result)
    assert result.get("sql_used") in (None, "")
    assert granted_tables(SPACE) == ("sales",)
    with pytest.raises(KeyError):
        apply_action(
            token=token,
            action="grant",
            allow=True,
            role="steward",
            actor=ACTOR,
            token_id=ACTOR,
            store=store,
            rerun=rerun,
        )
    assert [row["action"] for row in audit_rows()].count("grant") == 1


def test_denied_steward_does_not_grant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    store = OntologyDataStore()
    store.deny_steward(ACTOR)
    assert steward_may_grant(role="steward", actor=ACTOR, allow=True, store=store) is False
    with pytest.raises(PermissionError):
        apply_action(
            token=env["access_needed"]["token"],
            action="grant",
            allow=True,
            role="steward",
            actor=ACTOR,
            token_id=ACTOR,
            store=store,
            rerun=lambda *_a, **_k: _abstain(),
        )
    assert granted_tables(SPACE) == ()


def test_define_files_a_proposal_and_lookup_does_not_serve_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    monkeypatch.delenv("DMS_VQ_RAG", raising=False)
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    store = OntologyDataStore()
    filed = apply_action(
        token=env["access_needed"]["token"],
        action="define_measure",
        allow=False,
        role="viewer",
        actor=ACTOR,
        token_id=ACTOR,
        store=store,
        warehouse=lake,
        dialect="duckdb",
    )
    _no_figures(filed)
    assert "served:false" in filed["assumptions"]
    assert filed["text"] == "The measure was filed as a proposal. It is not an answer."
    version_id = next(
        item.split(":", 1)[1]
        for item in filed["assumptions"]
        if item.startswith("proposal_version:")
    )
    stored = store._versions[version_id]
    assert stored.source == "grant-askback"
    assert store._items
    assert all(item.status == "proposed" for item in store._items.values())
    assert lookup_verified_query(QUESTION, space_id=SPACE, warehouse=lake, dialect="duckdb") is None
    examples = retrieve_verified_examples(
        QUESTION, space_id=SPACE, warehouse=lake, dialect="duckdb", force=True
    )
    assert all(row.get("provenance") != PROVENANCE_GRANT_PROPOSAL for row in examples)
    assert granted_tables(SPACE) == ()


def test_nothing_accessible_names_the_gap_and_has_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=None,
        grantable=set(),
        embedder=None,
        propose=None,
        catalog=[],
    )
    _no_figures(env)
    # Nothing ranked is nothing to list, so no card: the sentence names the gap.
    assert "access_needed" not in env
    assert "revenue_total" in env["text"]
    assert "Connect a source that contains revenue_total" in env["text"]
    assert "grant_askback:missing" in env["assumptions"]
    assert "grant" not in {row["action"] for row in audit_rows()}


def test_other_abstains_stay_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    env = _abstain("insights_timeout")
    snap = json.dumps(env, sort_keys=True)
    out = consider(
        env,
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=None,
        grantable=set(),
        catalog=[],
    )
    assert out is env
    assert json.dumps(env, sort_keys=True) == snap


# --- Review defects (each test failed on the PR head before its fix) ---------


def _pii_stack(path: Path) -> None:
    import duckdb

    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE sales (amount DOUBLE, sold_on DATE)")
    con.execute("CREATE TABLE orders (id INTEGER)")
    con.execute("CREATE TABLE customers (email VARCHAR, ic_number VARCHAR, tier VARCHAR)")
    con.close()
    register_source(
        source_id="src_crm",
        space_id=SPACE,
        connector_id="crm",
        exposed=["sales", "customers"],
        actor=ACTOR,
        token_id=ACTOR,
    )


def _embed_email(texts: list[str]) -> list[list[float]]:
    """Ranks the email column first, so only the PII filter keeps it out."""
    out: list[list[float]] = []
    for index, text in enumerate(texts):
        if index == 0 or "customers.email" in text:
            out.append([1.0, 0.0])
        elif "sales.amount" in text:
            out.append([0.8, 0.2])
        else:
            out.append([0.0, 1.0])
    return out


def test_pii_column_is_never_proposed_or_echoed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _pii_stack(lake)
    env = consider(
        _abstain("unknown_measure:customer_contact"),
        question="Which customers can we reach?",
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed_email,
        propose=None,
    )
    _no_figures(env)
    blob = json.dumps(env, sort_keys=True).lower()
    assert "email" not in blob
    assert "ic_number" not in blob


def test_model_preview_that_reads_another_table_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _pii_stack(lake)

    def joined(spec: dict[str, Any]) -> dict[str, str]:
        return {
            "need": "Sales by month",
            "formula": "SUM(sales.amount)",
            "sql_preview": (
                "SELECT SUM(sales.amount) AS value FROM sales "
                "JOIN customers ON sales.amount = customers.tier"
            ),
        }

    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=joined,
    )
    card = env["access_needed"]
    assert card["table"] == "sales"
    assert "customers" not in card["sql_preview"].lower()
    assert "join" not in card["sql_preview"].lower()


@pytest.mark.parametrize(
    "formula",
    [
        "SUM(amount); DROP TABLE sales",
        "SUM(amount) + (SELECT MAX(tier) FROM customers)",
        "SUM(amount) + MAX(email)",
    ],
)
def test_define_rejects_a_formula_that_is_not_one_expression_over_the_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, formula: str
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _pii_stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    store = OntologyDataStore()
    with pytest.raises(ValueError, match="measure_formula_rejected"):
        apply_action(
            token=env["access_needed"]["token"],
            action="define_measure",
            allow=False,
            role="viewer",
            actor=ACTOR,
            token_id=ACTOR,
            store=store,
            warehouse=lake,
            dialect="duckdb",
            formula=formula,
        )
    assert not store._items


def _embed_ledger(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for index, text in enumerate(texts):
        if index == 0 or "sales.amount" in text:
            out.append([1.0, 0.0])
        elif "ledger.net_total" in text:
            out.append([0.6, 0.4])
        else:
            out.append([0.0, 1.0])
    return out


def test_pick_runs_the_picked_reading_not_the_same_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    import duckdb

    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE ledger (net_total DOUBLE)")
    con.close()
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders", "ledger"},
        embedder=_embed_ledger,
        propose=_propose,
    )
    card = env["access_needed"]
    granted = [row for row in card["candidates"] if row["granted"]]
    assert granted, card["candidates"]
    pick = granted[0]
    seen: list[dict[str, Any]] = []

    def rerun(question: str, **kwargs: Any) -> dict[str, Any]:
        seen.append({"question": question, **kwargs})
        return _abstain()

    apply_action(
        token=card["token"],
        action="pick_measure",
        allow=False,
        role="viewer",
        actor=ACTOR,
        token_id=ACTOR,
        store=OntologyDataStore(),
        rerun=rerun,
        candidate=pick["id"],
    )
    assert len(seen) == 1
    assert seen[0]["question"] == QUESTION
    assert seen[0]["tables"] == [pick["table"]]
    assert f"{pick['table']}.{pick['column']}" in seen[0]["ask_context"]
    assert granted_tables(SPACE) == ()


def test_viewer_with_allow_cannot_grant_and_keeps_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    token = env["access_needed"]["token"]
    store = OntologyDataStore()
    with pytest.raises(PermissionError):
        apply_action(
            token=token,
            action="grant",
            allow=True,
            role="viewer",
            actor=ACTOR,
            token_id=ACTOR,
            store=store,
            rerun=lambda *_a, **_k: _abstain(),
        )
    assert granted_tables(SPACE) == ()
    assert "grant" not in {row["action"] for row in audit_rows()}
    # A refused click does not burn the card: the steward can still allow it.
    out = apply_action(
        token=token,
        action="grant",
        allow=True,
        role="steward",
        actor=ACTOR,
        token_id=ACTOR,
        store=store,
        rerun=lambda *_a, **_k: _abstain(),
    )
    _no_figures(out)
    assert granted_tables(SPACE) == ("sales",)


def test_a_rejected_formula_does_not_burn_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    token = env["access_needed"]["token"]
    store = OntologyDataStore()
    with pytest.raises(ValueError):
        apply_action(
            token=token,
            action="define_measure",
            allow=False,
            role="viewer",
            actor=ACTOR,
            token_id=ACTOR,
            store=store,
            warehouse=lake,
            dialect="duckdb",
            formula="SUM(amount); DROP TABLE sales",
        )
    filed = apply_action(
        token=token,
        action="define_measure",
        allow=False,
        role="viewer",
        actor=ACTOR,
        token_id=ACTOR,
        store=store,
        warehouse=lake,
        dialect="duckdb",
    )
    _no_figures(filed)


def test_card_tokens_survive_the_pii_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hex token's digit run was masked as a phone number, so the click 404'd."""
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    store = OntologyDataStore()
    for _ in range(25):
        env = consider(
            _abstain(),
            question=QUESTION,
            space_id=SPACE,
            session_id="sess",
            ontology=_EMPTY,
            warehouse=lake,
            grantable={"orders"},
            embedder=_embed,
            propose=_propose,
        )
        token = env["access_needed"]["token"]
        assert not _DIGIT.search(token)
        assert "DMSMASK" not in token
        filed = apply_action(
            token=token,
            action="define_measure",
            allow=False,
            role="viewer",
            actor=ACTOR,
            token_id=ACTOR,
            store=store,
            warehouse=lake,
            dialect="duckdb",
        )
        _no_figures(filed)


def test_an_existing_ask_back_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = _abstain()
    env["clarify"] = {"clarify_id": "clrexample", "question": "Which one?", "readings": []}
    snap = json.dumps(env, sort_keys=True)
    out = consider(
        env,
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    assert out is env
    assert json.dumps(env, sort_keys=True) == snap


class _Gate:
    """Stands in for ``compliance_gate`` on the grant-askback route."""

    def __init__(self, allowed: bool = True) -> None:
        self.calls: list[str] = []
        self.allowed = allowed

    def __call__(self, *, action: str, **_kw: Any) -> Any:
        from cortex_client.gate import ComplianceDecision

        self.calls.append(action)
        reason = "ok" if self.allowed else "denied_by_test"
        return ComplianceDecision(allowed=self.allowed, reason=reason, action=action)


class _Ask:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._warehouse = None
        self.dialect = "duckdb"

    def live_ask(self, question: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"question": question, **kwargs})
        return _abstain()


def _route_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, role: str, gate: _Gate
) -> tuple[Any, _Ask]:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_ACTOR_ROLE", role)
    monkeypatch.setenv("DMS_ACTOR_USER_ID", ACTOR)
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "lake.duckdb"))
    get_settings.cache_clear()
    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", gate)
    app = create_app()
    ask = _Ask()
    app.dependency_overrides[deps.get_ask_service] = lambda: ask
    return TestClient(app), ask


def _route_card(tmp_path: Path) -> str:
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    return str(env["access_needed"]["token"])


def test_route_is_missing_when_the_flag_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_api.settings import get_settings

    monkeypatch.delenv("DMS_GRANT_ASKBACK", raising=False)
    gate = _Gate()
    client, ask = _route_client(monkeypatch, tmp_path, role="steward", gate=gate)
    try:
        resp = client.post(
            "/v1/chat/grant-askback",
            json={"token": "gakabcdefgh", "action": "grant", "allow": True},
        )
    finally:
        get_settings.cache_clear()
    assert resp.status_code == 404
    assert gate.calls == []
    assert ask.calls == []


def test_route_gates_first_and_a_viewer_cannot_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_api.settings import get_settings

    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    token = _route_card(tmp_path)
    gate = _Gate()
    client, ask = _route_client(monkeypatch, tmp_path, role="viewer", gate=gate)
    try:
        resp = client.post(
            "/v1/chat/grant-askback",
            json={"token": token, "action": "grant", "allow": True},
        )
    finally:
        get_settings.cache_clear()
    assert resp.status_code == 403
    assert gate.calls == ["chat.grant_askback"]
    assert ask.calls == []
    assert granted_tables(SPACE) == ()


def test_route_refused_gate_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.settings import get_settings

    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    token = _route_card(tmp_path)
    gate = _Gate(allowed=False)
    client, ask = _route_client(monkeypatch, tmp_path, role="steward", gate=gate)
    try:
        resp = client.post(
            "/v1/chat/grant-askback",
            json={"token": token, "action": "grant", "allow": True},
        )
    finally:
        get_settings.cache_clear()
    assert resp.status_code == 403
    assert ask.calls == []
    assert granted_tables(SPACE) == ()
    assert "grant" not in {row["action"] for row in audit_rows()}


def test_route_steward_allow_grants_then_re_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_api.settings import get_settings

    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    token = _route_card(tmp_path)
    gate = _Gate()
    client, ask = _route_client(monkeypatch, tmp_path, role="steward", gate=gate)
    try:
        refused = client.post(
            "/v1/chat/grant-askback",
            json={"token": token, "action": "grant", "allow": False},
        )
        resp = client.post(
            "/v1/chat/grant-askback",
            json={"token": token, "action": "grant", "allow": True},
        )
    finally:
        get_settings.cache_clear()
    assert refused.status_code == 403
    assert resp.status_code == 200, resp.text
    assert ask.calls == [{"question": QUESTION, "space_id": SPACE, "session_id": "sess"}]
    assert granted_tables(SPACE) == ("sales",)
    _no_figures(resp.json())


def test_a_landed_bronze_table_is_a_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A studio SQL land registers ``bronze.<table>``. The main catalog never lists it."""
    import duckdb

    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE orders (id INTEGER)")
    con.execute("CREATE SCHEMA bronze")
    con.execute("CREATE TABLE bronze.sales (amount DOUBLE, customer_email VARCHAR)")
    con.close()
    register_source(
        source_id="src_land",
        space_id=SPACE,
        connector_id="postgres",
        exposed=["bronze.sales"],
        actor=ACTOR,
        token_id=ACTOR,
    )

    def embed(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if i == 0 or "sales" in t else [0.0, 1.0] for i, t in enumerate(texts)]

    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=embed,
        propose=None,
    )
    _no_figures(env)
    card = env["access_needed"]
    assert card["table"] == "bronze.sales"
    assert card["column"] == "amount"
    assert card["sql_preview"] == "SELECT SUM(bronze.sales.amount) AS value FROM bronze.sales"
    assert "email" not in json.dumps(card)
    out = apply_action(
        token=card["token"],
        action="grant",
        allow=True,
        role="steward",
        actor=ACTOR,
        token_id=ACTOR,
        store=OntologyDataStore(),
        rerun=lambda *_a, **_k: _abstain(),
    )
    _no_figures(out)
    assert granted_tables(SPACE) == ("bronze.sales",)


def test_the_proposal_pointer_survives_the_envelope_pii_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """About 1 uuid in 32 has digit runs the scan reads as an account or phone.

    The pointer is the store's own uuid. It must come back whole, or the test
    above fails on that one run in 32 and a customer sees a broken pointer.
    """
    import secrets
    import uuid

    from dms_core.control_plane import onto_data

    def account_shaped() -> uuid.UUID:
        # "935-4870-9734" across groups 2-4 is _ACCOUNT_FIND's shape.
        return uuid.UUID(f"{secrets.token_hex(4)}-e935-4870-9734-{secrets.token_hex(6)}")

    monkeypatch.setattr(onto_data, "uuid4", account_shaped)
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    lake = tmp_path / "lake.duckdb"
    _stack(lake)
    env = consider(
        _abstain(),
        question=QUESTION,
        space_id=SPACE,
        session_id="sess",
        ontology=_EMPTY,
        warehouse=lake,
        grantable={"orders"},
        embedder=_embed,
        propose=_propose,
    )
    store = OntologyDataStore()
    filed = apply_action(
        token=env["access_needed"]["token"],
        action="define_measure",
        allow=False,
        role="viewer",
        actor=ACTOR,
        token_id=ACTOR,
        store=store,
        warehouse=lake,
        dialect="duckdb",
    )
    _no_figures(filed)
    version_id = next(
        item.split(":", 1)[1]
        for item in filed["assumptions"]
        if item.startswith("proposal_version:")
    )
    assert "DMSMASK" not in version_id
    assert store._versions[version_id].source == "grant-askback"


def test_route_token_answers_only_the_principal_it_was_minted_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """dms#654: with SSO on, another user or tenant gets 404 and the card stays."""
    from dms_api import auth_sso
    from dms_api.settings import get_settings
    from dms_core.request_owner import bind_owner, reset_owner

    tenant, other = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"

    def person(tenant_id: str, user: str) -> Any:
        return auth_sso.Principal(
            user_id=user, email=f"{user}@x.test", tenant_id=tenant_id, role="admin", kind="user"
        )

    people = {
        "Bearer alice": person(tenant, "alice"),
        "Bearer bob": person(tenant, "bob"),
        "Bearer alice-t2": person(other, "alice"),
    }
    monkeypatch.setenv("DMS_GRANT_ASKBACK", "1")
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setattr(
        auth_sso, "resolve_bearer", lambda headers: people.get(headers.get("authorization", ""))
    )
    owned = bind_owner(f"{tenant}:alice")
    try:
        token = _route_card(tmp_path)
    finally:
        reset_owner(owned)
    client, ask = _route_client(monkeypatch, tmp_path, role="steward", gate=_Gate())
    # SPACE-ACCESS-01: Alice and Bob are both members, so only the card's owner decides.
    monkeypatch.setattr(
        type(client.app.state.space_store), "is_member", lambda _s, space, _e: space == SPACE
    )
    body = {"token": token, "action": "grant", "allow": True}
    try:
        intruders = [
            client.post("/v1/chat/grant-askback", json=body, headers={"Authorization": who})
            for who in ("Bearer bob", "Bearer alice-t2")
        ]
        resp = client.post(
            "/v1/chat/grant-askback", json=body, headers={"Authorization": "Bearer alice"}
        )
    finally:
        get_settings.cache_clear()
    assert [r.status_code for r in intruders] == [404, 404]
    assert all(r.json()["detail"] == "grant_askback_unknown" for r in intruders)
    assert resp.status_code == 200, resp.text
    assert ask.calls == [{"question": QUESTION, "space_id": SPACE, "session_id": "sess"}]
    assert granted_tables(SPACE) == ("sales",)
