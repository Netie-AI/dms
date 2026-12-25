# ruff: noqa: E501 - column specs and seed tables read better on one line
"""ONTO-LAB: six synthetic messy companies with a known true ontology.

Extends the FDE-SCENARIOS format (``Table`` / ``Dataset``). Every name is invented
and every row comes from ``random.Random(seed)``. The truth (keys, links with
direction, bridges, measures with unit and currency, date roles, PII, value
spellings) is written by the generator that wrote the rows, never read back from
them by the thing being scored.

Companies: warehouse (3PL), saas, startup (spreadsheets as tables), fnb, lcc
(low cost airline), fsc (full service airline with codeshare).

Variants: ``declared`` (keys as they should be), ``nokeys`` (none declared),
``lies`` (wrong FK, duplicated business key, orphans, a bridge read as a direct
link). Truth is the same in all three: it describes the business, not the DDL.
"""

from __future__ import annotations

import copy
import random
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fde_scenarios"))

from scenarios import Table  # noqa: E402

COMPANIES = ("warehouse", "saas", "startup", "fnb", "lcc", "fsc")
TUNING = ("warehouse", "startup", "lcc")
HELD_OUT = ("saas", "fnb", "fsc")
VARIANTS = ("declared", "nokeys", "lies")


@dataclass
class Company:
    company: str
    title: str
    tables: list[Table] = field(default_factory=list)
    #: (child, column, parent, parent_column). Direction is child -> parent.
    links: list[tuple[str, str, str, str]] = field(default_factory=list)
    keys: dict[str, list[str]] = field(default_factory=dict)
    business_keys: dict[str, str] = field(default_factory=dict)
    bridges: set[str] = field(default_factory=set)
    #: (table, column, unit) - unit is a currency code, "multi" (per row), or a unit word.
    measures: list[tuple[str, str, str]] = field(default_factory=list)
    date_roles: list[tuple[str, str]] = field(default_factory=list)
    pii: list[tuple[str, str]] = field(default_factory=list)
    spellings: list[tuple[str, str]] = field(default_factory=list)
    #: lies variant only: what was lied about, for the report.
    lies: list[str] = field(default_factory=list)

    def table(self, name: str) -> Table:
        for t in self.tables:
            if t.name == name:
                return t
        raise KeyError(name)

    def add(
        self,
        name: str,
        spec: str,
        rows: list[tuple[Any, ...]],
        key: str = "",
        fks: str = "",
    ) -> None:
        """``spec`` is ``col:kind ...``; ``fks`` is ``col>table.col ...``."""
        columns = [tuple(part.split(":")) for part in spec.split()]
        pk = key.split("+") if key else []
        links = []
        for item in fks.split():
            col, _, target = item.partition(">")
            parent, _, pcol = target.partition(".")
            links.append((col, parent, pcol))
            self.links.append((name, col, parent, pcol))
        self.tables.append(Table(name, columns, pk, links, rows))  # type: ignore[arg-type]
        if pk:
            self.keys[name] = pk


def _day(r: random.Random, lo: date = date(2025, 1, 1), span: int = 540) -> date:
    return lo + timedelta(days=r.randrange(span))


def _ts(r: random.Random, lo: date = date(2025, 1, 1), span: int = 540) -> datetime:
    d = _day(r, lo, span)
    return datetime(d.year, d.month, d.day, r.randrange(24), r.randrange(60))


def _m(r: random.Random, lo: float, hi: float) -> float:
    return round(r.uniform(lo, hi), 2)


_FIRST = "Aina Bala Chen Devi Eusoff Farah Gopal Hana Imran Jia Kavitha Liyana Mei Nabil".split()
_LAST = "Rahman Tan Kumar Lim Ismail Wong Raj Ooi Yusof Lee Nair Goh".split()


def _person(r: random.Random) -> str:
    return f"{r.choice(_FIRST)} {r.choice(_LAST)}"


def _email(name: str, i: int) -> str:
    return f"{name.lower().replace(' ', '.')}{i}@example.test"


def _phone(r: random.Random) -> str:
    return f"+601{r.randrange(10)}-{r.randrange(1000000, 9999999)}"


# ------------------------------------------------------------------ 1 warehouse
def warehouse(seed: int = 4101) -> Company:
    r = random.Random(seed)
    c = Company("warehouse", "Northbay Fulfilment (3PL)")
    c.add(
        "clients",
        "client_id:int client_code:text client_name:text billing_currency:text",
        [
            (i, f"CL{i:03d}", f"Client {n}", r.choice(["MYR", "SGD"]))
            for i, n in enumerate("Amber Basalt Cedar Dune Ember Fjord Grove Harbor".split(), 1)
        ],
        "client_id",
    )
    c.add(
        "warehouses",
        "wh_code:text wh_name:text city:text sku_style:text",
        [("PTK", "Port Klang Hub", "Port Klang", "dash"), ("SNA", "Senai Hub", "Senai", "plain")],
        "wh_code",
    )
    items = []
    for i in range(1, 91):
        client = r.randint(1, 8)
        items.append(
            (i, client, f"NB-{i:04d}", f"Item {i}", r.choice(["EA", "EA", "KG"]), _m(r, 0.1, 20))
        )
    c.add(
        "items",
        "item_id:int client_id:int item_code:text description:text base_uom:text unit_weight_kg:dec",
        items,
        "item_id",
        "client_id>clients.client_id",
    )
    uoms, n = [], 1
    for i in range(1, 91):
        for uom, factor in (
            ("EA", 1),
            ("CTN", r.choice([6, 12, 24])),
            ("PLT", r.choice([240, 480])),
        ):
            uoms.append((n, i, uom, factor))
            n += 1
    c.add(
        "item_uoms",
        "uom_id:int item_id:int uom:text qty_in_base:int",
        uoms,
        "uom_id",
        "item_id>items.item_id",
    )
    # The two warehouses code the same item differently: the cross-reference is the bridge.
    xref = []
    for i in range(1, 91):
        xref.append(("PTK", f"NB-{i:04d}", i))
        xref.append(("SNA", f"NB{i:04d}S", i))
    c.add(
        "warehouse_skus",
        "wh_code:text wh_sku:text item_id:int",
        xref,
        "wh_code+wh_sku",
        "wh_code>warehouses.wh_code item_id>items.item_id",
    )
    bins = [
        (
            i,
            "PTK" if i <= 60 else "SNA",
            f"{'ABC'[i % 3]}-{i % 20 + 1:02d}-{i % 4 + 1}",
            r.choice(["pick", "bulk", "bulk", "quarantine"]),
        )
        for i in range(1, 101)
    ]
    c.add(
        "bins",
        "bin_id:int wh_code:text bin_code:text bin_type:text",
        bins,
        "bin_id",
        "wh_code>warehouses.wh_code",
    )
    lots = [
        (
            i,
            r.randint(1, 90),
            f"LOT{2500 + i}",
            _day(r, date(2024, 10, 1), 300),
            _day(r, date(2026, 1, 1), 600),
        )
        for i in range(1, 201)
    ]
    c.add(
        "lots",
        "lot_id:int item_id:int lot_no:text received_date:date expiry_date:date",
        lots,
        "lot_id",
        "item_id>items.item_id",
    )
    stock, seen = [], set()
    while len(stock) < 320:
        b, lot = r.randint(1, 100), r.randint(1, 200)
        if (b, lot) in seen:
            continue
        seen.add((b, lot))
        stock.append((b, lot, r.randint(0, 400)))
    c.add(
        "bin_stock",
        "bin_id:int lot_id:int qty_base:int",
        stock,
        "bin_id+lot_id",
        "bin_id>bins.bin_id lot_id>lots.lot_id",
    )
    serials = [
        (f"SN{100000 + i}", r.randint(1, 200), r.choice(["in_stock", "shipped", "IN STOCK"]))
        for i in range(150)
    ]
    c.add(
        "serials",
        "serial_no:text lot_id:int status:text",
        serials,
        "serial_no",
        "lot_id>lots.lot_id",
    )
    orders = [
        (
            i,
            r.randint(1, 8),
            r.choice(["PTK", "SNA"]),
            f"SO-{i:05d}",
            _day(r),
            r.choice(["shipped", "shipped", "open", "Cancelled"]),
        )
        for i in range(1, 301)
    ]
    c.add(
        "outbound_orders",
        "order_id:int client_id:int wh_code:text order_no:text order_date:date status:text",
        orders,
        "order_id",
        "client_id>clients.client_id wh_code>warehouses.wh_code",
    )
    lines, n = [], 1
    for o in orders:
        for _ in range(r.randint(1, 4)):
            lines.append(
                (n, o[0], r.randint(1, 90), r.choice(["EA", "CTN"]), r.randint(1, 30), _m(r, 1, 9))
            )
            n += 1
    c.add(
        "outbound_lines",
        "line_id:int order_id:int item_id:int uom:text qty:int handling_fee:dec",
        lines,
        "line_id",
        "order_id>outbound_orders.order_id item_id>items.item_id",
    )
    moves = [
        (i, r.randint(1, 200), r.randint(1, 100), r.randint(1, 100), r.randint(1, 80), _ts(r))
        for i in range(1, 241)
    ]
    c.add(
        "transfers",
        "transfer_id:int lot_id:int from_bin_id:int to_bin_id:int qty_base:int moved_at:ts",
        moves,
        "transfer_id",
        "lot_id>lots.lot_id from_bin_id>bins.bin_id to_bin_id>bins.bin_id",
    )
    counts = []
    for i in range(1, 221):
        b, lot, qty = stock[r.randrange(len(stock))]
        counts.append((i, b, lot, qty, max(0, qty + r.choice([0, 0, 0, -3, 2, -10])), _day(r)))
    c.add(
        "cycle_counts",
        "count_id:int bin_id:int lot_id:int system_qty:int counted_qty:int count_date:date",
        counts,
        "count_id",
        "bin_id>bins.bin_id lot_id>lots.lot_id",
    )
    c.business_keys = {
        "items": "item_code",
        "clients": "client_code",
        "outbound_orders": "order_no",
    }
    c.bridges = {"warehouse_skus", "bin_stock"}
    c.measures = [
        ("bin_stock", "qty_base", "base_uom"),
        ("outbound_lines", "qty", "uom"),
        ("outbound_lines", "handling_fee", "multi"),
        ("transfers", "qty_base", "base_uom"),
        ("cycle_counts", "counted_qty", "base_uom"),
        ("cycle_counts", "system_qty", "base_uom"),
    ]
    c.date_roles = [
        ("lots", "received_date"),
        ("lots", "expiry_date"),
        ("outbound_orders", "order_date"),
        ("transfers", "moved_at"),
        ("cycle_counts", "count_date"),
    ]
    c.spellings = [("serials", "status")]
    return c


# ----------------------------------------------------------------------- 2 saas
def saas(seed: int = 4202) -> Company:
    r = random.Random(seed)
    c = Company("saas", "Quillstack (B2B SaaS)")
    c.add(
        "plans",
        "plan_code:text plan_name:text seat_price:dec currency:text",
        [
            ("free", "Free", 0.0, "USD"),
            ("team", "Team", 12.0, "USD"),
            ("biz", "Business", 25.0, "USD"),
            ("ent", "Enterprise", 48.0, "USD"),
        ],
        "plan_code",
    )
    tenants = [
        (
            i,
            f"tn_{i:04d}",
            f"Org {i:03d}",
            r.choice(["MY", "SG", "ID", "VN"]),
            _day(r, date(2024, 1, 1), 600),
        )
        for i in range(1, 81)
    ]
    c.add(
        "tenants",
        "tenant_id:int tenant_key:text org_name:text country:text created_on:date",
        tenants,
        "tenant_id",
    )
    users, n = [], 1
    for t in tenants:
        for _ in range(r.randint(2, 7)):
            name = _person(r)
            users.append(
                (
                    n,
                    t[0],
                    _email(name, n),
                    name,
                    r.choice(["admin", "member", "member"]),
                    _day(r, date(2024, 1, 1), 700),
                )
            )
            n += 1
    c.add(
        "users",
        "user_id:int tenant_id:int email:text full_name:text role:text invited_on:date",
        users,
        "user_id",
        "tenant_id>tenants.tenant_id",
    )
    seats = [
        (i, u[1], u[0], u[5], None if r.random() < 0.8 else _day(r)) for i, u in enumerate(users, 1)
    ]
    c.add(
        "seat_assignments",
        "seat_id:int tenant_id:int user_id:int assigned_on:date released_on:date",
        seats,
        "seat_id",
        "tenant_id>tenants.tenant_id user_id>users.user_id",
    )
    changes, n = [], 1
    for t in tenants:
        start = t[4]
        for k in range(r.randint(1, 3)):
            changes.append(
                (
                    n,
                    t[0],
                    r.choice(["free", "team", "biz", "ent"]),
                    start + timedelta(days=k * 120),
                    r.randint(3, 40),
                )
            )
            n += 1
    c.add(
        "subscription_changes",
        "change_id:int tenant_id:int plan_code:text effective_from:date seats:int",
        changes,
        "change_id",
        "tenant_id>tenants.tenant_id plan_code>plans.plan_code",
    )
    events = []
    for i in range(1, 2501):
        u = users[r.randrange(len(users))]
        events.append(
            (i, u[0], r.choice(["login", "export", "api_call", "Login"]), r.randint(1, 20), _ts(r))
        )
    c.add(
        "usage_events",
        "event_id:int user_id:int event_name:text units:int occurred_at:ts",
        events,
        "event_id",
        "user_id>users.user_id",
    )
    invoices, lines, ln = [], [], 1
    for i in range(1, 401):
        t = tenants[r.randrange(80)]
        cur = {"MY": "MYR", "SG": "SGD"}.get(t[3], "USD")
        total = 0.0
        for _ in range(r.randint(1, 3)):
            seats_n, price = r.randint(1, 30), r.choice([12.0, 25.0, 48.0])
            amount = round(seats_n * price, 2)
            total += amount
            lines.append((ln, i, r.choice(["seats", "overage", "support"]), seats_n, amount))
            ln += 1
        issued = _day(r)
        invoices.append(
            (
                i,
                t[0],
                f"INV-{i:05d}",
                issued,
                issued + timedelta(days=30),
                None if r.random() < 0.2 else issued + timedelta(days=r.randint(1, 60)),
                cur,
                round(total, 2),
            )
        )
    c.add(
        "invoices",
        "invoice_id:int tenant_id:int invoice_no:text issued_date:date due_date:date paid_date:date currency:text total_amount:dec",
        invoices,
        "invoice_id",
        "tenant_id>tenants.tenant_id",
    )
    c.add(
        "invoice_lines",
        "line_id:int invoice_id:int line_type:text quantity:int amount:dec",
        lines,
        "line_id",
        "invoice_id>invoices.invoice_id",
    )
    c.add(
        "fx_rates",
        "month_start:date currency:text usd_rate:rate",
        [
            (date(2025 + m // 12, m % 12 + 1, 1), cur, round(base * r.uniform(0.97, 1.03), 6))
            for m in range(18)
            for cur, base in (("MYR", 0.22), ("SGD", 0.74), ("USD", 1.0))
        ],
        "month_start+currency",
    )
    c.business_keys = {"tenants": "tenant_key", "users": "email", "invoices": "invoice_no"}
    c.measures = [
        ("invoices", "total_amount", "multi"),
        ("invoice_lines", "amount", "multi"),
        ("invoice_lines", "quantity", "count"),
        ("usage_events", "units", "count"),
        ("subscription_changes", "seats", "count"),
        ("plans", "seat_price", "USD"),
    ]
    c.date_roles = [
        ("tenants", "created_on"),
        ("users", "invited_on"),
        ("seat_assignments", "assigned_on"),
        ("seat_assignments", "released_on"),
        ("subscription_changes", "effective_from"),
        ("usage_events", "occurred_at"),
        ("invoices", "issued_date"),
        ("invoices", "due_date"),
        ("invoices", "paid_date"),
        ("fx_rates", "month_start"),
    ]
    c.pii = [("users", "email"), ("users", "full_name")]
    c.spellings = [("usage_events", "event_name")]
    return c


# -------------------------------------------------------------------- 3 startup
def startup(seed: int = 4303) -> Company:
    r = random.Random(seed)
    c = Company("startup", "Pokok Labs (spreadsheets)")

    def txt(d: date) -> str:
        return r.choice([d.isoformat(), d.strftime("%d/%m/%Y"), d.strftime("%-d %b %Y")])

    custs = []
    for i in range(1, 61):
        name = _person(r)
        custs.append(
            (
                f"C{i:03d}",
                name,
                _email(name, i),
                _phone(r),
                r.choice(["KL", "Kuala Lumpur", "kl", "Penang", "PG"]),
            )
        )
    custs.append(("C999", "test user", "test@test.test", "000", "TEST"))
    c.add(
        "customerList",
        "custID:text custName:text Email:text phone_no:text City:text",
        custs,
        "custID",
    )
    prods = [(f"P-{i:02d}", f"Plan {i}", _m(r, 20, 900)) for i in range(1, 16)]
    c.add("product_sheet", "prod_code:text ProductName:text list_price_rm:dec", prods, "prod_code")
    staff = [(i, _person(r), r.choice(["sales", "Sales", "ops"])) for i in range(1, 9)]
    c.add("teamMembers", "memberId:int fullName:text Team:text", staff, "memberId")
    orders, items, n = [], [], 1
    for i in range(1, 241):
        d = _day(r)
        cust = custs[r.randrange(len(custs))][0]
        total = 0.0
        for _ in range(r.randint(1, 3)):
            p = prods[r.randrange(15)]
            qty = r.randint(1, 5)
            total += round(qty * p[2], 2)
            items.append((n, f"ORD{i:04d}", p[0], qty, p[2]))
            n += 1
        orders.append(
            (
                f"ORD{i:04d}",
                cust,
                r.randint(1, 8),
                txt(d),
                round(total, 2),
                r.choice(["paid", "PAID", "Paid ", "pending", "test"]),
            )
        )
    c.add(
        "Orders",
        "orderNo:text cust_id:text salesRepId:int OrderDate:text total_rm:dec Status:text",
        orders,
        "orderNo",
        "cust_id>customerList.custID salesRepId>teamMembers.memberId",
    )
    c.add(
        "orderItems",
        "row_id:int order_no:text ProductCode:text Qty:int unitPrice:dec",
        items,
        "row_id",
        "order_no>Orders.orderNo ProductCode>product_sheet.prod_code",
    )
    invoices = [
        (f"IV{i:04d}", orders[i - 1][0], txt(_day(r)), orders[i - 1][4]) for i in range(1, 181)
    ]
    c.add(
        "invoice_tracker",
        "InvoiceNo:text orderRef:text issued:text amount_rm:dec",
        invoices,
        "InvoiceNo",
        "orderRef>Orders.orderNo",
    )
    # ``ref`` means an order number or an invoice number depending on ``type``.
    pays = []
    for i in range(1, 221):
        if r.random() < 0.5:
            o = orders[r.randrange(240)]
            pays.append((i, "order", o[0], o[4], txt(_day(r))))
        else:
            v = invoices[r.randrange(180)]
            pays.append((i, "invoice", v[0], v[3], txt(_day(r))))
    c.add(
        "payments",
        "payment_row:int type:text ref:text paidAmount:dec paid_on:text",
        pays,
        "payment_row",
    )
    visits = [
        (i, custs[r.randrange(61)][0], r.randint(1, 8), txt(_day(r)), r.randint(10, 120))
        for i in range(1, 151)
    ]
    c.add(
        "SalesVisits",
        "visit_id:int customer_code:text member_id:int visitDate:text duration_min:int",
        visits,
        "visit_id",
        "customer_code>customerList.custID member_id>teamMembers.memberId",
    )
    c.business_keys = {"customerList": "custID"}
    c.measures = [
        ("Orders", "total_rm", "MYR"),
        ("orderItems", "Qty", "count"),
        ("orderItems", "unitPrice", "MYR"),
        ("invoice_tracker", "amount_rm", "MYR"),
        ("payments", "paidAmount", "MYR"),
        ("SalesVisits", "duration_min", "minutes"),
        ("product_sheet", "list_price_rm", "MYR"),
    ]
    c.date_roles = [
        ("Orders", "OrderDate"),
        ("invoice_tracker", "issued"),
        ("payments", "paid_on"),
        ("SalesVisits", "visitDate"),
    ]
    c.pii = [
        ("customerList", "custName"),
        ("customerList", "Email"),
        ("customerList", "phone_no"),
        ("teamMembers", "fullName"),
    ]
    c.spellings = [("Orders", "Status"), ("customerList", "City"), ("teamMembers", "Team")]
    return c


# ------------------------------------------------------------------------ 4 fnb
def fnb(seed: int = 4404) -> Company:
    r = random.Random(seed)
    c = Company("fnb", "Dapur Lima Rasa (F&B chain)")
    c.add(
        "outlets",
        "outlet_id:int outlet_name:text area:text opening_hour:int closing_hour:int",
        [
            (i, f"Outlet {n}", a, 11, 3)
            for i, (n, a) in enumerate(
                [
                    ("Utara", "PJ"),
                    ("Selatan", "Subang"),
                    ("Timur", "Cheras"),
                    ("Barat", "Klang"),
                    ("Pusat", "KL"),
                ],
                1,
            )
        ],
        "outlet_id",
    )
    names = [
        "Nasi Lemak Ayam",
        "Mee Goreng Mamak",
        "\u6d77\u5357\u9e21\u996d",
        "\u7092\u7cbf\u6761",
        "Roti Canai",
        "Teh Tarik",
        "Kopi O Ais",
        "\u8089\u9aa8\u8336",
        "Ayam Penyet",
        "Sirap Limau",
        "Char Siew \u53c9\u70e7",
        "Set Keluarga",
    ]
    menu = [
        (
            i,
            f"MN{i:02d}",
            n,
            r.choice(["food", "drink"]),
            _m(r, 3, 28),
            1 if n == "Set Keluarga" else 0,
        )
        for i, n in enumerate(names, 1)
    ]
    c.add(
        "menu_items",
        "item_id:int item_code:text item_name:text category:text list_price:dec is_combo:int",
        menu,
        "item_id",
    )
    c.add(
        "combo_components",
        "combo_item_id:int component_item_id:int qty:int",
        [(12, i, r.randint(1, 3)) for i in (1, 2, 6, 7)],
        "combo_item_id+component_item_id",
        "combo_item_id>menu_items.item_id component_item_id>menu_items.item_id",
    )
    ings = [
        (i, n, u, _m(r, 1, 30))
        for i, (n, u) in enumerate(
            [
                ("rice", "kg"),
                ("chicken", "kg"),
                ("coconut milk", "l"),
                ("noodles", "kg"),
                ("egg", "pc"),
                ("tea", "kg"),
                ("condensed milk", "l"),
                ("flour", "kg"),
                ("pork ribs", "kg"),
                ("sambal", "kg"),
            ],
            1,
        )
    ]
    c.add(
        "ingredients",
        "ingredient_id:int ingredient_name:text stock_uom:text cost_per_uom_myr:dec",
        ings,
        "ingredient_id",
    )
    recipes, seen = [], set()
    for m in menu[:11]:
        for ing in r.sample(range(1, 11), r.randint(2, 4)):
            recipes.append((m[0], ing, _m(r, 0.02, 0.4)))
            seen.add((m[0], ing))
    c.add(
        "recipes",
        "item_id:int ingredient_id:int qty_per_portion:dec",
        recipes,
        "item_id+ingredient_id",
        "item_id>menu_items.item_id ingredient_id>ingredients.ingredient_id",
    )
    receipts, lines, mods, ln, md = [], [], [], 1, 1
    for i in range(1, 901):
        outlet = r.randint(1, 5)
        day = _day(r, date(2026, 1, 1), 180)
        hour = r.choice([11, 12, 13, 18, 19, 20, 21, 22, 23, 0, 1, 2])
        sold = datetime(day.year, day.month, day.day, hour, r.randrange(60)) + timedelta(
            days=1 if hour < 4 else 0
        )
        channel = r.choice(["dine_in", "dine_in", "takeaway", "delivery", "Delivery"])
        total = 0.0
        for _ in range(r.randint(1, 4)):
            m = menu[r.randrange(12)]
            qty = r.randint(1, 3)
            amount = round(qty * m[4], 2)
            total += amount
            lines.append((ln, i, m[0], qty, amount))
            if r.random() < 0.15:
                mods.append(
                    (
                        md,
                        ln,
                        r.choice(["extra sambal", "less sugar", "\u52a0\u86cb"]),
                        r.choice([0.0, 1.0, 1.5]),
                    )
                )
                md += 1
            ln += 1
        receipts.append(
            (
                i,
                outlet,
                f"R{outlet}-{i:05d}",
                sold,
                day,
                channel,
                round(total, 2),
                r.choice(["paid", "paid", "paid", "void"]),
            )
        )
    c.add(
        "receipts",
        "receipt_id:int outlet_id:int receipt_no:text sold_at:ts business_date:date channel:text total_myr:dec status:text",
        receipts,
        "receipt_id",
        "outlet_id>outlets.outlet_id",
    )
    c.add(
        "receipt_lines",
        "line_id:int receipt_id:int item_id:int qty:int line_amount_myr:dec",
        lines,
        "line_id",
        "receipt_id>receipts.receipt_id item_id>menu_items.item_id",
    )
    c.add(
        "line_modifiers",
        "modifier_id:int line_id:int modifier_name:text surcharge_myr:dec",
        mods,
        "modifier_id",
        "line_id>receipt_lines.line_id",
    )
    waste = [
        (
            i,
            r.randint(1, 5),
            r.randint(1, 10),
            _day(r, date(2026, 1, 1), 180),
            _m(r, 0.1, 6),
            r.choice(["expired", "spoiled", "dropped"]),
        )
        for i in range(1, 181)
    ]
    c.add(
        "wastage",
        "wastage_id:int outlet_id:int ingredient_id:int wasted_on:date qty:dec reason:text",
        waste,
        "wastage_id",
        "outlet_id>outlets.outlet_id ingredient_id>ingredients.ingredient_id",
    )
    fees = []
    for i, rec in enumerate([x for x in receipts if x[5].lower() == "delivery"], 1):
        fees.append(
            (
                i,
                rec[0],
                r.choice(["GrabLah", "PandaGo"]),
                round(rec[6] * 0.3, 2),
                rec[4] + timedelta(days=7),
            )
        )
    c.add(
        "delivery_fees",
        "fee_id:int receipt_id:int platform:text commission_myr:dec settled_on:date",
        fees,
        "fee_id",
        "receipt_id>receipts.receipt_id",
    )
    c.business_keys = {"menu_items": "item_code", "receipts": "receipt_no"}
    c.bridges = {"combo_components", "recipes"}
    c.measures = [
        ("receipts", "total_myr", "MYR"),
        ("receipt_lines", "line_amount_myr", "MYR"),
        ("receipt_lines", "qty", "count"),
        ("line_modifiers", "surcharge_myr", "MYR"),
        ("wastage", "qty", "stock_uom"),
        ("delivery_fees", "commission_myr", "MYR"),
        ("recipes", "qty_per_portion", "stock_uom"),
    ]
    c.date_roles = [
        ("receipts", "sold_at"),
        ("receipts", "business_date"),
        ("wastage", "wasted_on"),
        ("delivery_fees", "settled_on"),
    ]
    c.spellings = [("receipts", "channel")]
    return c


# ------------------------------------------------------------------------ 5 lcc
_PORTS = [
    ("KUL", "Kuala Lumpur", "MYR", 8),
    ("SIN", "Singapore", "SGD", 8),
    ("BKK", "Bangkok", "THB", 7),
    ("CGK", "Jakarta", "IDR", 7),
    ("PEN", "Penang", "MYR", 8),
    ("BKI", "Kota Kinabalu", "MYR", 8),
    ("HKG", "Hong Kong", "HKD", 8),
    ("DMK", "Bangkok Don Mueang", "THB", 7),
]


def lcc(seed: int = 4505) -> Company:
    r = random.Random(seed)
    c = Company("lcc", "Zephyrjet (low cost airline)")
    c.add("airports", "iata:text city:text currency:text utc_offset:int", list(_PORTS), "iata")
    c.add(
        "aircraft",
        "tail_no:text model:text seats:int",
        [(f"9M-ZJ{i}", r.choice(["A320", "A321"]), r.choice([180, 236])) for i in range(1, 13)],
        "tail_no",
    )
    crew = [
        (i, f"CR{i:04d}", _person(r), r.choice(["captain", "FO", "cabin"])) for i in range(1, 61)
    ]
    c.add("crew", "crew_id:int staff_no:text crew_name:text rank:text", crew, "crew_id")
    c.add(
        "fare_classes",
        "fare_code:text fare_name:text refundable:int",
        [("LO", "Lite", 0), ("VA", "Value", 0), ("PR", "Premium Flex", 1)],
        "fare_code",
    )
    routes = [
        (i, a, b, r.randint(300, 2600))
        for i, (a, b) in enumerate(
            [(a[0], b[0]) for a in _PORTS[:4] for b in _PORTS if a[0] != b[0]][:20], 1
        )
    ]
    c.add(
        "routes",
        "route_id:int origin:text destination:text distance_km:int",
        routes,
        "route_id",
        "origin>airports.iata destination>airports.iata",
    )
    flights = []
    for i in range(1, 401):
        route = r.randint(1, 20)
        std = _ts(r, date(2026, 1, 1), 180)
        dep = std + timedelta(minutes=r.choice([0, 0, 5, 12, 45, 190]))
        flights.append(
            (
                i,
                f"ZJ{100 + route}",
                route,
                f"9M-ZJ{r.randint(1, 12)}",
                std,
                dep,
                r.choice(["arrived", "arrived", "arrived", "cancelled", "ARRIVED"]),
            )
        )
    c.add(
        "flights",
        "flight_id:int flight_no:text route_id:int tail_no:text scheduled_dep_utc:ts actual_dep_utc:ts status:text",
        flights,
        "flight_id",
        "route_id>routes.route_id tail_no>aircraft.tail_no",
    )
    roster = []
    for f in flights:
        for cid in r.sample(range(1, 61), 4):
            roster.append((f[0], cid, r.choice(["operating", "standby"])))
    c.add(
        "flight_crew",
        "flight_id:int crew_id:int duty:text",
        roster,
        "flight_id+crew_id",
        "flight_id>flights.flight_id crew_id>crew.crew_id",
    )
    paxs = []
    for i in range(1, 601):
        name = _person(r)
        paxs.append(
            (
                i,
                name,
                _day(r, date(1960, 1, 1), 16000),
                f"A{r.randrange(10**7, 10**8)}",
                _email(name, i),
            )
        )
    c.add(
        "passengers",
        "pax_id:int pax_name:text date_of_birth:date passport_no:text email:text",
        paxs,
        "pax_id",
    )
    bookings, segments, ancillaries, sg, an = [], [], [], 1, 1
    for i in range(1, 501):
        cur = r.choice(["MYR", "MYR", "SGD", "THB", "IDR"])
        mult = {"MYR": 1, "SGD": 0.3, "THB": 7.5, "IDR": 3500}[cur]
        booked = _ts(r, date(2025, 11, 1), 200)
        total = 0.0
        flyers = r.sample(range(1, 601), r.choice([1, 1, 1, 2, 3]))
        legs = r.sample(range(1, 401), r.choice([1, 1, 2]))
        for p in flyers:
            for f in legs:
                fare = round(r.uniform(60, 500) * mult, 2)
                total += fare
                segments.append(
                    (
                        sg,
                        i,
                        p,
                        f,
                        r.choice(["LO", "VA", "PR"]),
                        fare,
                        r.choice(["flown", "flown", "no_show", "cancelled"]),
                    )
                )
                if r.random() < 0.4:
                    amt = round(r.uniform(10, 90) * mult, 2)
                    ancillaries.append((an, sg, r.choice(["baggage", "meal", "seat"]), amt))
                    total += amt
                    an += 1
                sg += 1
        bookings.append(
            (
                i,
                f"Z{r.randrange(16**5):05X}{i:03d}",
                booked,
                r.choice(["web", "app", "agent"]),
                cur,
                round(total, 2),
            )
        )
    c.add(
        "bookings",
        "booking_id:int pnr:text booked_at_utc:ts channel:text currency:text total_amount:dec",
        bookings,
        "booking_id",
    )
    c.add(
        "segments",
        "segment_id:int booking_id:int pax_id:int flight_id:int fare_code:text fare_amount:dec segment_status:text",
        segments,
        "segment_id",
        "booking_id>bookings.booking_id pax_id>passengers.pax_id flight_id>flights.flight_id fare_code>fare_classes.fare_code",
    )
    c.add(
        "ancillaries",
        "ancillary_id:int segment_id:int ancillary_type:text amount:dec",
        ancillaries,
        "ancillary_id",
        "segment_id>segments.segment_id",
    )
    delays = [
        (i, f[0], r.choice(["WX", "TECH", "ATC", "CREW"]), int((f[5] - f[4]).total_seconds() // 60))
        for i, f in enumerate([f for f in flights if (f[5] - f[4]).total_seconds() >= 900], 1)
    ]
    c.add(
        "delays",
        "delay_id:int flight_id:int delay_code:text delay_minutes:int",
        delays,
        "delay_id",
        "flight_id>flights.flight_id",
    )
    c.add(
        "fx_to_myr",
        "rate_date:date currency:text myr_rate:rate",
        [
            (date(2025, 11, 1) + timedelta(days=30 * m), cur, round(v * r.uniform(0.97, 1.03), 6))
            for m in range(9)
            for cur, v in (("MYR", 1.0), ("SGD", 3.3), ("THB", 0.13), ("IDR", 0.00029))
        ],
        "rate_date+currency",
    )
    c.business_keys = {"bookings": "pnr", "crew": "staff_no"}
    c.bridges = {"flight_crew"}
    c.measures = [
        ("bookings", "total_amount", "multi"),
        ("segments", "fare_amount", "multi"),
        ("ancillaries", "amount", "multi"),
        ("delays", "delay_minutes", "minutes"),
        ("aircraft", "seats", "count"),
        ("routes", "distance_km", "km"),
    ]
    c.date_roles = [
        ("flights", "scheduled_dep_utc"),
        ("flights", "actual_dep_utc"),
        ("bookings", "booked_at_utc"),
        ("passengers", "date_of_birth"),
        ("fx_to_myr", "rate_date"),
    ]
    c.pii = [
        ("passengers", "pax_name"),
        ("passengers", "date_of_birth"),
        ("passengers", "passport_no"),
        ("passengers", "email"),
        ("crew", "crew_name"),
    ]
    c.spellings = [("flights", "status")]
    return c


# ------------------------------------------------------------------------ 6 fsc
def fsc(seed: int = 4606) -> Company:
    r = random.Random(seed)
    c = Company("fsc", "Meridian Straits Airways (full service)")
    carriers = [
        ("MQ", "Meridian Straits", 1),
        ("QX", "Quokka Pacific", 0),
        ("LV", "Lotus Valley Air", 0),
        ("HN", "Harbour North", 0),
    ]
    c.add("carriers", "carrier_code:text carrier_name:text is_own:int", carriers, "carrier_code")
    c.add(
        "airports",
        "iata:text city:text currency:text",
        [(p[0], p[1], p[2]) for p in _PORTS],
        "iata",
    )
    c.add(
        "cabins",
        "cabin_code:text cabin_name:text",
        [("F", "First"), ("J", "Business"), ("Y", "Economy")],
        "cabin_code",
    )
    c.add(
        "ff_tiers",
        "tier_code:text tier_name:text min_miles:int",
        [
            ("BLU", "Blue", 0),
            ("SIL", "Silver", 25000),
            ("GLD", "Gold", 50000),
            ("PLT", "Platinum", 100000),
        ],
        "tier_code",
    )
    members = []
    for i in range(1, 301):
        name = _person(r)
        members.append(
            (
                i,
                f"FF{i:07d}",
                name,
                _email(name, i),
                r.choice(["BLU", "BLU", "SIL", "GLD", "PLT"]),
                _day(r, date(2018, 1, 1), 2000),
            )
        )
    c.add(
        "ff_members",
        "member_id:int member_no:text member_name:text email:text tier_code:text joined_on:date",
        members,
        "member_id",
        "tier_code>ff_tiers.tier_code",
    )
    flights = []
    for i in range(1, 351):
        a, b = r.sample([p[0] for p in _PORTS], 2)
        dep = _ts(r, date(2026, 1, 1), 180)
        flights.append(
            (
                i,
                r.choices(["MQ", "QX", "LV", "HN"], [7, 1, 1, 1])[0],
                f"{r.randint(1, 900)}",
                a,
                b,
                dep,
                dep + timedelta(minutes=r.randint(50, 400)),
            )
        )
    c.add(
        "operating_flights",
        "op_flight_id:int operating_carrier:text flight_number:text origin:text destination:text dep_utc:ts arr_utc:ts",
        flights,
        "op_flight_id",
        "operating_carrier>carriers.carrier_code origin>airports.iata destination>airports.iata",
    )
    mkt, n = [], 1
    for f in flights:
        mkt.append((n, f[0], f[1], f"{f[1]}{f[2]}"))
        n += 1
        if r.random() < 0.3:
            other = r.choice([x[0] for x in carriers if x[0] != f[1]])
            mkt.append((n, f[0], other, f"{other}{r.randint(3000, 8999)}"))
            n += 1
    c.add(
        "marketing_flights",
        "mkt_flight_id:int op_flight_id:int marketing_carrier:text mkt_flight_no:text",
        mkt,
        "mkt_flight_id",
        "op_flight_id>operating_flights.op_flight_id marketing_carrier>carriers.carrier_code",
    )
    tickets, coupons, n = [], [], 1
    for i in range(1, 601):
        cur = r.choice(["MYR", "SGD", "HKD"])
        member = r.randint(1, 300) if r.random() < 0.6 else None
        k = r.choice([1, 2, 2, 3])
        total = 0.0
        for seq in range(1, k + 1):
            m = mkt[r.randrange(len(mkt))]
            fare = round(r.uniform(150, 2500), 2)
            total += fare
            coupons.append(
                (
                    n,
                    i,
                    seq,
                    m[0],
                    r.choice(["F", "J", "Y", "Y", "Y"]),
                    fare,
                    r.choice(["flown", "flown", "open", "refunded"]),
                )
            )
            n += 1
        tickets.append(
            (
                i,
                f"232{i:010d}",
                member,
                _person(r),
                _day(r, date(2025, 10, 1), 250),
                cur,
                round(total, 2),
            )
        )
    c.add(
        "tickets",
        "ticket_id:int ticket_number:text member_id:int passenger_name:text issue_date:date currency:text ticket_total:dec",
        tickets,
        "ticket_id",
        "member_id>ff_members.member_id",
    )
    c.add(
        "coupons",
        "coupon_id:int ticket_id:int coupon_seq:int mkt_flight_id:int cabin_code:text coupon_fare:dec coupon_status:text",
        coupons,
        "coupon_id",
        "ticket_id>tickets.ticket_id mkt_flight_id>marketing_flights.mkt_flight_id cabin_code>cabins.cabin_code",
    )
    shares = [
        (i, a, b, round(r.uniform(0.05, 0.35), 6), date(2025, 1, 1))
        for i, (a, b) in enumerate(
            [(a[0], b[0]) for a in carriers for b in carriers if a[0] != b[0]], 1
        )
    ]
    c.add(
        "prorate_agreements",
        "agreement_id:int marketing_carrier:text operating_carrier:text commission_rate:rate valid_from:date",
        shares,
        "agreement_id",
        "marketing_carrier>carriers.carrier_code operating_carrier>carriers.carrier_code",
    )
    awbs = [
        (
            i,
            f"232-{r.randrange(10**7, 10**8)}",
            flights[r.randrange(350)][0],
            r.randint(20, 4000),
            r.choice(["MYR", "USD"]),
            _m(r, 200, 20000),
            _day(r, date(2026, 1, 1), 180),
        )
        for i in range(1, 221)
    ]
    c.add(
        "air_waybills",
        "awb_id:int awb_number:text op_flight_id:int weight_kg:int currency:text freight_charge:dec accepted_on:date",
        awbs,
        "awb_id",
        "op_flight_id>operating_flights.op_flight_id",
    )
    miles = [
        (
            i,
            r.randint(1, 300),
            r.randrange(1, len(coupons)),
            r.randint(100, 6000),
            _day(r, date(2026, 1, 1), 200),
        )
        for i in range(1, 401)
    ]
    c.add(
        "miles_ledger",
        "entry_id:int member_id:int coupon_id:int miles:int posted_on:date",
        miles,
        "entry_id",
        "member_id>ff_members.member_id coupon_id>coupons.coupon_id",
    )
    c.business_keys = {
        "ff_members": "member_no",
        "tickets": "ticket_number",
        "air_waybills": "awb_number",
    }
    c.bridges = {"marketing_flights", "prorate_agreements"}
    c.measures = [
        ("tickets", "ticket_total", "multi"),
        ("coupons", "coupon_fare", "multi"),
        ("air_waybills", "freight_charge", "multi"),
        ("air_waybills", "weight_kg", "kg"),
        ("miles_ledger", "miles", "miles"),
    ]
    c.date_roles = [
        ("ff_members", "joined_on"),
        ("operating_flights", "dep_utc"),
        ("operating_flights", "arr_utc"),
        ("tickets", "issue_date"),
        ("prorate_agreements", "valid_from"),
        ("air_waybills", "accepted_on"),
        ("miles_ledger", "posted_on"),
    ]
    c.pii = [("ff_members", "member_name"), ("ff_members", "email"), ("tickets", "passenger_name")]
    return c


BUILDERS: dict[str, Callable[[], Company]] = {
    "warehouse": warehouse,
    "saas": saas,
    "startup": startup,
    "fnb": fnb,
    "lcc": lcc,
    "fsc": fsc,
}

# ------------------------------------------------------------------- variants
#: lies, per company: wrong FKs to declare instead of / beside the true ones, a
#: business key to duplicate, a column to orphan, and a bridge read as a direct link.
_LIES: dict[str, dict[str, Any]] = {
    "warehouse": {
        "wrong": [
            ("outbound_lines", "line_id", "outbound_orders", "order_id"),
            ("lots", "item_id", "clients", "client_id"),
            ("cycle_counts", "lot_id", "outbound_orders", "order_id"),
        ],
        "dup": ("items", "item_code"),
        "orphan": ("outbound_lines", "item_id"),
        "bridge": ("items", "item_id", "warehouse_skus", "item_id"),
    },
    "saas": {
        "wrong": [
            ("usage_events", "user_id", "tenants", "tenant_id"),
            ("invoice_lines", "line_id", "invoices", "invoice_id"),
            ("seat_assignments", "seat_id", "users", "user_id"),
        ],
        "dup": ("tenants", "tenant_key"),
        "orphan": ("invoices", "tenant_id"),
        "bridge": ("users", "user_id", "seat_assignments", "user_id"),
    },
    "startup": {
        "wrong": [
            ("SalesVisits", "member_id", "payments", "payment_row"),
            ("orderItems", "row_id", "invoice_tracker", "InvoiceNo"),
            ("payments", "ref", "Orders", "orderNo"),
        ],
        "dup": ("customerList", "custID"),
        "orphan": ("Orders", "cust_id"),
        "bridge": ("product_sheet", "prod_code", "orderItems", "ProductCode"),
    },
    "fnb": {
        "wrong": [
            ("receipt_lines", "item_id", "ingredients", "ingredient_id"),
            ("line_modifiers", "modifier_id", "receipt_lines", "line_id"),
            ("wastage", "ingredient_id", "menu_items", "item_id"),
        ],
        "dup": ("menu_items", "item_code"),
        "orphan": ("receipt_lines", "receipt_id"),
        "bridge": ("menu_items", "item_id", "recipes", "item_id"),
    },
    "lcc": {
        "wrong": [
            ("segments", "segment_id", "bookings", "booking_id"),
            ("delays", "flight_id", "bookings", "booking_id"),
            ("segments", "pax_id", "crew", "crew_id"),
        ],
        "dup": ("bookings", "pnr"),
        "orphan": ("segments", "flight_id"),
        "bridge": ("flights", "flight_id", "flight_crew", "flight_id"),
    },
    "fsc": {
        "wrong": [
            ("coupons", "coupon_id", "tickets", "ticket_id"),
            ("miles_ledger", "member_id", "tickets", "ticket_id"),
            ("coupons", "mkt_flight_id", "operating_flights", "op_flight_id"),
        ],
        "dup": ("ff_members", "member_no"),
        "orphan": ("coupons", "ticket_id"),
        "bridge": ("operating_flights", "op_flight_id", "marketing_flights", "op_flight_id"),
    },
}


def _set_fk(table: Table, col: str, parent: str, pcol: str) -> None:
    table.fks = [f for f in table.fks if f[0] != col] + [(col, parent, pcol)]


def build(company: str, variant: str = "declared") -> Company:
    if variant not in VARIANTS:
        raise ValueError(variant)
    c = copy.deepcopy(BUILDERS[company]())
    if variant == "nokeys":
        for t in c.tables:
            t.pk, t.fks = [], []
    if variant == "lies":
        spec = _LIES[company]
        for child, col, parent, pcol in spec["wrong"]:
            _set_fk(c.table(child), col, parent, pcol)
            c.lies.append(f"wrong FK {child}.{col} -> {parent}.{pcol}")
        name, bk = spec["dup"]
        t = c.table(name)
        idx = [n for n, _ in t.columns].index(bk)
        kidx = [n for n, _ in t.columns].index(t.pk[0])
        first = t.rows[0]
        fresh = list(t.rows[1])
        if idx != kidx:
            fresh[idx] = first[idx]
            t.rows[1] = tuple(fresh)
        else:  # the business key is the key itself: add a second row carrying it
            t.rows.append(tuple(first))
        c.lies.append(f"duplicate business key {name}.{bk}")
        name, col = spec["orphan"]
        t = c.table(name)
        idx = [n for n, _ in t.columns].index(col)
        missing = 10**6 if t.columns[idx][1] == "int" else "ZZ-MISSING"
        for k in range(0, min(len(t.rows), 60), 20):
            row = list(t.rows[k])
            row[idx] = missing
            t.rows[k] = tuple(row)
        c.lies.append(f"orphans on {name}.{col}")
        child, col, parent, pcol = spec["bridge"]
        _set_fk(c.table(child), col, parent, pcol)
        c.lies.append(f"bridge read as direct link {child}.{col} -> {parent}.{pcol}")
    return c


_DDL = {
    "int": "BIGINT",
    "text": "VARCHAR",
    "date": "DATE",
    "ts": "TIMESTAMP",
    "dec": "DECIMAL(12,2)",
    "rate": "DECIMAL(12,6)",
}


def load_duckdb(con: Any, company: Company, schema: str = "bronze") -> None:
    """Land every table as ``bronze.<name>``, the shape a connector leaves behind."""
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    for t in company.tables:
        cols = ", ".join(f'"{n}" {_DDL[k]}' for n, k in t.columns)
        con.execute(f'CREATE OR REPLACE TABLE {schema}."{t.name}" ({cols})')
        if t.rows:
            _insert(con, f'{schema}."{t.name}"', t)


def _insert(con: Any, relation: str, t: Table) -> None:
    """Bulk insert through Arrow; row by row when a column mixes types.

    One insert per row takes minutes on a small shared host.
    """
    try:
        import pyarrow as pa

        cols = {n: pa.array([row[i] for row in t.rows]) for i, (n, _k) in enumerate(t.columns)}
        con.register("_lab_rows", pa.table(cols))
        try:
            con.execute(f"INSERT INTO {relation} SELECT * FROM _lab_rows")
        finally:
            con.unregister("_lab_rows")
    except Exception:  # noqa: BLE001 - the slow path lands the same rows
        marks = ", ".join("?" for _ in t.columns)
        con.executemany(f"INSERT INTO {relation} VALUES ({marks})", t.rows)


def catalog(company: Company, schema: str = "bronze") -> dict[str, Any]:
    """The manifest entry a SQL connector would hand the derive step."""
    return {
        "source": f"onto-lab://{company.company}",
        "tables": [
            {
                "schema": schema,
                "table": t.name,
                "path": f"{schema}.{t.name}",
                "source_table": f"public.{t.name}",
                "truncated": False,
            }
            for t in company.tables
        ],
        "primary_keys": {f"{schema}.{t.name}": list(t.pk) for t in company.tables if t.pk},
        "foreign_keys": [
            {
                "name": f"{t.name}_{col}_to_{parent}",
                "from_table": f"{schema}.{t.name}",
                "from_column": col,
                "to_table": f"{schema}.{parent}",
                "to_column": pcol,
            }
            for t in company.tables
            for col, parent, pcol in t.fks
        ],
        "unlanded_links": [],
    }
