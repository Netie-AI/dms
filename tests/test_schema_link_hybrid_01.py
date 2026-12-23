"""SCHEMA-LINK-HYBRID. ``DMS_SCHEMA_LINK=hybrid``, default off.

Off, the plain-path system prefix is the old whole-schema text byte for byte
(golden from the pre-change ``plain_path.py``). On, the prefix holds a
per-question M-Schema selection and a ``<schema_left_out>`` block that names
every table and column it did not send (SILENT-CAPS).

The wide schema is synthetic (40 tables, 300+ columns). No eval-pack text.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor import schema_link as sl
from dms_executor.plain_path import (
    _build_map,
    cache_builds,
    prompt_version,
    reset_cache,
    run_plain,
    schema_map,
    system_prompt,
)

GOLDEN = Path(__file__).parent / "fixtures" / "schema_link" / "plain_prefix_off.txt"


# ---------------------------------------------------------------- fixtures
def small_db(path: Path) -> None:
    """Three granted tables with a FK and a personal column, one ungranted table."""
    con = sqlite3.connect(path)
    con.executescript(
        """
        create table customers (
            customer_id integer primary key,
            name text,
            email text,
            city text
        );
        create table orders (
            order_id integer primary key,
            customer_id integer references customers(customer_id),
            order_date text,
            amount real,
            status text
        );
        create table products (sku text primary key, title text, category text);
        create table payroll (employee text, salary real);
        insert into customers values
            (1, 'Ada Lovelace', 'ada@example.com', 'Kuala Lumpur'),
            (2, 'Bea Miles', 'bea@example.com', 'Penang');
        insert into orders values
            (10, 1, '2026-01-02', 120.5, 'shipped'),
            (11, 2, '2026-01-03', 80.0, 'open');
        insert into products values ('SKU-A', 'Widget', 'tools'), ('SKU-B', 'Gadget', 'toys');
        insert into payroll values ('x', 1.0);
        """
    )
    con.commit()
    con.close()


SMALL_GRANTS = {"customers", "orders", "products"}
SMALL_ONTO = [
    {
        "kind": "rule",
        "payload": {
            "table": "orders",
            "name": "revenue",
            "description": "Revenue is the sum of orders.amount.",
        },
    }
]

# 40 entities. Each table: <entity>_id primary key, its own attributes, shared
# attribute names (status, created_at, notes, name), and FKs to parents.
_ENTITIES: list[tuple[str, list[str], list[str]]] = [
    ("region", ["region_name", "country_code", "timezone"], []),
    ("store", ["store_name", "opened_on", "floor_area_sqm"], ["region"]),
    ("department", ["dept_name", "cost_centre"], ["store"]),
    ("employee", ["full_name", "hire_date", "job_title", "base_salary"], ["department"]),
    ("customer", ["customer_name", "segment", "loyalty_tier", "birth_year"], ["region"]),
    ("category", ["category_name", "parent_group"], []),
    ("supplier", ["supplier_name", "risk_score", "last_audit_date"], ["region"]),
    ("product", ["product_name", "unit_price", "pack_size", "shelf_life_days"],
     ["category", "supplier"]),
    ("warehouse", ["warehouse_name", "capacity_pallets", "is_cold_storage"], ["region"]),
    ("bin_location", ["aisle", "shelf_level", "max_weight_kg"], ["warehouse"]),
    ("inventory_count", ["counted_qty", "count_date", "variance_qty"],
     ["product", "bin_location"]),
    ("purchase_order", ["po_number", "expected_date", "po_total"], ["supplier", "warehouse"]),
    ("po_line", ["ordered_qty", "received_qty", "line_cost"], ["purchase_order", "product"]),
    ("sales_order", ["order_number", "order_date", "order_total"], ["customer", "store"]),
    ("order_line", ["quantity", "line_amount", "discount_pct"], ["sales_order", "product"]),
    ("invoice", ["invoice_number", "invoice_date", "due_date", "invoice_total"],
     ["sales_order"]),
    ("payment", ["paid_amount", "paid_on", "method"], ["invoice"]),
    ("refund", ["refund_amount", "refund_reason"], ["payment"]),
    ("return_request", ["return_reason", "returned_qty"], ["order_line"]),
    ("carrier", ["carrier_name", "scac_code", "on_time_rate"], []),
    ("vehicle", ["plate_number", "payload_kg", "fuel_type"], ["carrier"]),
    ("driver", ["driver_name", "licence_class"], ["carrier"]),
    ("route", ["route_code", "distance_km"], ["warehouse", "region"]),
    ("shipment", ["shipped_on", "delivered_on", "weight_kg", "freight_cost"],
     ["sales_order", "carrier", "route"]),
    ("fuel_log", ["litres", "fuel_cost", "odometer_km"], ["vehicle", "driver"]),
    ("maintenance", ["service_date", "service_cost", "workshop"], ["vehicle"]),
    ("complaint", ["complaint_text", "severity", "resolved_on"], ["customer", "sales_order"]),
    ("survey", ["nps_score", "survey_date", "comment"], ["customer"]),
    ("campaign", ["campaign_name", "budget_amount", "start_date", "end_date"], ["channel"]),
    ("channel", ["channel_name", "is_online"], []),
    ("promotion", ["promo_code", "discount_rate"], ["campaign", "product"]),
    ("price_list", ["list_price", "valid_from", "valid_to"], ["product", "currency"]),
    ("currency", ["iso_code", "fx_rate_to_myr"], []),
    ("tax_rate", ["tax_code", "rate_pct"], ["region"]),
    ("budget", ["fiscal_year", "budget_myr", "spent_myr"], ["department"]),
    ("project", ["project_name", "go_live_date"], ["department"]),
    ("timesheet", ["work_date", "hours_logged"], ["employee", "project"]),
    ("asset", ["asset_tag", "purchase_cost", "depreciation_years"], ["department"]),
    ("audit_log", ["action", "actor", "logged_at"], []),
    ("vendor_contract", ["contract_value", "signed_on", "renewal_date"], ["supplier"]),
]
_SHARED = ["status", "created_at", "notes", "name"]


def wide_tables() -> tuple[dict[str, sl.Table], list[sl.Edge]]:
    tables: dict[str, sl.Table] = {}
    edges: list[sl.Edge] = []
    for entity, attrs, parents in _ENTITIES:
        cols = [sl.Column(f"{entity}_id", "INTEGER", True)]
        for parent in parents:
            cols.append(sl.Column(f"{parent}_id", "INTEGER", False))
            edges.append(sl.Edge(entity, f"{parent}_id", parent, f"{parent}_id"))
        for attr in attrs:
            cols.append(sl.Column(attr, "TEXT", False))
        for attr in _SHARED:
            cols.append(sl.Column(attr, "TEXT", False))
        tables[entity] = sl.Table(entity, entity, tuple(cols))
    return tables, edges


#: Synthetic questions and the columns a correct statement reads.
WIDE_GOLD: list[tuple[str, set[tuple[str, str]]]] = [
    (
        "total freight cost of shipments by carrier name",
        {("shipment", "freight_cost"), ("carrier", "carrier_name"),
         ("shipment", "carrier_id"), ("carrier", "carrier_id")},
    ),
    (
        "average risk score of suppliers per region name",
        {("supplier", "risk_score"), ("region", "region_name"),
         ("supplier", "region_id"), ("region", "region_id")},
    ),
    (
        "which products have the longest shelf life days",
        {("product", "product_name"), ("product", "shelf_life_days")},
    ),
    (
        "hours logged per project name in the timesheet",
        {("timesheet", "hours_logged"), ("project", "project_name"),
         ("timesheet", "project_id"), ("project", "project_id")},
    ),
    (
        "sum of refund amount by refund reason",
        {("refund", "refund_amount"), ("refund", "refund_reason")},
    ),
    (
        "number of cold storage warehouses",
        {("warehouse", "is_cold_storage"), ("warehouse", "warehouse_id")},
    ),
    (
        "invoice total for each customer segment",
        {("invoice", "invoice_total"), ("customer", "segment"),
         ("invoice", "sales_order_id"), ("sales_order", "sales_order_id"),
         ("sales_order", "customer_id"), ("customer", "customer_id")},
    ),
    (
        "fuel cost per vehicle plate number",
        {("fuel_log", "fuel_cost"), ("vehicle", "plate_number"),
         ("fuel_log", "vehicle_id"), ("vehicle", "vehicle_id")},
    ),
    (
        "average nps score of surveys by customer loyalty tier",
        {("survey", "nps_score"), ("customer", "loyalty_tier"),
         ("survey", "customer_id"), ("customer", "customer_id")},
    ),
    (
        "received quantity of purchase order lines per supplier name",
        {("po_line", "received_qty"), ("supplier", "supplier_name"),
         ("po_line", "purchase_order_id"), ("purchase_order", "purchase_order_id"),
         ("purchase_order", "supplier_id"), ("supplier", "supplier_id")},
    ),
    (
        "campaign budget amount by channel name",
        {("campaign", "budget_amount"), ("channel", "channel_name"),
         ("campaign", "channel_id"), ("channel", "channel_id")},
    ),
    (
        "depreciation years of assets with purchase cost over 5000",
        {("asset", "depreciation_years"), ("asset", "purchase_cost")},
    ),
]


def wide_db(path: Path) -> None:
    tables, edges = wide_tables()
    con = sqlite3.connect(path)
    for key, table in tables.items():
        parts = []
        for col in table.columns:
            typ = "integer" if col.name.endswith("_id") else "text"
            parts.append(f"{col.name} {typ}" + (" primary key" if col.pk else ""))
        for edge in edges:
            if edge.left == key:
                parts.append(
                    f"foreign key ({edge.left_col}) references {edge.right}({edge.right_col})"
                )
        con.execute(f"create table {key} ({', '.join(parts)})")
    con.commit()
    con.close()


class Script:
    def __init__(self, steps: list[Any]) -> None:
        self.steps = steps
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        self.calls.append({"messages": json.loads(json.dumps(messages)), "tools": tools})
        step = self.steps[min(len(self.calls) - 1, len(self.steps) - 1)]
        reply = step(messages) if callable(step) else step
        reply.setdefault("cost_usd", 0.0)
        return reply


def _use(name: str, args: dict[str, Any], tool_id: str = "t") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": tool_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }


def _first_prefix(script: Script) -> str:
    return str(script.calls[0]["messages"][0]["content"][0]["text"])


def _tail(prefix: str) -> str:
    """Everything after the system prompt and the prompt_version line."""
    head = system_prompt() + "\n\n" + f"prompt_version: {prompt_version()}" + "\n\n"
    assert prefix.startswith(head)
    return prefix[len(head):]


def _stop_after_first(_messages: list[dict[str, Any]]) -> dict[str, Any]:
    # No tool call and no text: the loop ends with no rows. Only the prompt matters here.
    return {"choices": [{"message": {"role": "assistant", "content": ""}}]}


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(sl.ENV, raising=False)
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "0")
    monkeypatch.setattr(
        "dms_executor.learned_memory.examples_context", lambda *_a, **_k: ""
    )
    reset_cache()


def _ask(db: Path, question: str, grants: set[str], onto: Any = None) -> tuple[Script, dict]:
    script = Script([_stop_after_first])
    result = run_plain(
        question,
        warehouse=db,
        grantable=grants,
        dialect="sqlite",
        space_id="s",
        session_id="a",
        chat=script,
        ontology_items=onto,
        skip_compose=True,
    )
    return script, result


# ---------------------------------------------------------------- flag
def test_flag_is_the_word_hybrid_only() -> None:
    assert sl.enabled(env={}) is False
    assert sl.enabled(env={sl.ENV: ""}) is False
    assert sl.enabled(env={sl.ENV: "1"}) is False
    assert sl.enabled(env={sl.ENV: "on"}) is False
    assert sl.enabled(env={sl.ENV: "bm25"}) is False
    assert sl.enabled(env={sl.ENV: "hybrid"}) is True
    assert sl.enabled(env={sl.ENV: " Hybrid\n"}) is True


# ---------------------------------------------------------------- flag off
@pytest.mark.parametrize("raw", [None, "", "0", "off", "1"])
def test_flag_off_prefix_is_the_old_prompt_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str | None
) -> None:
    if raw is not None:
        monkeypatch.setenv(sl.ENV, raw)
    db = tmp_path / "small.sqlite"
    small_db(db)
    script, result = _ask(db, "revenue by city", SMALL_GRANTS, SMALL_ONTO)
    prefix = _first_prefix(script)
    golden = GOLDEN.read_text(encoding="utf-8")
    assert _tail(prefix) == golden
    # The same text the cached map holds, and no linker trace on the result.
    mapped = schema_map(
        db, SMALL_GRANTS, dialect="sqlite", space_id="s", ontology_items=SMALL_ONTO
    )
    assert prefix == mapped["prefix"]
    assert "schema_link" not in result
    assert "<schema_left_out>" not in prefix
    assert "# Table:" not in prefix


def test_flag_off_prefix_is_question_independent(tmp_path: Path) -> None:
    db = tmp_path / "small.sqlite"
    small_db(db)
    first, _ = _ask(db, "revenue by city", SMALL_GRANTS, SMALL_ONTO)
    second, _ = _ask(db, "list product titles", SMALL_GRANTS, SMALL_ONTO)
    assert _first_prefix(first) == _first_prefix(second)


# ---------------------------------------------------------------- flag on, small
def test_flag_on_small_schema_is_sent_whole_in_mschema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(sl.ENV, "hybrid")
    db = tmp_path / "small.sqlite"
    small_db(db)
    script, result = _ask(db, "revenue by city", SMALL_GRANTS, SMALL_ONTO)
    prefix = _first_prefix(script)
    tail = _tail(prefix)
    assert tail.startswith("<schema>\n# Table: customers\n[\n")
    assert "(customer_id:INTEGER, Primary Key" in prefix
    assert "(customer_id:INTEGER, Examples: [1, 2])" in prefix
    fks = prefix.split("# Foreign keys\n", 1)[1].split("\n</schema>", 1)[0].splitlines()
    assert "orders.customer_id=customers.customer_id" in fks
    assert "Examples: [Kuala Lumpur, Penang]" in prefix
    # The personal column is masked, as in the old block.
    assert "ada@example.com" not in prefix
    assert "DMSMASK_email_" in prefix
    assert "<schema_left_out>" not in prefix
    assert "Revenue is the sum of orders.amount." in prefix
    assert "<ungranted_tables>\npayroll\n</ungranted_tables>" in prefix
    meta = result["schema_link"]
    assert meta["whole"] is True
    assert meta["left_tables"] == []
    assert meta["columns_sent"] == meta["columns_total"] == 12


# ---------------------------------------------------------------- flag on, wide
def _all_names(tables: dict[str, sl.Table]) -> set[tuple[str, str]]:
    return {(key, col.name) for key, table in tables.items() for col in table.columns}


def test_wide_schema_has_40_tables_and_300_columns() -> None:
    tables, edges = wide_tables()
    assert len(tables) == 40
    assert len(_all_names(tables)) >= 300
    assert len(edges) >= 40


@pytest.mark.parametrize("question,gold", WIDE_GOLD)
def test_wide_schema_selection_keeps_every_gold_column(
    question: str, gold: set[tuple[str, str]]
) -> None:
    tables, edges = wide_tables()
    selection = sl.select(question, tables, edges)
    kept = {(t, c) for t, cols in selection.columns.items() for c in cols}
    assert gold <= kept, sorted(gold - kept)
    assert selection.whole is False
    sent = sum(len(cols) for cols in selection.columns.values())
    # Keys are kept past the budget; the rest of the 300+ columns stay out.
    assert sent <= sl.COLUMN_BUDGET + 12
    assert sent < len(_all_names(tables)) / 4


def test_wide_schema_gold_column_recall_and_prompt_size() -> None:
    tables, edges = wide_tables()
    full = sl.render_mschema(
        sl.Selection(
            tables=list(tables),
            columns={k: [c.name for c in t.columns] for k, t in tables.items()},
            left_tables=[],
            left_columns={},
            edges=list(edges),
        ),
        tables,
    )
    hit = total = 0
    sizes: list[int] = []
    for question, gold in WIDE_GOLD:
        selection = sl.select(question, tables, edges)
        kept = selection.kept()
        hit += sum(1 for t, c in gold if (t, c.casefold()) in kept)
        total += len(gold)
        text = sl.render_mschema(selection, tables) + sl.render_left_out(selection, tables)
        sizes.append(len(text))
    assert hit == total
    # The selection plus the names it left out is well under the whole schema.
    assert max(sizes) < len(full) * 0.6


def test_join_walk_brings_the_bridge_table_and_its_keys() -> None:
    tables, edges = wide_tables()
    # invoice -> sales_order -> customer: sales_order is named nowhere in the question.
    selection = sl.select("invoice total for each customer segment", tables, edges)
    assert "sales_order" in selection.tables
    assert "sales_order" in selection.bridges
    cols = set(selection.columns["sales_order"])
    assert {"sales_order_id", "customer_id"} <= cols
    rendered = sl.render_mschema(selection, tables)
    assert "invoice.sales_order_id=sales_order.sales_order_id" in rendered
    assert "sales_order.customer_id=customer.customer_id" in rendered


def test_primary_keys_are_always_kept() -> None:
    tables, edges = wide_tables()
    selection = sl.select("fuel cost per vehicle plate number", tables, edges)
    for key in selection.tables:
        pks = [c.name for c in tables[key].columns if c.pk]
        assert set(pks) <= set(selection.columns[key])


def test_left_out_block_names_every_table_and_column_not_sent() -> None:
    """SILENT-CAPS: sent plus named-as-left-out is the whole granted schema."""
    tables, edges = wide_tables()
    selection = sl.select("total freight cost of shipments by carrier name", tables, edges)
    sent = sl.render_mschema(selection, tables)
    left = sl.render_left_out(selection, tables)
    assert left.startswith("The schema block is a selection for this question.")
    assert "describe_table" in left
    named_tables = set(re.search(r"^tables: (.*)$", left, re.M).group(1).split(", "))  # type: ignore[union-attr]
    named_cols: dict[str, set[str]] = {}
    for match in re.finditer(r"^columns of (\w+): (.*)$", left, re.M):
        named_cols[match.group(1)] = set(match.group(2).split(", "))
    sent_tables = set(re.findall(r"^# Table: (\w+)$", sent, re.M))
    assert sent_tables | named_tables == set(tables)
    assert not sent_tables & named_tables
    for key in sent_tables:
        body = sent.split(f"# Table: {key}\n", 1)[1].split("]")[0]
        shown = set(re.findall(r"^\((\w+):", body, re.M))
        everything = {c.name for c in tables[key].columns}
        assert shown | named_cols.get(key, set()) == everything
        assert not shown & named_cols.get(key, set())


def test_nothing_scored_still_names_the_rest() -> None:
    tables, edges = wide_tables()
    selection = sl.select("zzqx", tables, edges)
    assert selection.tables
    left = sl.render_left_out(selection, tables)
    assert len(selection.left_tables) == 40 - len(selection.tables)
    for key in selection.left_tables:
        assert key in left


def test_ontology_synonym_links_a_cryptic_column() -> None:
    tables = {
        "fact_x": sl.Table(
            "fact_x",
            "fact_x",
            tuple(
                [sl.Column("fx_id", "INTEGER", True)]
                + [sl.Column(f"amt_{i}", "REAL", False) for i in range(20)]
                + [sl.Column(f"dim_{i}", "TEXT", False) for i in range(30)]
            ),
        )
    }
    onto = [
        {
            "kind": "measure",
            "payload": {
                "name": "net_revenue",
                "grain": "fact_x",
                "expression": "SUM(amt_17)",
                "synonyms": ["turnover"],
            },
        }
    ]
    by_table, by_col = sl.ontology_text_by_target(onto, tables)
    assert ("fact_x", "amt_17") in by_col
    plain = sl.select("turnover by quarter", tables, [], column_budget=10)
    linked = sl.select(
        "turnover by quarter",
        tables,
        [],
        onto_tables=by_table,
        onto_cols=by_col,
        column_budget=10,
    )
    assert "amt_17" not in plain.columns["fact_x"]
    assert "amt_17" in linked.columns["fact_x"]
    assert "net_revenue" in sl.render_mschema(linked, tables, onto_cols=by_col)


def test_abbreviated_column_names_meet_whole_words() -> None:
    assert sl.norm_text("AdmFName1") == "adm f name 1"
    assert "p4writ" in sl.prefix_text("AvgScrWrite", query=False).split()
    assert "p4writ" in sl.prefix_text("average writing score", query=True).split()
    assert "p3adm" in sl.prefix_text("administrator", query=True).split()
    cols = [sl.Column("rec_id", "INTEGER", True), sl.Column("AvgScrWrite", "REAL", False)]
    cols += [sl.Column(f"Metric{chr(65 + i)}{chr(65 + j)}", "REAL", False)
             for i in range(6) for j in range(8)]
    tables = {"scores": sl.Table("scores", "scores", tuple(cols))}
    picked = sl.select("average writing score", tables, [], column_budget=6)
    assert "AvgScrWrite" in picked.columns["scores"]


def test_a_top_column_brings_its_table_past_the_table_rank() -> None:
    tables, edges = wide_tables()
    selection = sl.select(
        "customer name, customer segment, customer loyalty tier and the carrier scac code",
        tables,
        edges,
        table_k=1,
    )
    assert selection.tables[0] == "customer"
    assert "carrier" in selection.tables
    assert "scac_code" in selection.columns["carrier"]


def test_value_hit_and_embedder_are_optional_signals() -> None:
    tables = {
        "t": sl.Table(
            "t",
            "t",
            tuple(
                [sl.Column("t_id", "INTEGER", True)]
                + [sl.Column(f"c{i}", "TEXT", False) for i in range(60)]
            ),
        )
    }
    base = sl.select("shipped orders", tables, [], column_budget=8)
    assert "c42" not in base.columns["t"]
    hit = sl.select("shipped orders", tables, [], value_hits={("t", "c42")}, column_budget=8)
    assert "c42" in hit.columns["t"]

    def embedder(texts: list[str]) -> list[list[float]]:
        # texts[0] is the question; the rest are normalised column docs ("c 7 c 7").
        return [[1.0, 0.0] if i == 0 or "7" in text.split() else [0.0, 1.0]
                for i, text in enumerate(texts)]

    embedded = sl.select("shipped orders", tables, [], embedder=embedder, column_budget=8)
    assert "c7" in embedded.columns["t"]

    def broken(_texts: list[str]) -> Any:
        raise RuntimeError("no model")

    # A failing embedder is BM25 only, not an error.
    assert sl.select("shipped orders", tables, [], embedder=broken, column_budget=8).tables


# ---------------------------------------------------------------- plain path, wide
def test_flag_on_wide_plain_prefix_is_selected_and_names_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "wide.sqlite"
    wide_db(db)
    tables, _edges = wide_tables()
    grants = set(tables)
    question = "total freight cost of shipments by carrier name"
    off_script, _ = _ask(db, question, grants)
    off_prefix = _first_prefix(off_script)
    monkeypatch.setenv(sl.ENV, "hybrid")
    on_script, result = _ask(db, question, grants)
    on_prefix = _first_prefix(on_script)
    assert "# Table: shipment" in on_prefix
    assert "# Table: carrier" in on_prefix
    assert "(freight_cost:TEXT" in on_prefix
    assert "(carrier_name:TEXT" in on_prefix
    assert "shipment.carrier_id=carrier.carrier_id" in on_prefix
    assert "<schema_left_out>" in on_prefix
    left = on_prefix.split("<schema_left_out>\n", 1)[1].split("\n</schema_left_out>", 1)[0]
    meta = result["schema_link"]
    assert meta["whole"] is False
    assert meta["columns_total"] == len(_all_names(tables))
    for name in meta["left_tables"]:
        assert name in left
    assert len(on_prefix) < len(off_prefix) * 0.6
    # The prompt changes per question when the flag is on. The map is built once.
    other, _ = _ask(db, "hours logged per project name in the timesheet", grants)
    assert _first_prefix(other) != on_prefix
    assert cache_builds() == 1

    # A table the selection left out is still described by the tool.
    seen: dict[str, Any] = {}

    def step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        if len(script.calls) == 1:
            return _use("describe_table", {"table": "audit_log"}, "d1")
        # A reply with no SQL is nudged once (HARNESS-PRECISION-01): keep the tool result.
        seen.setdefault("payload", messages[-1]["content"])
        return {"choices": [{"message": {"role": "assistant", "content": ""}}]}

    script = Script([step])
    run_plain(
        "freight cost by carrier",
        warehouse=db,
        grantable=set(tables),
        dialect="sqlite",
        space_id="s",
        session_id="a",
        chat=script,
        skip_compose=True,
    )
    prefix = _first_prefix(script)
    assert "# Table: audit_log" not in prefix
    assert "audit_log" in prefix.split("<schema_left_out>", 1)[1]
    described = json.loads(seen["payload"])
    assert described["table"] == "audit_log"
    assert {c["name"] for c in described["columns"]} >= {"audit_log_id", "actor"}


def test_selector_failure_sends_the_whole_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "small.sqlite"
    small_db(db)
    off_script, _ = _ask(db, "revenue by city", SMALL_GRANTS, SMALL_ONTO)
    monkeypatch.setenv(sl.ENV, "hybrid")

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("x")

    monkeypatch.setattr(sl, "select", boom)
    script, result = _ask(db, "revenue by city", SMALL_GRANTS, SMALL_ONTO)
    assert _first_prefix(script) == _first_prefix(off_script)
    assert result["schema_link"] == {"mode": "hybrid", "failed": "RuntimeError"}


def test_value_profile_is_read_only_when_value_link_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import value_link

    db = tmp_path / "small.sqlite"
    small_db(db)
    monkeypatch.setenv(sl.ENV, "hybrid")
    monkeypatch.delenv(value_link.FLAG, raising=False)
    calls: list[str] = []
    real = value_link.column_hits

    def spy(question: str, **kwargs: Any) -> set[tuple[str, str]]:
        calls.append(question)
        return real(question, **kwargs)

    monkeypatch.setattr(value_link, "column_hits", spy)
    _ask(db, "shipped orders", SMALL_GRANTS)
    assert calls == []
    monkeypatch.setenv(value_link.FLAG, "1")
    value_link.reset()
    _ask(db, "shipped orders", SMALL_GRANTS)
    assert calls == ["shipped orders"]
    # The cleared status column holds the literal the question names.
    hits = real("shipped orders", warehouse=db, grantable=SMALL_GRANTS, dialect="sqlite")
    assert ("orders", "status") in hits
    value_link.reset()


def test_map_build_holds_the_link_inputs(tmp_path: Path) -> None:
    db = tmp_path / "small.sqlite"
    small_db(db)
    built = _build_map(
        db, SMALL_GRANTS, dialect="sqlite", space_id="s", ontology_items=SMALL_ONTO
    )
    name, note, cols = built["link_tables"]["orders"]
    assert name == "orders" and note == ""
    assert [c[0] for c in cols] == ["order_id", "customer_id", "order_date", "amount", "status"]
    assert "Revenue is the sum of orders.amount." in built["onto_text"]
