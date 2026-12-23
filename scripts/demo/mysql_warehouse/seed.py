"""Malaysia warehouse demo: a deterministic MySQL 8 seed (demo fixture only).

Synthetic data for a Malaysian FMCG distributor with four warehouses. This file is
a demo and eval fixture. Nothing in ``packages/`` or ``apps/`` reads it, and no
product code may (founder rule, 2026-12-18 20:51 SGT: DMS stays dataset-agnostic).

  # MySQL dump (DDL + batched INSERTs), the row fingerprint, and a summary
  python scripts/demo/mysql_warehouse/seed.py --sql data/demo/mysql_warehouse/seed.sql

  # The same rows in DuckDB (the sandbox gold engine, see eval/mysql_warehouse)
  python scripts/demo/mysql_warehouse/seed.py --duckdb /tmp/wh.duckdb

Same ``--seed`` rebuilds byte-identical SQL. The stock ledger ties out: for every
warehouse and SKU, the nightly snapshot equals the running sum of
``stock_movements`` (an OPENING movement carries the first balance). Receipts,
shipments and cycle-count adjustments are the only other movement types, and each
one points back at its source row through ``reference``.

History: 2025-01-01 to 2026-11-30 (23 months). The Kuching warehouse opens on
2025-07-01. Seasonality follows the Malaysian calendar (Chinese New Year, Hari
Raya Aidilfitri, Deepavali, 11.11 / 12.12, year end). A handful of SKUs are pushed
toward stockout in the last ten weeks (demand surge plus a late supplier); a
handful are slow or dead stock. Which ones end up at risk is not typed here: it is
whatever the simulation produces, and the gold SQL reads it from the rows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SEED = 20261218
START = date(2025, 1, 1)
END = date(2026, 11, 30)
DEFAULT_SQL = ROOT / "data" / "demo" / "mysql_warehouse" / "seed.sql"
INSERT_BATCH = 1000

# --------------------------------------------------------------------------------------
# Schema: one definition, rendered to MySQL 8 DDL and to DuckDB DDL.
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Col:
    name: str
    mysql: str
    duck: str
    kind: str  # int | dec2 | str | date | datetime
    nullable: bool = False
    comment: str = ""


@dataclass(frozen=True)
class Table:
    name: str
    cols: tuple[Col, ...]
    pk: tuple[str, ...]
    fks: tuple[tuple[str, str, str], ...] = ()  # (column, parent table, parent column)
    indexes: tuple[tuple[str, ...], ...] = ()
    comment: str = ""

    @property
    def col_names(self) -> list[str]:
        return [c.name for c in self.cols]


def _i(name: str, *, nullable: bool = False, comment: str = "") -> Col:
    return Col(name, "INT", "INTEGER", "int", nullable, comment)


def _flag(name: str, comment: str = "") -> Col:
    # MySQL BOOLEAN is TINYINT(1). DuckDB gets TINYINT too, so both engines hold 0/1.
    return Col(name, "TINYINT(1)", "TINYINT", "int", False, comment)


def _s(name: str, n: int, *, nullable: bool = False, comment: str = "") -> Col:
    return Col(name, f"VARCHAR({n})", "VARCHAR", "str", nullable, comment)


def _money(name: str, comment: str = "") -> Col:
    return Col(name, "DECIMAL(12,2)", "DECIMAL(12,2)", "dec2", False, comment)


def _d(name: str, *, nullable: bool = False, comment: str = "") -> Col:
    return Col(name, "DATE", "DATE", "date", nullable, comment)


def _ts(name: str, comment: str = "") -> Col:
    return Col(name, "DATETIME", "TIMESTAMP", "datetime", False, comment)


SCHEMA: tuple[Table, ...] = (
    Table(
        "warehouses",
        (
            _i("warehouse_id"),
            _s("warehouse_code", 10),
            _s("warehouse_name", 60),
            _s("city", 40),
            _s("state", 40),
            _d("opened_on"),
        ),
        ("warehouse_id",),
        comment="Distribution centres in Malaysia",
    ),
    Table(
        "zones",
        (
            _i("zone_id"),
            _i("warehouse_id"),
            _s("zone_code", 10),
            _s("zone_type", 20, comment="ambient, bulk, chilled or returns"),
        ),
        ("zone_id",),
        (("warehouse_id", "warehouses", "warehouse_id"),),
    ),
    Table(
        "locations",
        (
            _i("location_id"),
            _i("zone_id"),
            _s("location_code", 20),
            _i("capacity_units"),
            _flag("is_active", "1 = in use, 0 = blocked"),
        ),
        ("location_id",),
        (("zone_id", "zones", "zone_id"),),
        comment="Storage bins",
    ),
    Table(
        "suppliers",
        (
            _i("supplier_id"),
            _s("supplier_code", 10),
            _s("supplier_name", 80),
            _s("country", 2, comment="ISO 3166-1 alpha-2"),
            _i("contracted_lead_time_days"),
            _flag("is_active"),
        ),
        ("supplier_id",),
    ),
    Table(
        "skus",
        (
            _i("sku_id"),
            _s("sku_code", 12),
            _s("sku_name", 80),
            _s("category", 30),
            _s("uom", 10, comment="unit of measure"),
            _i("supplier_id"),
            _money("unit_cost", "MYR per unit"),
            _money("list_price", "MYR per unit"),
            _i("reorder_point", comment="units on hand per warehouse that trigger a PO"),
            _i("reorder_qty", comment="units ordered per PO"),
            _i("lead_time_days", comment="planned lead time in days"),
            _flag("is_active"),
        ),
        ("sku_id",),
        (("supplier_id", "suppliers", "supplier_id"),),
    ),
    Table(
        "customers",
        (
            _i("customer_id"),
            _s("customer_name", 80),
            _s("channel", 20),
            _s("state", 40),
        ),
        ("customer_id",),
    ),
    Table(
        "inbound_receipts",
        (
            _i("receipt_id"),
            _s("po_number", 16),
            _i("supplier_id"),
            _i("warehouse_id"),
            _i("sku_id"),
            _d("ordered_on"),
            _d("expected_on"),
            _d("received_on", nullable=True, comment="NULL while the PO is open"),
            _i("qty_ordered"),
            _i("qty_received", comment="0 while the PO is open"),
            _money("unit_cost", "MYR per unit"),
        ),
        ("receipt_id",),
        (
            ("supplier_id", "suppliers", "supplier_id"),
            ("warehouse_id", "warehouses", "warehouse_id"),
            ("sku_id", "skus", "sku_id"),
        ),
        (("received_on",), ("ordered_on",)),
        comment="One purchase-order line and its receipt",
    ),
    Table(
        "outbound_orders",
        (
            _i("order_id"),
            _s("order_number", 16),
            _i("customer_id"),
            _i("warehouse_id"),
            _d("order_date"),
            _d("required_date"),
            _d("shipped_date", nullable=True),
            _s("status", 12, comment="shipped, partial, cancelled or open"),
        ),
        ("order_id",),
        (
            ("customer_id", "customers", "customer_id"),
            ("warehouse_id", "warehouses", "warehouse_id"),
        ),
        (("order_date",),),
    ),
    Table(
        "order_lines",
        (
            _i("order_line_id"),
            _i("order_id"),
            _i("line_no"),
            _i("sku_id"),
            _i("qty_ordered"),
            _i("qty_shipped"),
            _money("unit_price", "MYR per unit"),
        ),
        ("order_line_id",),
        (("order_id", "outbound_orders", "order_id"), ("sku_id", "skus", "sku_id")),
    ),
    Table(
        "stock_movements",
        (
            _i("movement_id"),
            _ts("movement_ts"),
            _i("warehouse_id"),
            _i("location_id"),
            _i("sku_id"),
            _s("movement_type", 12, comment="OPENING, RECEIPT, SHIPMENT or ADJUSTMENT"),
            _i("qty", comment="signed units: + in, - out"),
            _s("reference", 16, comment="po_number, order_number or CC-<count_id>"),
        ),
        ("movement_id",),
        (
            ("warehouse_id", "warehouses", "warehouse_id"),
            ("location_id", "locations", "location_id"),
            ("sku_id", "skus", "sku_id"),
        ),
        (("movement_ts",),),
    ),
    Table(
        "daily_stock_snapshots",
        (
            _d("snapshot_date"),
            _i("warehouse_id"),
            _i("sku_id"),
            _i("on_hand_qty", comment="units on hand at end of day"),
            _i("on_order_qty", comment="units on open POs at end of day"),
        ),
        ("snapshot_date", "warehouse_id", "sku_id"),
        (("warehouse_id", "warehouses", "warehouse_id"), ("sku_id", "skus", "sku_id")),
    ),
    Table(
        "cycle_counts",
        (
            _i("count_id"),
            _d("count_date"),
            _i("warehouse_id"),
            _i("location_id"),
            _i("sku_id"),
            _i("system_qty"),
            _i("counted_qty"),
            _s("counted_by", 40),
        ),
        ("count_id",),
        (
            ("warehouse_id", "warehouses", "warehouse_id"),
            ("location_id", "locations", "location_id"),
            ("sku_id", "skus", "sku_id"),
        ),
    ),
)

TABLES = {t.name: t for t in SCHEMA}

# --------------------------------------------------------------------------------------
# Reference data
# --------------------------------------------------------------------------------------

WAREHOUSES = (
    # id, code, name, city, state, opened, demand factor, has chilled
    (1, "WH-SA", "Shah Alam DC", "Shah Alam", "Selangor", date(2019, 3, 1), 1.00, True),
    (2, "WH-PR", "Prai Hub", "Prai", "Pulau Pinang", date(2020, 8, 1), 0.62, True),
    (3, "WH-PG", "Pasir Gudang DC", "Pasir Gudang", "Johor", date(2021, 5, 1), 0.70, False),
    (4, "WH-KC", "Kuching Depot", "Kuching", "Sarawak", date(2025, 7, 1), 0.28, False),
)

WAREHOUSE_STATES = {
    1: ("Selangor", "Kuala Lumpur", "Negeri Sembilan", "Pahang", "Perak"),
    2: ("Pulau Pinang", "Kedah", "Perlis", "Perak", "Kelantan"),
    3: ("Johor", "Melaka", "Negeri Sembilan"),
    4: ("Sarawak", "Sabah"),
}

SUPPLIERS = (
    # code, name, country, contracted lead, delay mean, delay sd, short-ship prob
    ("SUP-01", "Maju Jaya Foods Sdn Bhd", "MY", 7, 0.4, 1.2, 0.04),
    ("SUP-02", "Sungai Rasa Beverages Sdn Bhd", "MY", 6, 0.2, 1.0, 0.03),
    ("SUP-03", "Kedah Padi Mills Sdn Bhd", "MY", 10, 1.0, 2.0, 0.05),
    ("SUP-04", "Pelita Palm Oils Sdn Bhd", "MY", 8, 0.5, 1.5, 0.04),
    ("SUP-05", "Siam Golden Grains Co Ltd", "TH", 21, 2.5, 3.5, 0.06),
    ("SUP-06", "Nusantara Snacks PT", "ID", 18, 1.5, 3.0, 0.05),
    ("SUP-07", "Lembah Dairy Sdn Bhd", "MY", 4, 0.1, 0.8, 0.02),
    ("SUP-08", "Harimau Home Care Sdn Bhd", "MY", 9, 0.6, 1.6, 0.04),
    ("SUP-09", "Guangzhou Bright Household Co", "CN", 35, 4.0, 5.0, 0.07),
    ("SUP-10", "Mekong Coffee Traders JSC", "VN", 25, 3.0, 4.0, 0.06),
    ("SUP-11", "Seri Wangi Personal Care Sdn Bhd", "MY", 8, 0.3, 1.2, 0.03),
    ("SUP-12", "Borneo Frozen Foods Sdn Bhd", "MY", 6, 0.5, 1.5, 0.05),
    ("SUP-13", "Tasik Paper Products Sdn Bhd", "MY", 12, 1.0, 2.5, 0.04),
    # The late one: contracted 14 days, routinely much later.
    ("SUP-14", "Pantai Timur Trading Sdn Bhd", "MY", 14, 6.0, 4.0, 0.12),
)

# category, uom, cost range, margin, chilled, supplier codes, product stems, sizes
CATALOG = (
    (
        "Beverages",
        "pack",
        (6.0, 22.0),
        0.32,
        False,
        ("SUP-02", "SUP-10", "SUP-14"),
        (
            "Teh Tarik 3-in-1",
            "Kopi O Kaw",
            "White Coffee 3-in-1",
            "Chocolate Malt Drink",
            "Rose Syrup",
            "Soya Bean Drink",
            "Chrysanthemum Tea",
            "Isotonic Drink",
        ),
        ("10s", "20s", "30s", "1L", "6x250ml"),
    ),
    (
        "Snacks",
        "pack",
        (2.5, 12.0),
        0.38,
        False,
        ("SUP-06", "SUP-01", "SUP-14"),
        (
            "Prawn Crackers",
            "Kerepek Pisang",
            "Cream Crackers",
            "Peanut Cookies",
            "Seaweed Crisps",
            "Chicken Floss Rolls",
            "Kuih Bangkit",
            "Rempeyek",
        ),
        ("100g", "200g", "400g", "Tin 700g"),
    ),
    (
        "Rice & Grains",
        "bag",
        (14.0, 62.0),
        0.18,
        False,
        ("SUP-03", "SUP-05"),
        (
            "Local White Rice",
            "Fragrant Rice",
            "Basmati Rice",
            "Glutinous Rice",
            "Brown Rice",
            "Rolled Oats",
        ),
        ("1kg", "5kg", "10kg"),
    ),
    (
        "Cooking Oil",
        "bottle",
        (5.0, 38.0),
        0.16,
        False,
        ("SUP-04",),
        ("Palm Cooking Oil", "Canola Blend Oil", "Peanut Oil", "Sesame Oil"),
        ("1kg", "2kg", "5kg", "500ml"),
    ),
    (
        "Dairy",
        "pack",
        (3.0, 18.0),
        0.28,
        True,
        ("SUP-07",),
        ("Fresh Milk", "Yoghurt Cup", "Cultured Milk", "Cheddar Slices", "Butter Block"),
        ("200ml", "1L", "2L", "250g"),
    ),
    (
        "Frozen",
        "pack",
        (6.0, 28.0),
        0.30,
        True,
        ("SUP-12",),
        ("Chicken Nuggets", "Fish Balls", "Roti Canai", "Curry Puffs", "Frozen Prawns"),
        ("500g", "1kg", "20pcs"),
    ),
    (
        "Personal Care",
        "unit",
        (4.0, 30.0),
        0.42,
        False,
        ("SUP-11", "SUP-09"),
        ("Herbal Shampoo", "Body Wash", "Toothpaste", "Hand Sanitiser", "Baby Powder"),
        ("250ml", "500ml", "1L", "150g"),
    ),
    (
        "Household",
        "unit",
        (3.5, 45.0),
        0.36,
        False,
        ("SUP-08", "SUP-09", "SUP-13"),
        (
            "Dishwashing Liquid",
            "Floor Cleaner",
            "Laundry Detergent",
            "Tissue Box",
            "Kitchen Towel",
            "Garbage Bags",
        ),
        ("500ml", "2L", "3kg", "5s", "10s"),
    ),
)
SKU_COUNT = 120

CUSTOMER_CHANNELS = (
    ("Modern Trade", 0.30, 0.08),  # channel, share of customers, discount off list
    ("Traditional Trade", 0.35, 0.12),
    ("E-commerce", 0.15, 0.05),
    ("HoReCa", 0.20, 0.10),
)
CUSTOMER_STEMS = (
    "Kedai Runcit",
    "Pasar Mini",
    "Restoran",
    "Mart",
    "Supermarket",
    "Hypermart",
    "Online Store",
    "Cafe",
    "Grocer",
    "Trading",
)
CUSTOMER_PLACES = (
    "Seri",
    "Bintang",
    "Mutiara",
    "Cahaya",
    "Melati",
    "Indah",
    "Jaya",
    "Harmoni",
    "Sentosa",
    "Makmur",
    "Delima",
    "Kenanga",
)
COUNTERS = ("Aisyah", "Ravi", "Mei Ling", "Farid", "Siti", "Kumar", "Hafiz", "Wen Jie")

FESTIVALS = (
    # name, date, days before, uplift, categories (empty = all)
    ("Chinese New Year", date(2025, 1, 29), 21, 0.45, ("Beverages", "Snacks", "Cooking Oil")),
    ("Chinese New Year", date(2026, 2, 17), 21, 0.45, ("Beverages", "Snacks", "Cooking Oil")),
    (
        "Hari Raya Aidilfitri",
        date(2025, 3, 31),
        30,
        0.55,
        ("Rice & Grains", "Cooking Oil", "Snacks", "Beverages", "Frozen"),
    ),
    (
        "Hari Raya Aidilfitri",
        date(2026, 3, 20),
        30,
        0.55,
        ("Rice & Grains", "Cooking Oil", "Snacks", "Beverages", "Frozen"),
    ),
    ("Deepavali", date(2025, 10, 20), 14, 0.25, ("Snacks", "Cooking Oil", "Dairy")),
    ("Deepavali", date(2026, 11, 8), 14, 0.25, ("Snacks", "Cooking Oil", "Dairy")),
)
MONTH_FACTOR = {
    1: 0.95,
    2: 0.98,
    3: 1.05,
    4: 0.97,
    5: 0.96,
    6: 0.97,
    7: 0.98,
    8: 1.00,
    9: 1.01,
    10: 1.03,
    11: 1.08,
    12: 1.15,
}
DOW_FACTOR = {0: 1.08, 1: 1.05, 2: 1.04, 3: 1.03, 4: 1.06, 5: 0.55, 6: 0.12}
YEARLY_GROWTH = 0.08
SURGE_FROM = date(2026, 9, 20)  # stockout-track SKUs ramp from here
SLOWDOWN_FROM = date(2026, 3, 1)  # dead-stock SKUs stop selling from here


# --------------------------------------------------------------------------------------
# Small deterministic helpers
# --------------------------------------------------------------------------------------


def _money_q(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 30:
        return max(0, int(round(rng.gauss(lam, math.sqrt(lam)))))
    limit = math.exp(-lam)
    k, p = 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def _days(start: date, end: date) -> Iterator[date]:
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


# --------------------------------------------------------------------------------------
# The dataset
# --------------------------------------------------------------------------------------


@dataclass
class Sku:
    sku_id: int
    code: str
    name: str
    category: str
    uom: str
    supplier_id: int
    unit_cost: Decimal
    list_price: Decimal
    reorder_point: int
    reorder_qty: int
    lead_time_days: int
    is_active: int
    chilled: bool
    base_lines: float  # expected order lines per day at a factor-1.0 warehouse
    line_qty: float  # mean units per order line
    profile: str  # regular | slow | dead | surge


@dataclass
class Dataset:
    seed: int
    rows: dict[str, list[tuple[Any, ...]]] = field(default_factory=dict)
    skus: list[Sku] = field(default_factory=list)


def _build_reference(rng: random.Random, data: Dataset) -> dict[str, Any]:
    rows = data.rows
    rows["warehouses"] = [
        (wid, code, name, city, state, opened)
        for wid, code, name, city, state, opened, _f, _c in WAREHOUSES
    ]

    zones: list[tuple[Any, ...]] = []
    locations: list[tuple[Any, ...]] = []
    home_location: dict[tuple[int, str], list[int]] = {}  # (wh, zone_type) -> location ids
    zone_id = 0
    loc_id = 0
    for wid, code, _n, _ci, _st, _o, _f, chilled in WAREHOUSES:
        types = ["ambient", "bulk"] + (["chilled"] if chilled else []) + ["returns"]
        for letter, ztype in zip("ABCD", types, strict=False):
            zone_id += 1
            zones.append((zone_id, wid, f"{code[3:]}-{letter}", ztype))
            n_loc = {"ambient": 60, "bulk": 30, "chilled": 24, "returns": 6}[ztype]
            for i in range(n_loc):
                loc_id += 1
                aisle, bay = divmod(i, 6)
                cap = {"ambient": 400, "bulk": 2500, "chilled": 300, "returns": 200}[ztype]
                active = 0 if rng.random() < 0.06 else 1
                locations.append(
                    (
                        loc_id,
                        zone_id,
                        f"{code[3:]}-{letter}{aisle + 1:02d}-{bay + 1:02d}",
                        cap,
                        active,
                    )
                )
                if active and ztype in {"ambient", "chilled"}:
                    home_location.setdefault((wid, ztype), []).append(loc_id)
    rows["zones"] = zones
    rows["locations"] = locations

    supplier_ids = {}
    rows["suppliers"] = []
    for idx, (code, name, country, lead, *_rest) in enumerate(SUPPLIERS, start=1):
        supplier_ids[code] = idx
        rows["suppliers"].append((idx, code, name, country, lead, 1))

    # SKUs: spread over categories in proportion, deterministic names.
    weights = [len(c[6]) for c in CATALOG]
    per_cat = [max(4, round(SKU_COUNT * w / sum(weights))) for w in weights]
    while sum(per_cat) > SKU_COUNT:
        per_cat[per_cat.index(max(per_cat))] -= 1
    while sum(per_cat) < SKU_COUNT:
        per_cat[per_cat.index(min(per_cat))] += 1
    skus: list[Sku] = []
    sku_id = 0
    for (cat, uom, (cmin, cmax), margin, chilled, sups, stems, sizes), n in zip(
        CATALOG, per_cat, strict=True
    ):
        combos = [(s, z) for s in stems for z in sizes]
        rng.shuffle(combos)
        for stem, size in combos[:n]:
            sku_id += 1
            sup_code = sups[rng.randrange(len(sups))]
            sup = SUPPLIERS[supplier_ids[sup_code] - 1]
            cost = _money_q(rng.uniform(cmin, cmax))
            price = _money_q(float(cost) * (1 + margin + rng.uniform(-0.05, 0.05)))
            lead = max(2, sup[3] + rng.choice((-1, 0, 0, 0, 1, 2)))
            r = rng.random()
            base_lines = 0.45 * math.exp(rng.gauss(0, 0.7))
            profile = "regular"
            if r < 0.10:
                profile, base_lines = "slow", rng.uniform(0.01, 0.05)
            line_qty = rng.uniform(3, 18) if cat not in {"Rice & Grains"} else rng.uniform(4, 30)
            skus.append(
                Sku(
                    sku_id=sku_id,
                    code=f"SKU-{10000 + sku_id}",
                    name=f"{stem} {size}",
                    category=cat,
                    uom=uom,
                    supplier_id=supplier_ids[sup_code],
                    unit_cost=cost,
                    list_price=price,
                    reorder_point=0,
                    reorder_qty=0,
                    lead_time_days=lead,
                    is_active=1,
                    chilled=chilled,
                    base_lines=base_lines,
                    line_qty=line_qty,
                    profile=profile,
                )
            )

    # Dead stock: four regular SKUs stop selling in March 2026.
    regular = [s for s in skus if s.profile == "regular" and not s.chilled]
    for s in rng.sample(regular, 4):
        s.profile = "dead"
    # Stockout track: five regular SKUs, at least two from the late supplier.
    late_id = supplier_ids["SUP-14"]
    late = [s for s in skus if s.profile == "regular" and s.supplier_id == late_id]
    others = [s for s in skus if s.profile == "regular" and s.supplier_id != late_id]
    surge = rng.sample(late, min(3, len(late)))
    surge += rng.sample(others, 5 - len(surge))
    for s in surge:
        s.profile = "surge"
    # Two discontinued SKUs: inactive, still with stock lying around.
    for s in rng.sample([s for s in skus if s.profile == "slow"], 2):
        s.is_active = 0

    # Reorder policy: sized on planned demand at the largest warehouse, so the
    # smaller sites carry more cover (realistic for a single item master).
    for s in skus:
        daily_units = s.base_lines * s.line_qty * 1.2  # growth and festival headroom
        safety = 1.5 if s.profile != "surge" else 0.9
        s.reorder_point = max(5, int(math.ceil(daily_units * s.lead_time_days * safety)))
        s.reorder_qty = max(24, int(math.ceil(daily_units * rng.uniform(14, 30) / 12.0)) * 12)
        if s.profile == "slow":
            s.reorder_qty = max(s.reorder_qty, 120)
    data.skus = skus
    rows["skus"] = [
        (
            s.sku_id,
            s.code,
            s.name,
            s.category,
            s.uom,
            s.supplier_id,
            s.unit_cost,
            s.list_price,
            s.reorder_point,
            s.reorder_qty,
            s.lead_time_days,
            s.is_active,
        )
        for s in skus
    ]

    customers: list[tuple[Any, ...]] = []
    by_wh: dict[int, list[tuple[int, float]]] = {}
    cid = 0
    for wid, *_ in WAREHOUSES:
        n = {1: 34, 2: 22, 3: 24, 4: 10}[wid]
        for _ in range(n):
            cid += 1
            roll = rng.random()
            acc = 0.0
            channel = CUSTOMER_CHANNELS[-1][0]
            for ch, share, _disc in CUSTOMER_CHANNELS:
                acc += share
                if roll < acc:
                    channel = ch
                    break
            state = rng.choice(WAREHOUSE_STATES[wid])
            name = f"{rng.choice(CUSTOMER_PLACES)} {rng.choice(CUSTOMER_STEMS)} {cid:03d}"
            if rng.random() < 0.5:
                name += " Sdn Bhd"
            customers.append((cid, name, channel, state))
            by_wh.setdefault(wid, []).append((cid, math.exp(rng.gauss(0, 0.8))))
    rows["customers"] = customers
    return {
        "home_location": home_location,
        "customers_by_wh": by_wh,
        "customer_channel": {c[0]: c[2] for c in customers},
        "late_supplier": late_id,
    }


def _season(day: date, category: str) -> float:
    f = MONTH_FACTOR[day.month] * DOW_FACTOR[day.weekday()]
    f *= 1 + YEARLY_GROWTH * ((day - START).days / 365.0)
    for _name, fday, before, uplift, cats in FESTIVALS:
        delta = (fday - day).days
        if 0 <= delta <= before and (not cats or category in cats):
            # Ramps toward the festival, then a quiet first week after it.
            f *= 1 + uplift * (1 - delta / (before + 1))
        elif -7 <= delta < 0 and (not cats or category in cats):
            f *= 0.75
    if (day.month, day.day) in {(11, 11), (12, 12)}:
        f *= 1.6
    return f


def _profile_factor(s: Sku, day: date) -> float:
    if s.profile == "dead" and day >= SLOWDOWN_FROM:
        return 0.0
    if s.profile == "surge" and day >= SURGE_FROM:
        return 1.0 + 1.6 * min(1.0, (day - SURGE_FROM).days / 30.0)
    return 1.0


def generate(seed: int = DEFAULT_SEED) -> Dataset:
    rng = random.Random(seed)
    data = Dataset(seed=seed)
    ref = _build_reference(rng, data)
    rows = data.rows
    home_location: dict[tuple[int, str], list[int]] = ref["home_location"]
    discount = {ch: d for ch, _s, d in CUSTOMER_CHANNELS}
    sup_params = {i: s for i, s in enumerate(SUPPLIERS, start=1)}
    late_id = ref["late_supplier"]

    # Which SKU is stocked where, and in which bin.
    stocked: dict[int, list[Sku]] = {}
    bin_of: dict[tuple[int, int], int] = {}
    for wid, _c, _n, _ci, _st, _o, _f, chilled in WAREHOUSES:
        keep = []
        for s in data.skus:
            if s.chilled and not chilled:
                continue
            if wid == 4 and rng.random() < 0.35:
                continue
            if wid != 4 and rng.random() < 0.08:
                continue
            keep.append(s)
            ztype = "chilled" if s.chilled else "ambient"
            pool = home_location[(wid, ztype)]
            bin_of[(wid, s.sku_id)] = pool[rng.randrange(len(pool))]
        stocked[wid] = keep
    wh_factor = {w[0]: w[6] for w in WAREHOUSES}
    wh_open = {w[0]: max(START, w[5]) for w in WAREHOUSES}

    on_hand: dict[tuple[int, int], int] = {}
    # Open POs: (wh, sku) -> list of [receipt_index]
    open_pos: dict[tuple[int, int], list[int]] = {}
    receipts: list[list[Any]] = []  # mutable until received
    orders: list[tuple[Any, ...]] = []
    lines: list[tuple[Any, ...]] = []
    moves: list[tuple[Any, ...]] = []
    snaps: list[tuple[Any, ...]] = []
    counts: list[tuple[Any, ...]] = []
    arrivals: dict[date, list[int]] = {}

    def move(
        day: date, hour: int, minute: int, wid: int, sku_id: int, mtype: str, qty: int, ref_: str
    ) -> None:
        ts = datetime(day.year, day.month, day.day, hour, minute, 0)
        moves.append((len(moves) + 1, ts, wid, bin_of[(wid, sku_id)], sku_id, mtype, qty, ref_))

    def place_po(day: date, wid: int, s: Sku) -> None:
        sup = sup_params[s.supplier_id]
        delay = rng.gauss(sup[4], sup[5])
        if s.supplier_id == late_id and day >= date(2026, 8, 1):
            delay += 9  # the late supplier gets worse in the last quarter
        actual = max(1, int(round(s.lead_time_days + delay)))
        expected = day + timedelta(days=s.lead_time_days)
        arrive = day + timedelta(days=actual)
        qty = s.reorder_qty
        received_qty = qty
        if rng.random() < sup[6]:
            received_qty = int(qty * rng.uniform(0.6, 0.95))
        idx = len(receipts)
        po = f"PO-{250000 + idx + 1}"
        cost = s.unit_cost
        receipts.append(
            [
                idx + 1,
                po,
                s.supplier_id,
                wid,
                s.sku_id,
                day,
                expected,
                None,
                qty,
                0,
                cost,
                received_qty,
            ]
        )
        open_pos.setdefault((wid, s.sku_id), []).append(idx)
        arrivals.setdefault(arrive, []).append(idx)

    count_seq = 0
    for day in _days(START, END):
        # 0. Warehouses opening today get their first balance.
        for wid in stocked:
            if day != wh_open[wid]:
                continue
            for s in stocked[wid]:
                planned = s.base_lines * s.line_qty * wh_factor[wid]
                qty = int(s.reorder_point + planned * rng.uniform(8, 25))
                if s.profile == "slow":
                    qty = int(s.reorder_qty * rng.uniform(1.0, 2.5))
                on_hand[(wid, s.sku_id)] = qty
                move(day, 6, 0, wid, s.sku_id, "OPENING", qty, "OPENING")

        # 1. Morning receipts.
        for idx in arrivals.pop(day, []):
            rec = receipts[idx]
            wid, sku_id = rec[3], rec[4]
            rec[7] = day
            rec[9] = rec[11]
            on_hand[(wid, sku_id)] += rec[9]
            open_pos[(wid, sku_id)].remove(idx)
            if rec[9] > 0:
                move(day, 9, rng.randrange(0, 60), wid, sku_id, "RECEIPT", rec[9], rec[1])

        # 2. Orders, shipped the same day from stock on hand.
        for wid in stocked:
            if day < wh_open[wid]:
                continue
            demand: list[tuple[Sku, int]] = []
            for s in stocked[wid]:
                lam = s.base_lines * wh_factor[wid] * _season(day, s.category)
                lam *= _profile_factor(s, day)
                for _ in range(_poisson(rng, lam)):
                    q = max(1, int(round(rng.expovariate(1.0 / s.line_qty))))
                    demand.append((s, q))
            rng.shuffle(demand)
            custs = ref["customers_by_wh"][wid]
            cweights = [w for _c, w in custs]
            i = 0
            while i < len(demand):
                size = min(len(demand) - i, rng.choice((1, 1, 2, 2, 3, 4, 5)))
                chunk = demand[i : i + size]
                i += size
                order_id = len(orders) + 1
                onum = f"SO-{700000 + order_id}"
                cust = rng.choices(custs, weights=cweights)[0][0]
                channel = ref["customer_channel"][cust]
                is_open = day == END
                cancelled = (not is_open) and rng.random() < 0.012
                any_short = False
                line_rows = []
                for line_no, (s, q) in enumerate(chunk, start=1):
                    shipped = 0
                    if not (is_open or cancelled):
                        shipped = min(q, on_hand[(wid, s.sku_id)])
                        if shipped < q:
                            any_short = True
                        if shipped:
                            on_hand[(wid, s.sku_id)] -= shipped
                            move(
                                day,
                                rng.randrange(10, 18),
                                rng.randrange(0, 60),
                                wid,
                                s.sku_id,
                                "SHIPMENT",
                                -shipped,
                                onum,
                            )
                    price = _money_q(float(s.list_price) * (1 - discount[channel]))
                    line_rows.append((s.sku_id, q, shipped, price, line_no))
                if is_open:
                    status, shipped_date = "open", None
                elif cancelled:
                    status, shipped_date = "cancelled", None
                else:
                    status, shipped_date = ("partial" if any_short else "shipped"), day
                orders.append(
                    (order_id, onum, cust, wid, day, day + timedelta(days=2), shipped_date, status)
                )
                for sku_id, q, shipped, price, line_no in line_rows:
                    lines.append((len(lines) + 1, order_id, line_no, sku_id, q, shipped, price))

        # 3. Tuesday cycle counts: 15 bins per open warehouse.
        if day.weekday() == 1:
            for wid in stocked:
                if day < wh_open[wid]:
                    continue
                for s in rng.sample(stocked[wid], 15):
                    count_seq += 1
                    system = on_hand[(wid, s.sku_id)]
                    counted = system
                    roll = rng.random()
                    if system > 0 and roll < 0.16:
                        counted = max(0, system - max(1, int(system * rng.uniform(0.005, 0.04))))
                    elif system > 0 and roll < 0.20:
                        counted = system + max(1, int(system * rng.uniform(0.002, 0.02)))
                    counts.append(
                        (
                            count_seq,
                            day,
                            wid,
                            bin_of[(wid, s.sku_id)],
                            s.sku_id,
                            system,
                            counted,
                            rng.choice(COUNTERS),
                        )
                    )
                    if counted != system:
                        on_hand[(wid, s.sku_id)] = counted
                        move(
                            day,
                            19,
                            0,
                            wid,
                            s.sku_id,
                            "ADJUSTMENT",
                            counted - system,
                            f"CC-{count_seq}",
                        )

        # 4. End of day: reorder check, then the nightly snapshot.
        for wid in stocked:
            if day < wh_open[wid]:
                continue
            for s in stocked[wid]:
                key = (wid, s.sku_id)
                on_order = sum(receipts[j][8] for j in open_pos.get(key, ()))
                retired = s.profile == "dead" and day >= SLOWDOWN_FROM
                if s.is_active and not retired and on_hand[key] + on_order <= s.reorder_point:
                    place_po(day, wid, s)
                    on_order = sum(receipts[j][8] for j in open_pos.get(key, ()))
                snaps.append((day, wid, s.sku_id, on_hand[key], on_order))

    rows["inbound_receipts"] = [tuple(r[:11]) for r in receipts]
    rows["outbound_orders"] = orders
    rows["order_lines"] = lines
    rows["stock_movements"] = moves
    rows["daily_stock_snapshots"] = snaps
    rows["cycle_counts"] = counts
    for t in SCHEMA:
        assert t.name in rows, t.name
    return data


# --------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------


_CENT = Decimal("0.01")


def canon(col: Col, value: Any) -> str:
    """One text form per cell, used by the fingerprint on every engine."""
    if value is None:
        return "\\N"
    if col.kind == "int":
        return str(int(value))
    if col.kind == "dec2":
        d = value if isinstance(value, Decimal) else Decimal(str(value))
        if d.as_tuple().exponent != -2:
            d = d.quantize(_CENT, rounding=ROUND_HALF_UP)
        return str(d)
    if col.kind == "date":
        return value.isoformat()[:10]
    if col.kind == "datetime":
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value)


def table_digest(table: Table, rows: Iterable[Sequence[Any]]) -> tuple[int, str]:
    """(row count, sha256 of the canonical rows in primary-key order)."""
    pk_idx = [table.col_names.index(c) for c in table.pk]
    canon_rows = [tuple(canon(c, v) for c, v in zip(table.cols, r, strict=True)) for r in rows]
    canon_rows.sort(key=lambda r: tuple(_sort_key(table.cols[i], r[i]) for i in pk_idx))
    h = hashlib.sha256()
    for r in canon_rows:
        h.update(("\t".join(r) + "\n").encode("utf-8"))
    return len(canon_rows), h.hexdigest()


def _sort_key(col: Col, text: str) -> Any:
    return int(text) if col.kind == "int" else text


def fingerprint(data: Dataset) -> dict[str, Any]:
    tables = {}
    for t in SCHEMA:
        n, digest = table_digest(t, data.rows[t.name])
        tables[t.name] = {"rows": n, "sha256": digest}
    return {"seed": data.seed, "start": START.isoformat(), "end": END.isoformat(), "tables": tables}


def _mysql_literal(col: Col, value: Any) -> str:
    if value is None:
        return "NULL"
    if col.kind in {"int", "dec2"}:
        return canon(col, value)
    text = canon(col, value)
    return "'" + text.replace("\\", "\\\\").replace("'", "''") + "'"


def mysql_ddl() -> str:
    out = []
    for t in SCHEMA:
        parts = []
        for c in t.cols:
            null = "NULL" if c.nullable else "NOT NULL"
            cmt = f" COMMENT '{c.comment}'" if c.comment else ""
            parts.append(f"  `{c.name}` {c.mysql} {null}{cmt}")
        parts.append("  PRIMARY KEY (" + ", ".join(f"`{c}`" for c in t.pk) + ")")
        for cols in t.indexes:
            parts.append(
                f"  KEY `ix_{t.name}_{'_'.join(cols)}` (" + ", ".join(f"`{c}`" for c in cols) + ")"
            )
        for col, parent, pcol in t.fks:
            parts.append(
                f"  CONSTRAINT `fk_{t.name}_{col}` FOREIGN KEY (`{col}`) "
                f"REFERENCES `{parent}` (`{pcol}`)"
            )
        cmt = f" COMMENT='{t.comment}'" if t.comment else ""
        out.append(
            f"CREATE TABLE `{t.name}` (\n"
            + ",\n".join(parts)
            + f"\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci{cmt};\n"
        )
    return "\n".join(out)


def iter_mysql_dump(data: Dataset) -> Iterator[str]:
    yield (
        "-- Malaysia warehouse demo seed (synthetic). Generated by\n"
        f"-- scripts/demo/mysql_warehouse/seed.py --seed {data.seed}. Do not edit.\n"
        "SET NAMES utf8mb4;\nSET FOREIGN_KEY_CHECKS = 0;\nSET UNIQUE_CHECKS = 0;\n\n"
    )
    for t in reversed(SCHEMA):
        yield f"DROP TABLE IF EXISTS `{t.name}`;\n"
    yield "\n" + mysql_ddl() + "\n"
    for t in SCHEMA:
        rows = data.rows[t.name]
        cols = ", ".join(f"`{c}`" for c in t.col_names)
        for i in range(0, len(rows), INSERT_BATCH):
            values = ",\n".join(
                "(" + ", ".join(_mysql_literal(c, v) for c, v in zip(t.cols, r, strict=True)) + ")"
                for r in rows[i : i + INSERT_BATCH]
            )
            yield f"INSERT INTO `{t.name}` ({cols}) VALUES\n{values};\n"
    yield "\nSET UNIQUE_CHECKS = 1;\nSET FOREIGN_KEY_CHECKS = 1;\n"


def write_mysql_dump(data: Dataset, path: Path) -> str:
    """Write the dump and return its sha256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for chunk in iter_mysql_dump(data):
            fh.write(chunk)
            h.update(chunk.encode("utf-8"))
    return h.hexdigest()


def dump_sha256(data: Dataset) -> str:
    h = hashlib.sha256()
    for chunk in iter_mysql_dump(data):
        h.update(chunk.encode("utf-8"))
    return h.hexdigest()


def duckdb_ddl(table: Table) -> str:
    cols = ",\n".join(
        f'  "{c.name}" {c.duck}{"" if c.nullable else " NOT NULL"}' for c in table.cols
    )
    pk = ", ".join(f'"{c}"' for c in table.pk)
    return f'CREATE TABLE "{table.name}" (\n{cols},\n  PRIMARY KEY ({pk})\n)'


def load_duckdb(data: Dataset, path: Path | str, *, memory_limit: str = "1GB") -> None:
    """Write every table into a DuckDB file through Arrow (no row-by-row INSERT)."""
    import duckdb
    import pyarrow as pa

    con = duckdb.connect(str(path))
    try:
        con.sql(f"SET memory_limit = '{memory_limit}'")
        con.sql("SET temp_directory = '/tmp/duckdb_spill_mysql_wh'")
        for t in SCHEMA:
            con.sql(f'DROP TABLE IF EXISTS "{t.name}"')
            con.sql(duckdb_ddl(t))
            rows = data.rows[t.name]
            arrays = []
            for i, c in enumerate(t.cols):
                values = [r[i] for r in rows]
                if c.kind == "dec2":
                    arrays.append(pa.array(values, type=pa.decimal128(12, 2)))
                elif c.kind == "datetime":
                    arrays.append(pa.array(values, type=pa.timestamp("s")))
                elif c.kind == "date":
                    arrays.append(pa.array(values, type=pa.date32()))
                elif c.kind == "int":
                    arrays.append(pa.array(values, type=pa.int64()))
                else:
                    arrays.append(pa.array(values, type=pa.string()))
            batch = pa.Table.from_arrays(arrays, names=t.col_names)  # noqa: F841
            con.sql(f'INSERT INTO "{t.name}" SELECT * FROM batch')
    finally:
        con.close()


def summary(data: Dataset) -> dict[str, Any]:
    """A few facts about the generated rows, read from the rows, for the log."""
    snaps = data.rows["daily_stock_snapshots"]
    last = [r for r in snaps if r[0] == END]
    by_sku = {s.sku_id: s for s in data.skus}
    below_rop = sum(1 for r in last if r[3] < by_sku[r[2]].reorder_point)
    zero = sum(1 for r in last if r[3] == 0)
    return {
        "rows_total": sum(len(v) for v in data.rows.values()),
        "end_pairs": len(last),
        "end_pairs_below_reorder_point": below_rop,
        "end_pairs_zero_on_hand": zero,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--sql", type=Path, help="write the MySQL dump here")
    ap.add_argument("--duckdb", type=Path, help="write the same rows to this DuckDB file")
    ap.add_argument("--fingerprint", type=Path, help="write per-table row counts and sha256")
    args = ap.parse_args(argv)
    if not (args.sql or args.duckdb or args.fingerprint):
        args.sql = DEFAULT_SQL
    data = generate(args.seed)
    if args.sql:
        digest = write_mysql_dump(data, args.sql)
        print(f"sql={args.sql} sha256={digest}")
    if args.duckdb:
        load_duckdb(data, args.duckdb)
        print(f"duckdb={args.duckdb}")
    if args.fingerprint:
        fp = fingerprint(data)
        fp["mysql_dump_sha256"] = dump_sha256(data)
        args.fingerprint.parent.mkdir(parents=True, exist_ok=True)
        args.fingerprint.write_text(json.dumps(fp, indent=2) + "\n", encoding="utf-8")
        print(f"fingerprint={args.fingerprint}")
    for name in TABLES:
        print(f"{name}={len(data.rows[name])}")
    print(json.dumps(summary(data), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
