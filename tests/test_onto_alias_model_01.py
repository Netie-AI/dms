"""DMS_ONTO_MODEL_ALIASES: grain aliases come from the draft, not an English rule.

Off (the default, and every value other than the exact digit 1), a grain alias
is still the label, the landing stem, and an English singular, so ``status``
becomes ``statu``. On, a recorded draft reply supplies the aliases. The
``main_`` / ``public_`` strip stays. A name two objects claim is still dropped,
and nothing is servable until a steward confirms the version.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor.onto_propose import (
    ALIASES_PROMPT,
    PROMPT_VERSION,
    PROMPT_VERSION_ALIASES,
    SYSTEM_PROMPT,
    DraftObjectWithAliases,
    OntologyDraft,
    OntologyDraftWithAliases,
    _alias_items,
    draft_space_ontology,
    model_aliases_enabled,
)
from dms_executor.ontology import Ontology

# A recorded ontology draft. ``statuses``, ``analisis`` and ``pesanan`` are not
# what the English singular rule would write.
RECORDED = {
    "objects": [
        {"table": "bronze.status", "key": ["id"], "label": "", "aliases": ["statuses"]},
        {"table": "bronze.análisis", "key": ["id"], "label": "", "aliases": ["analisis"]},
        {"table": "bronze.main_orders", "key": ["id"], "label": "", "aliases": ["pesanan"]},
    ],
    "links": [],
    "measures": [],
}
TABLES = ["bronze.status", "bronze.análisis", "bronze.main_orders"]


class _Recorded:
    def __init__(self) -> None:
        self.schemas: list[type] = []
        self.systems: list[str] = []

    def complete_structured(self, messages: list[Any], schema: type) -> Any:
        self.schemas.append(schema)
        self.systems.append(str(messages[0].content))
        return schema.model_validate(RECORDED)


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _warehouse(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA bronze")
    con.execute("CREATE TABLE bronze.status AS SELECT 1 AS id")
    con.execute('CREATE TABLE bronze."análisis" AS SELECT 1 AS id')
    con.execute("CREATE TABLE bronze.main_orders AS SELECT 1 AS id")
    con.close()


def _grains(proposal: dict[str, Any]) -> dict[str, str]:
    return {
        i["payload"]["name"]: i["payload"]["object"]
        for i in proposal["items"]
        if i["kind"] == "grain"
    }


def _vendor_sha(proposal: dict[str, Any]) -> str:
    version = ontology_data_store()._versions[proposal["version_id"]]
    return str(version.provenance["vendor_sha"])


@pytest.mark.parametrize("raw", ["", "0", "true", "yes", "on", " 1", "1 ", "1\n", "01"])
def test_flag_on_only_for_the_exact_digit_1(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("DMS_ONTO_MODEL_ALIASES", raw)
    assert model_aliases_enabled() is False


def test_flag_unset_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ONTO_MODEL_ALIASES", raising=False)
    assert model_aliases_enabled() is False


def test_flag_off_keeps_the_english_singular_and_ignores_reply_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DMS_ONTO_MODEL_ALIASES", raising=False)
    path = tmp_path / "off.duckdb"
    _warehouse(path)
    recorded = _Recorded()
    out = draft_space_ontology(path, TABLES, space_id="s", actor="steward", client=recorded)
    assert out["status"] == "proposed", out
    assert _vendor_sha(out) == PROMPT_VERSION
    assert recorded.schemas == [OntologyDraft]
    assert recorded.systems == [SYSTEM_PROMPT]
    assert ALIASES_PROMPT not in recorded.systems[0]
    assert _grains(out) == {
        "status": "bronze.status",
        "statu": "bronze.status",
        "análisis": "bronze.análisis",
        "análisi": "bronze.análisis",
        "orders": "bronze.main_orders",
        "order": "bronze.main_orders",
    }


def test_recorded_reply_supplies_aliases_and_does_not_mangle_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_ONTO_MODEL_ALIASES", "1")
    path = tmp_path / "on.duckdb"
    _warehouse(path)
    recorded = _Recorded()
    out = draft_space_ontology(path, TABLES, space_id="s", actor="steward", client=recorded)
    assert out["status"] == "proposed", out
    assert out["served"] is False
    assert _vendor_sha(out) == PROMPT_VERSION_ALIASES
    assert recorded.schemas == [OntologyDraftWithAliases]
    assert recorded.systems == [SYSTEM_PROMPT + ALIASES_PROMPT]
    assert all(i["status"] == "proposed" for i in out["items"])
    assert ontology_data_store().approved_items() == []
    grains = _grains(out)
    assert grains == {
        "status": "bronze.status",
        "statuses": "bronze.status",
        "análisis": "bronze.análisis",
        "analisis": "bronze.análisis",
        "orders": "bronze.main_orders",
        "pesanan": "bronze.main_orders",
    }
    assert "statu" not in grains
    assert "análisi" not in grains
    assert "order" not in grains
    assert "main_orders" not in grains

    # Before the steward confirms, the aliases do not resolve.
    assert "statuses" not in Ontology.from_store().grain_aliases
    confirmed = ontology_data_store().approve_version(out["version_id"], actor="steward")
    assert confirmed == len(out["items"])
    onto = Ontology.from_store()
    assert onto.resolve_object("statuses") == "bronze.status"
    assert onto.resolve_object("analisis") == "bronze.análisis"
    assert onto.resolve_object("pesanan") == "bronze.main_orders"
    assert onto.resolve_object("orders") == "bronze.main_orders"
    assert "statu" not in onto.grain_aliases
    assert "análisi" not in onto.grain_aliases


def test_a_name_two_objects_claim_is_still_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ONTO_MODEL_ALIASES", "1")
    draft = OntologyDraftWithAliases(
        objects=[
            DraftObjectWithAliases(table="bronze.main_order", key=["id"], aliases=[]),
            DraftObjectWithAliases(table="bronze.main_orders", key=["id"], aliases=["order"]),
        ]
    )
    objects = {"bronze.main_order": ["id"], "bronze.main_orders": ["id"]}
    items, dropped = _alias_items(draft, objects)
    named = {i["payload"]["name"]: i["payload"]["object"] for i in items}
    # ``order`` is the stripped stem of one table and the draft's name for the other.
    assert named == {"orders": "bronze.main_orders"}
    assert dropped == [{"kind": "grain", "item": "order", "reason": "ambiguous_alias"}]
