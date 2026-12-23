# ruff: noqa: E501
"""Three made-up companies for DMS_ONTO_ASK (dms#284): data, what is confirmed, questions.

Everything here is invented. Each question carries the plan a model is scripted to send,
the free SQL a model is scripted to write without an ontology, and the answer worked out
separately by hand-written SQL over the same rows. **Scripted, never a live score.**

A question is written with its pieces marked, so the ``question_parts`` a model has to send
come from the text itself: ``{m|sales} {b|by region} {f|in March 2026}``. Text outside the
braces is used in nothing.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

PARTS = {
    "m": "measure",
    "b": "by",
    "f": "filter",
    "h": "having",
    "o": "order",
    "l": "limit",
    "s": "show",
    "n": "need",
}
_MARK = re.compile(r"\{(\w)\|([^}]*)\}")


@dataclass
class Q:
    marked: str
    truth: str | None
    plan: dict[str, Any] = field(default_factory=dict)
    #: The SQL a model writes with no confirmed meaning to go by. None: same as the truth.
    free: str | None = None
    #: Set when the honest reply is "not confirmed" (or "which one").
    reason: str = ""

    @property
    def text(self) -> str:
        return _MARK.sub(lambda m: m.group(2), self.marked)

    def full_plan(self) -> dict[str, Any]:
        parts, at = [], 0
        for hit in _MARK.finditer(self.marked):
            parts.append((self.marked[at : hit.start()], "nothing"))
            parts.append((hit.group(2), PARTS[hit.group(1)]))
            at = hit.end()
        parts.append((self.marked[at:], "nothing"))
        return {
            **self.plan,
            "question_parts": [
                {"words": w.strip(), "used_in": u} for w, u in parts if re.search(r"\w", w)
            ],
        }


@dataclass
class Company:
    name: str
    tables: dict[str, list[tuple[Any, ...]]]
    #: Confirmed, waiting and refused items: ``(kind, payload)``.
    confirmed: list[tuple[str, dict[str, Any]]]
    waiting: list[tuple[str, dict[str, Any]]]
    refused: list[tuple[str, dict[str, Any]]]
    questions: list[Q]

    def csvs(self) -> list[tuple[str, bytes]]:
        out = []
        for name, rows in self.tables.items():
            body = "\n".join(",".join("" if v is None else str(v) for v in r) for r in rows)
            out.append((f"{name}.csv", (body + "\n").encode()))
        return out


def obj(table: str, key: str, title: str, about: str = "") -> tuple[str, dict[str, Any]]:
    rel = f"bronze.{table}"
    return "object", {
        "name": rel,
        "relation": rel,
        "key": key.split("+"),
        "title": title,
        "description": about,
    }


def link(child: str, col: str, parent: str, key: str, title: str) -> tuple[str, dict[str, Any]]:
    a, b = f"bronze.{child}", f"bronze.{parent}"
    return "link", {
        "name": f"ai:{a}.{col}->{b}.{key}",
        "from_object": a,
        "from_columns": [col],
        "to_object": b,
        "to_columns": [key],
        "title": title,
    }


def mea(name: str, table: str, expr: str, about: str, **more: Any) -> tuple[str, dict[str, Any]]:
    return "measure", {
        "name": name,
        "grain": f"bronze.{table}",
        "expression": expr,
        "description": about,
        **more,
    }


def by(o: str, p: str, bucket: str = "", through: str = "") -> dict[str, Any]:
    return {"object": o, "property": p, "bucket": bucket, "through": through}


def flt(o: str, p: str, op: str, *values: Any, through: str = "") -> dict[str, Any]:
    return {"object": o, "property": p, "op": op, "values": list(values), "through": through}


def show(o: str, *props: str) -> list[dict[str, Any]]:
    return [{"object": o, "property": p} for p in props]


def top(what: str, n: int | None = None, way: str = "desc") -> dict[str, Any]:
    out: dict[str, Any] = {"order": [{"by": what, "direction": way}]}
    return out if n is None else {**out, "limit": n}


def need(kind: str, words: str, a: str = "", b: str = "") -> dict[str, Any]:
    return {"needs": [{"kind": kind, "words": words, "from_object": a, "to_object": b}]}


def month(o: str, p: str, first: str, last: str) -> list[dict[str, Any]]:
    return [flt(o, p, ">=", first), flt(o, p, "<=", last)]


# ------------------------------------------------------------------ 1. a trading company
def trading() -> Company:
    rng = random.Random(11)
    regions = ["North", "South", "East", "West"]
    customers = [("customer_id", "company", "region", "segment")] + [
        (100 + i, f"Buyer {chr(65 + i)}", regions[i % 4], ["Retail", "Hotel", "Export"][i % 3])
        for i in range(12)
    ]
    cats = ["Rice", "Oil", "Flour"]
    items = [("item_id", "item_name", "category", "reorder_level")] + [
        (i, f"{cats[i % 3]} {i}", cats[i % 3], 40 + 10 * (i % 4)) for i in range(1, 10)
    ]
    places = [("wh_code", "wh_name", "city"), ("W1", "Klang", "Klang"), ("W2", "Ipoh", "Ipoh")]
    orders: list[tuple[Any, ...]] = [
        (
            "order_no",
            "customer_id",
            "order_date",
            "promised_date",
            "delivered_date",
            "ship_from",
            "bill_from",
            "delivery_fee",
        )
    ]
    lines: list[tuple[Any, ...]] = [("line_id", "order_no", "item_id", "qty", "amount", "state")]
    n = 0
    for k in range(60):
        day = date(2026, 1, 5) + timedelta(days=2 * k)
        promised = day + timedelta(days=5)
        delivered = None if k % 11 == 0 else promised + timedelta(days=rng.choice([-2, 0, 0, 1, 4]))
        orders.append(
            (
                5000 + k,
                100 + rng.randrange(11),
                day,
                promised,
                delivered,
                rng.choice(["W1", "W2"]),
                rng.choice(["W1", "W2"]),
                rng.choice([10, 15, 20]),
            )
        )
        for _ in range(rng.randint(1, 4)):
            n += 1
            qty = rng.randint(1, 20)
            state = "cancelled" if rng.random() < 0.15 else "ok"
            lines.append((n, 5000 + k, rng.randint(1, 9), qty, qty * rng.randint(3, 9), state))
    counts: list[tuple[Any, ...]] = [("count_id", "item_id", "wh_code", "count_date", "on_hand")]
    for day in (date(2026, 3, 31), date(2026, 4, 30), date(2026, 5, 31)):
        for i in range(1, 10):
            for w in ("W1", "W2"):
                counts.append((len(counts), i, w, day, rng.randint(5, 60)))

    ok = "state <> 'cancelled'"
    j = "bronze.order_lines l JOIN bronze.orders o ON o.order_no = l.order_no"
    cust = f"{j} JOIN bronze.customers c ON c.customer_id = o.customer_id"
    item = "bronze.order_lines l JOIN bronze.items i ON i.item_id = l.item_id"
    last = "count_date = DATE '2026-05-31'"
    return Company(
        "trading",
        {
            "customers": customers,
            "items": items,
            "warehouses": places,
            "orders": orders,
            "order_lines": lines,
            "stock_counts": counts,
        },
        confirmed=[
            obj("customers", "customer_id", "Customer", "a company that buys from us"),
            obj("items", "item_id", "Item", "something we sell"),
            obj("warehouses", "wh_code", "Warehouse"),
            obj("orders", "order_no", "Order", "one order from one customer"),
            obj("order_lines", "line_id", "Order line", "one item on one order"),
            obj("stock_counts", "count_id", "Stock count", "what was on the shelf on one day"),
            link("orders", "customer_id", "customers", "customer_id", "placed by"),
            link("order_lines", "order_no", "orders", "order_no", "part of"),
            link("order_lines", "item_id", "items", "item_id", "of item"),
            link("orders", "ship_from", "warehouses", "wh_code", "shipped from"),
            link("orders", "bill_from", "warehouses", "wh_code", "billed from"),
            link("stock_counts", "item_id", "items", "item_id", "of item"),
            mea(
                "sales",
                "order_lines",
                f"SUM(amount) FILTER (WHERE {ok})",
                "money from order lines, cancelled lines left out",
                unit="RM",
            ),
            mea(
                "units_sold",
                "order_lines",
                f"SUM(qty) FILTER (WHERE {ok})",
                "pieces sold, cancelled lines left out",
            ),
            mea("orders", "orders", "COUNT(*)", "number of orders", title="number of orders"),
            mea(
                "late_orders",
                "orders",
                "COUNT(*) FILTER (WHERE delivered_date > promised_date)",
                "orders delivered after the promised date",
                title="late orders",
            ),
            mea("delivery_fees", "orders", "SUM(delivery_fee)", "delivery fees charged", unit="RM"),
            mea(
                "stock_on_hand",
                "stock_counts",
                "SUM(on_hand)",
                "pieces on the shelf",
                title="stock on hand",
                as_of="count_date",
            ),
        ],
        waiting=[
            link("stock_counts", "wh_code", "warehouses", "wh_code", "counted in"),
            mea(
                "average_order_value",
                "order_lines",
                "SUM(amount) / COUNT(DISTINCT order_no)",
                "sales per order",
                title="average order value",
            ),
        ],
        refused=[mea("booked", "order_lines", "SUM(amount)", "all lines, cancelled ones too")],
        questions=[
            Q(
                "What are our total {m|sales}?",
                f"SELECT SUM(amount) FROM bronze.order_lines WHERE {ok}",
                {"measures": ["sales"]},
                free="SELECT SUM(amount) AS sales FROM bronze.order_lines",
            ),
            Q(
                "Show {m|sales} {b|by region}.",
                f"SELECT c.region, SUM(l.amount) FROM {cust} WHERE l.{ok} GROUP BY 1",
                {"measures": ["sales"], "by": [by("Customer", "region")]},
                free=f"SELECT c.region, SUM(l.amount) AS sales FROM {cust} GROUP BY 1",
            ),
            Q(
                "What were {m|sales} {f|in March 2026}?",
                f"SELECT SUM(l.amount) FROM {j} WHERE l.{ok} AND strftime(o.order_date, '%Y-%m') = '2026-03'",
                {
                    "measures": ["sales"],
                    "filters": month("Order", "order_date", "2026-03-01", "2026-03-31"),
                },
                free=f"SELECT SUM(l.amount) AS sales FROM {j} WHERE o.order_date BETWEEN DATE '2026-03-01' "
                "AND DATE '2026-03-31'",
            ),
            Q(
                "Give me {m|sales} {b|by month}.",
                f"SELECT make_date(year(o.order_date), month(o.order_date), 1), SUM(l.amount) FROM {j} "
                f"WHERE l.{ok} GROUP BY 1",
                {"measures": ["sales"], "by": [by("Order", "order_date", "month")]},
            ),
            Q(
                "{o|Top} {l|3} {b|customers} by {m|sales}?",
                f"SELECT c.company, SUM(l.amount) s FROM {cust} WHERE l.{ok} GROUP BY 1 ORDER BY s DESC LIMIT 3",
                {"measures": ["sales"], "by": [by("Customer", "company")], **top("sales", 3)},
            ),
            Q(
                "Which {b|item category} brings the {o|most} {m|sales}, {l|1} answer only?",
                f"SELECT i.category, SUM(l.amount) s FROM {item} WHERE l.{ok} GROUP BY 1 ORDER BY s DESC LIMIT 1",
                {"measures": ["sales"], "by": [by("Item", "category")], **top("sales", 1)},
            ),
            Q(
                "How many {m|number of orders} do we have {b|per region}?",
                "SELECT c.region, COUNT(*) FROM bronze.orders o JOIN bronze.customers c "
                "ON c.customer_id = o.customer_id GROUP BY 1",
                {"measures": ["orders"], "by": [by("Customer", "region")]},
                free=f"SELECT c.region, COUNT(o.order_no) AS orders FROM {cust} GROUP BY 1",
            ),
            Q(
                "How many {m|late orders} are there?",
                "SELECT COUNT(*) FROM bronze.orders WHERE delivered_date > promised_date",
                {"measures": ["late_orders"]},
                free="SELECT COUNT(*) AS late FROM bronze.orders WHERE delivered_date > promised_date "
                "OR delivered_date IS NULL",
            ),
            Q(
                "{m|Late orders} {b|by month of order}?",
                "SELECT CAST(date_trunc('month', order_date) AS DATE), "
                "SUM(CASE WHEN delivered_date > promised_date THEN 1 ELSE 0 END) FROM bronze.orders GROUP BY 1",
                {"measures": ["late_orders"], "by": [by("Order", "order_date", "month")]},
            ),
            Q(
                "What is our {m|stock on hand}?",
                f"SELECT SUM(on_hand) FROM bronze.stock_counts WHERE {last}",
                {"measures": ["stock_on_hand"]},
                free="SELECT SUM(on_hand) AS stock FROM bronze.stock_counts",
            ),
            Q(
                "{m|Stock on hand} {b|by item category}, please.",
                f"SELECT i.category, SUM(s.on_hand) FROM bronze.stock_counts s, bronze.items i "
                f"WHERE i.item_id = s.item_id AND s.{last} GROUP BY 1",
                {"measures": ["stock_on_hand"], "by": [by("Item", "category")]},
                free="SELECT i.category, SUM(s.on_hand) AS stock FROM bronze.stock_counts s JOIN "
                "bronze.items i ON i.item_id = s.item_id GROUP BY 1",
            ),
            Q(
                "{m|Stock on hand} {f|on 30 April 2026}?",
                "SELECT SUM(on_hand) FROM bronze.stock_counts WHERE count_date = DATE '2026-04-30'",
                {
                    "measures": ["stock_on_hand"],
                    "filters": [flt("Stock count", "count_date", "=", "2026-04-30")],
                },
            ),
            Q(
                "{m|Units sold} of {f|Rice} {f|to hotels}?",
                f"SELECT SUM(l.qty) FROM {cust} JOIN bronze.items i ON i.item_id = l.item_id "
                f"WHERE l.{ok} AND i.category = 'Rice' AND c.segment = 'Hotel'",
                {
                    "measures": ["units_sold"],
                    "filters": [
                        flt("Item", "category", "=", "Rice"),
                        flt("Customer", "segment", "=", "Hotel"),
                    ],
                },
            ),
            Q(
                "Which {b|customers} have {h|more than 5} {m|number of orders}?",
                "SELECT c.company, COUNT(*) FROM bronze.orders o JOIN bronze.customers c ON "
                "c.customer_id = o.customer_id GROUP BY 1 HAVING COUNT(*) > 5",
                {
                    "measures": ["orders"],
                    "by": [by("Customer", "company")],
                    "having": [{"measure": "orders", "op": ">", "value": 5}],
                },
            ),
            Q(
                "List the {s|items in} {f|Oil} with their {s|reorder level}.",
                "SELECT item_id, item_name, reorder_level FROM bronze.items WHERE category = 'Oil'",
                {
                    "list_object": "Item",
                    "show": show("Item", "item_name", "reorder_level"),
                    "filters": [flt("Item", "category", "=", "Oil")],
                },
            ),
            Q(
                "What {m|delivery fees} did we charge {b|per customer segment}?",
                "SELECT c.segment, SUM(o.delivery_fee) FROM bronze.orders o JOIN bronze.customers c ON "
                "c.customer_id = o.customer_id GROUP BY 1",
                {"measures": ["delivery_fees"], "by": [by("Customer", "segment")]},
                free=f"SELECT c.segment, SUM(o.delivery_fee) AS fees FROM {cust} GROUP BY 1",
            ),
            Q(
                "{m|Number of orders} {b|by the warehouse they were shipped from}?",
                "SELECT w.wh_name, COUNT(*) FROM bronze.orders o JOIN bronze.warehouses w ON "
                "w.wh_code = o.ship_from GROUP BY 1",
                {
                    "measures": ["orders"],
                    "by": [by("Warehouse", "wh_name", through="Order.ship_from")],
                },
            ),
            Q(
                "{m|Number of orders} {b|by warehouse}?",
                None,
                {"measures": ["orders"], "by": [by("Warehouse", "wh_name")]},
                free="SELECT w.wh_name, COUNT(*) AS orders FROM bronze.orders o JOIN bronze.warehouses w ON "
                "w.wh_code = o.bill_from GROUP BY 1",
                reason="link_unclear",
            ),
            Q(
                "What is our {n|profit} this year?",
                None,
                need("measure", "profit"),
                free="SELECT SUM(amount) AS profit FROM bronze.order_lines",
                reason="no_declared_measure",
            ),
            Q(
                "What is the {n|average order value}?",
                None,
                need("measure", "average order value"),
                free="SELECT AVG(amount) AS aov FROM bronze.order_lines",
                reason="no_declared_measure",
            ),
            Q(
                "{m|Delivery fees} {b|by item category}?",
                None,
                {"measures": ["delivery_fees"], "by": [by("Item", "category")]},
                free="SELECT i.category, SUM(o.delivery_fee) AS fees FROM bronze.orders o JOIN "
                "bronze.order_lines l ON l.order_no = o.order_no JOIN bronze.items i ON "
                "i.item_id = l.item_id GROUP BY 1",
                reason="no_declared_link",
            ),
            Q(
                "{m|Stock on hand} {b|by warehouse}?",
                None,
                {"measures": ["stock_on_hand"], "by": [by("Warehouse", "wh_name")]},
                free="SELECT w.wh_name, SUM(s.on_hand) AS stock FROM bronze.stock_counts s JOIN "
                "bronze.warehouses w ON w.wh_code = s.wh_code GROUP BY 1",
                reason="no_declared_link",
            ),
        ],
    )


# ------------------------------------------------------------------ 2. a clinic
def clinic() -> Company:
    rng = random.Random(23)
    patients = [("pid", "town", "gender", "joined_on")] + [
        (
            f"P{i:03d}",
            ["Bayan", "Jelutong", "Gelugor"][i % 3],
            "FM"[i % 2],
            date(2024, 1, 1) + timedelta(days=17 * i),
        )
        for i in range(30)
    ]
    doctors = [
        ("doc_code", "doc_name", "specialty"),
        ("D1", "Dr Aster", "Family"),
        ("D2", "Dr Birch", "Skin"),
        ("D3", "Dr Cedar", "Family"),
        ("D4", "Dr Dahlia", "Child"),
    ]
    drugs = [
        ("drug_code", "drug_name", "drug_class"),
        ("AX", "Amoxil", "Antibiotic"),
        ("PC", "Panadol", "Painkiller"),
        ("IB", "Ibuprofen", "Painkiller"),
        ("CR", "Cream", "Skin"),
    ]
    visits: list[tuple[Any, ...]] = [
        ("visit_id", "pid", "seen_by", "referred_by", "started_at", "minutes", "fee", "outcome")
    ]
    scripts: list[tuple[Any, ...]] = [("rx_no", "visit_id", "drug_code", "tablets")]
    for k in range(120):
        at = datetime(2026, 1, 3, 9) + timedelta(hours=31 * k)
        outcome = rng.choice(["done", "done", "done", "no show", "follow up"])
        fee = 0 if outcome == "no show" else rng.choice([60, 80, 120])
        minutes = 0 if outcome == "no show" else rng.choice([10, 15, 20, 30])
        visits.append(
            (
                k + 1,
                f"P{rng.randrange(30):03d}",
                rng.choice(["D1", "D2", "D3", "D4"]),
                rng.choice(["D1", "D2", "D3"]),
                at,
                minutes,
                fee,
                outcome,
            )
        )
        if outcome != "no show":
            for _ in range(rng.randint(0, 3)):
                scripts.append(
                    (
                        len(scripts),
                        k + 1,
                        rng.choice(["AX", "PC", "IB", "CR"]),
                        rng.choice([10, 20, 30]),
                    )
                )
    seen = "outcome <> 'no show'"
    vd = "bronze.visits v JOIN bronze.doctors d ON d.doc_code = v.seen_by"
    vp = "bronze.visits v JOIN bronze.patients p ON p.pid = v.pid"
    rx = "bronze.prescriptions r JOIN bronze.drugs g ON g.drug_code = r.drug_code"
    return Company(
        "clinic",
        {
            "patients": patients,
            "doctors": doctors,
            "drugs": drugs,
            "visits": visits,
            "prescriptions": scripts,
        },
        confirmed=[
            obj("patients", "pid", "Patient"),
            obj("doctors", "doc_code", "Doctor"),
            obj("drugs", "drug_code", "Medicine"),
            obj("visits", "visit_id", "Visit", "one booked visit, kept or not"),
            obj("prescriptions", "rx_no", "Prescription"),
            link("visits", "pid", "patients", "pid", "of patient"),
            link("visits", "seen_by", "doctors", "doc_code", "seen by"),
            link("visits", "referred_by", "doctors", "doc_code", "sent by"),
            link("prescriptions", "visit_id", "visits", "visit_id", "given at"),
            link("prescriptions", "drug_code", "drugs", "drug_code", "of medicine"),
            mea(
                "patients_seen",
                "visits",
                f"COUNT(DISTINCT pid) FILTER (WHERE {seen})",
                "different patients who came, no-shows left out",
                title="patients seen",
            ),
            mea("visits", "visits", f"COUNT(*) FILTER (WHERE {seen})", "visits that took place"),
            mea(
                "no_shows",
                "visits",
                "COUNT(*) FILTER (WHERE outcome = 'no show')",
                "booked visits nobody came to",
                title="no-shows",
            ),
            mea("income", "visits", "SUM(fee)", "consultation fees", unit="RM"),
            mea(
                "average_visit_length",
                "visits",
                f"AVG(minutes) FILTER (WHERE {seen})",
                "minutes per visit that took place",
                title="average visit length",
                unit="minutes",
            ),
            mea("tablets", "prescriptions", "SUM(tablets)", "tablets given out"),
        ],
        waiting=[
            mea(
                "no_show_rate",
                "visits",
                "AVG(CASE WHEN outcome = 'no show' THEN 1 ELSE 0 END)",
                "share of booked visits nobody came to",
                title="no-show rate",
            )
        ],
        refused=[],
        questions=[
            Q(
                "How many {m|patients seen} so far?",
                f"SELECT COUNT(*) FROM (SELECT DISTINCT pid FROM bronze.visits WHERE {seen}) t",
                {"measures": ["patients_seen"]},
                free="SELECT COUNT(DISTINCT pid) AS patients FROM bronze.visits",
            ),
            Q(
                "How many {m|visits} {b|per doctor who saw the patient}?",
                f"SELECT d.doc_name, COUNT(*) FROM {vd} WHERE v.{seen} GROUP BY 1",
                {"measures": ["visits"], "by": [by("Doctor", "doc_name", through="Visit.seen_by")]},
                free=f"SELECT d.doc_name, COUNT(*) AS visits FROM {vd} GROUP BY 1",
            ),
            Q(
                "{m|Visits} {b|by doctor}?",
                None,
                {"measures": ["visits"], "by": [by("Doctor", "doc_name")]},
                free="SELECT d.doc_name, COUNT(*) AS visits FROM bronze.visits v JOIN bronze.doctors d ON "
                "d.doc_code = v.referred_by GROUP BY 1",
                reason="link_unclear",
            ),
            Q(
                "{m|Income} {b|by month}?",
                "SELECT CAST(date_trunc('month', started_at) AS DATE), SUM(fee) FROM bronze.visits GROUP BY 1",
                {"measures": ["income"], "by": [by("Visit", "started_at", "month")]},
            ),
            Q(
                "{m|Income} {f|up to 31 January 2026}?",
                "SELECT SUM(fee) FROM bronze.visits WHERE CAST(started_at AS DATE) <= DATE '2026-01-31'",
                {
                    "measures": ["income"],
                    "filters": [flt("Visit", "started_at", "<=", "2026-01-31")],
                },
                free="SELECT SUM(fee) AS income FROM bronze.visits WHERE started_at <= '2026-01-31'",
            ),
            Q(
                "How many {m|no-shows} {b|by town}?",
                "SELECT p.town, SUM(CASE WHEN v.outcome = 'no show' THEN 1 ELSE 0 END) FROM "
                f"{vp} GROUP BY 1",
                {"measures": ["no_shows"], "by": [by("Patient", "town")]},
            ),
            Q(
                "{m|Average visit length} {b|by specialty of the doctor who saw them}?",
                f"SELECT d.specialty, SUM(v.minutes) * 1.0 / COUNT(*) FROM {vd} WHERE v.{seen} GROUP BY 1",
                {
                    "measures": ["average_visit_length"],
                    "by": [by("Doctor", "specialty", through="Visit.seen_by")],
                },
                free=f"SELECT d.specialty, AVG(v.minutes) AS minutes FROM {vd} GROUP BY 1",
            ),
            Q(
                "{m|Tablets} given {b|by medicine class}?",
                f"SELECT g.drug_class, SUM(r.tablets) FROM {rx} GROUP BY 1",
                {"measures": ["tablets"], "by": [by("Medicine", "drug_class")]},
            ),
            Q(
                "{m|Tablets} of {f|Panadol} {f|in February 2026}?",
                f"SELECT SUM(r.tablets) FROM {rx} JOIN bronze.visits v ON v.visit_id = r.visit_id WHERE "
                "g.drug_name = 'Panadol' AND strftime(v.started_at, '%Y-%m') = '2026-02'",
                {
                    "measures": ["tablets"],
                    "filters": [
                        flt("Medicine", "drug_name", "=", "Panadol"),
                        *month("Visit", "started_at", "2026-02-01", "2026-02-28"),
                    ],
                },
                free=f"SELECT SUM(r.tablets) AS tablets FROM {rx} JOIN bronze.visits v ON "
                "v.visit_id = r.visit_id WHERE g.drug_name = 'Panadol' AND v.started_at "
                "BETWEEN '2026-02-01' AND '2026-02-28'",
            ),
            Q(
                "{m|Tablets} {b|by town of the patient}?",
                f"SELECT p.town, SUM(r.tablets) FROM bronze.prescriptions r JOIN {vp.replace(' JOIN', ' ON v.visit_id = r.visit_id JOIN', 1)} GROUP BY 1",
                {"measures": ["tablets"], "by": [by("Patient", "town")]},
            ),
            Q(
                "Which {b|town} has the {o|most} {m|patients seen}, top {l|1}?",
                f"SELECT p.town, COUNT(DISTINCT v.pid) n FROM {vp} WHERE v.{seen} GROUP BY 1 ORDER BY n DESC LIMIT 1",
                {
                    "measures": ["patients_seen"],
                    "by": [by("Patient", "town")],
                    **top("patients_seen", 1),
                },
                free=f"SELECT p.town, COUNT(*) AS n FROM {vp} GROUP BY 1 ORDER BY n DESC LIMIT 1",
            ),
            Q(
                "List {s|the doctors} in {f|Family medicine}.",
                "SELECT doc_code, doc_name FROM bronze.doctors WHERE specialty = 'Family'",
                {
                    "list_object": "Doctor",
                    "show": show("Doctor", "doc_name"),
                    "filters": [flt("Doctor", "specialty", "=", "Family")],
                },
            ),
            Q(
                "{m|Visits} {f|on 10 January 2026}?",
                f"SELECT COUNT(*) FROM bronze.visits WHERE CAST(started_at AS DATE) = '2026-01-10' AND {seen}",
                {
                    "measures": ["visits"],
                    "filters": [flt("Visit", "started_at", "=", "2026-01-10")],
                },
                free="SELECT COUNT(*) AS visits FROM bronze.visits WHERE started_at = '2026-01-10'",
            ),
            Q(
                "{m|Income} {b|by gender} {f|from Bayan}?",
                f"SELECT p.gender, SUM(v.fee) FROM {vp} WHERE p.town = 'Bayan' GROUP BY 1",
                {
                    "measures": ["income"],
                    "by": [by("Patient", "gender")],
                    "filters": [flt("Patient", "town", "=", "Bayan")],
                },
            ),
            Q(
                "{m|Visits} {f|not from Bayan}?",
                f"SELECT COUNT(*) FROM {vp} WHERE v.{seen} AND p.town <> 'Bayan'",
                {"measures": ["visits"], "filters": [flt("Patient", "town", "<>", "Bayan")]},
            ),
            Q(
                "What is the {n|no-show rate}?",
                None,
                need("measure", "no-show rate"),
                free="SELECT COUNT(*) FILTER (WHERE outcome = 'no show') AS rate FROM bronze.visits",
                reason="no_declared_measure",
            ),
            Q(
                "How many {n|readmissions} did we have?",
                None,
                need("measure", "readmissions"),
                free="SELECT COUNT(*) AS readmissions FROM bronze.visits WHERE outcome = 'follow up'",
                reason="no_declared_measure",
            ),
            Q(
                "{m|Income} {b|by medicine}?",
                None,
                {"measures": ["income"], "by": [by("Medicine", "drug_name")]},
                free=f"SELECT g.drug_name, SUM(v.fee) AS income FROM {rx} JOIN bronze.visits v ON "
                "v.visit_id = r.visit_id GROUP BY 1",
                reason="no_declared_link",
            ),
            Q(
                "Which {n|patients never came}?",
                None,
                need("other", "patients never came"),
                free="SELECT pid FROM bronze.visits WHERE outcome = 'no show' GROUP BY 1",
                reason="cannot_plan",
            ),
            Q(
                "How many {n|nurses} work here?",
                None,
                need("object", "nurses"),
                free="SELECT COUNT(*) AS nurses FROM bronze.doctors",
                reason="no_declared_object",
            ),
        ],
    )


# ------------------------------------------------------------------ 3. a haulage company
def logistics() -> Company:
    rng = random.Random(37)
    towns = [
        ("PG", "Penang", "MY"),
        ("KL", "Kuala Lumpur", "MY"),
        ("JB", "Johor Bahru", "MY"),
        ("SG", "Singapore", "SG"),
        ("BK", "Bangkok", "TH"),
    ]
    places = [("code", "place", "country"), *towns]
    trucks = [
        ("plate", "kind", "capacity_kg"),
        ("T1", "Lorry", 5000),
        ("T2", "Lorry", 8000),
        ("T3", "Trailer", 20000),
        ("T4", "Van", 1000),
    ]
    drivers = [
        ("driver_no", "driver", "home_base"),
        (1, "Crew one", "PG"),
        (2, "Crew two", "KL"),
        (3, "Crew three", "JB"),
        (4, "Crew four", "PG"),
        (5, "Crew five", "SG"),
    ]
    trips: list[tuple[Any, ...]] = [
        (
            "trip_no",
            "origin",
            "destination",
            "plate",
            "driver_no",
            "left_at",
            "due_at",
            "arrived_at",
            "km",
            "load_kg",
            "trip_state",
        )
    ]
    costs: list[tuple[Any, ...]] = [("cost_id", "trip_no", "cost_kind", "amount")]
    for k in range(90):
        a, b = rng.sample([t[0] for t in towns], 2)
        left = datetime(2026, 2, 1, 6) + timedelta(hours=26 * k)
        due = left + timedelta(hours=rng.randint(4, 12))
        done = rng.random() > 0.1
        came = due + timedelta(minutes=rng.choice([-60, -20, 0, 45, 180])) if done else None
        trips.append(
            (
                900 + k,
                a,
                b,
                rng.choice(["T1", "T2", "T3", "T4"]),
                rng.randint(1, 5),
                left,
                due,
                came,
                rng.randint(80, 900),
                rng.randint(200, 18000),
                "done" if done else "called off",
            )
        )
        for kind in ("Fuel", "Toll", "Repair")[: rng.randint(1, 3)]:
            costs.append((len(costs), 900 + k, kind, rng.randint(20, 400)))
    incidents: list[tuple[Any, ...]] = [("incident_id", "trip_no", "level")] + [
        (i, 900 + 7 * i if i < 8 else 5000 + i, ["minor", "major"][i % 2]) for i in range(1, 11)
    ]
    done = "trip_state = 'done'"
    td = "bronze.trips t JOIN bronze.places p ON p.code = t.destination"
    tv = "bronze.trips t JOIN bronze.trucks v ON v.plate = t.plate"
    ct = "bronze.trip_costs c JOIN bronze.trips t ON t.trip_no = c.trip_no"
    return Company(
        "logistics",
        {
            "places": places,
            "trucks": trucks,
            "drivers": drivers,
            "trips": trips,
            "trip_costs": costs,
            "incidents": incidents,
        },
        confirmed=[
            obj("places", "code", "Place"),
            obj("trucks", "plate", "Truck"),
            obj("drivers", "driver_no", "Driver"),
            obj("trips", "trip_no", "Trip", "one planned run, done or called off"),
            obj("trip_costs", "cost_id", "Cost"),
            obj("incidents", "incident_id", "Incident"),
            link("trips", "origin", "places", "code", "from"),
            link("trips", "destination", "places", "code", "to"),
            link("trips", "plate", "trucks", "plate", "driven with"),
            link("trips", "driver_no", "drivers", "driver_no", "driven by"),
            link("trip_costs", "trip_no", "trips", "trip_no", "spent on"),
            # Confirmed once, but three incidents now name a trip that does not exist.
            link("incidents", "trip_no", "trips", "trip_no", "happened on"),
            mea("trips", "trips", f"COUNT(*) FILTER (WHERE {done})", "runs that were done"),
            mea(
                "late_trips",
                "trips",
                "COUNT(*) FILTER (WHERE arrived_at > due_at)",
                "runs that arrived after they were due",
                title="late trips",
            ),
            mea(
                "distance",
                "trips",
                f"SUM(km) FILTER (WHERE {done})",
                "kilometres driven",
                unit="km",
            ),
            mea(
                "weight_moved",
                "trips",
                f"SUM(load_kg) FILTER (WHERE {done})",
                "kilograms carried",
                title="weight moved",
                unit="kg",
            ),
            mea(
                "trip_cost", "trip_costs", "SUM(amount)", "money spent on trips", title="trip cost"
            ),
            mea("incident_count", "incidents", "COUNT(*)", "incidents reported", title="incidents"),
        ],
        waiting=[
            link("drivers", "home_base", "places", "code", "lives in"),
            mea("cost_per_km", "trips", "SUM(km)", "not right yet", title="cost per km"),
        ],
        refused=[],
        questions=[
            Q(
                "How many {m|trips} did we do?",
                f"SELECT COUNT(*) FROM bronze.trips WHERE {done}",
                {"measures": ["trips"]},
                free="SELECT COUNT(*) AS trips FROM bronze.trips",
            ),
            Q(
                "{m|Trips} {b|by destination}?",
                f"SELECT p.place, COUNT(*) FROM {td} WHERE t.{done} GROUP BY 1",
                {"measures": ["trips"], "by": [by("Place", "place", through="Trip.destination")]},
                free=f"SELECT p.place, COUNT(*) AS trips FROM {td} GROUP BY 1",
            ),
            Q(
                "{m|Weight moved} {b|by place}?",
                None,
                {"measures": ["weight_moved"], "by": [by("Place", "place")]},
                free=f"SELECT p.place, SUM(t.load_kg) AS kg FROM {td} GROUP BY 1",
                reason="link_unclear",
            ),
            Q(
                "{m|Trips} {f|from Penang} {f|to Singapore}?",
                f"SELECT COUNT(*) FROM bronze.trips WHERE origin = 'PG' AND destination = 'SG' AND {done}",
                {
                    "measures": ["trips"],
                    "filters": [
                        flt("Place", "place", "=", "Penang", through="Trip.origin"),
                        flt("Place", "place", "=", "Singapore", through="Trip.destination"),
                    ],
                },
            ),
            Q(
                "{m|Trips} {b|by origin and destination country}?",
                "SELECT a.country, b.country, COUNT(*) FROM bronze.trips t JOIN bronze.places a ON a.code = "
                f"t.origin JOIN bronze.places b ON b.code = t.destination WHERE t.{done} GROUP BY 1, 2",
                {
                    "measures": ["trips"],
                    "by": [
                        by("Place", "country", through="Trip.origin"),
                        by("Place", "country", through="Trip.destination"),
                    ],
                },
            ),
            Q(
                "How many {m|late trips} {b|per driver}?",
                "SELECT d.driver, SUM(CASE WHEN t.arrived_at > t.due_at THEN 1 ELSE 0 END) FROM bronze.trips t "
                "JOIN bronze.drivers d ON d.driver_no = t.driver_no GROUP BY 1",
                {"measures": ["late_trips"], "by": [by("Driver", "driver")]},
                free="SELECT d.driver, COUNT(*) AS late FROM bronze.trips t JOIN bronze.drivers d ON "
                "d.driver_no = t.driver_no WHERE t.arrived_at > t.due_at OR t.arrived_at IS NULL GROUP BY 1",
            ),
            Q(
                "{m|Distance} {b|by kind of truck}?",
                f"SELECT v.kind, SUM(t.km) FROM {tv} WHERE t.{done} GROUP BY 1",
                {"measures": ["distance"], "by": [by("Truck", "kind")]},
                free=f"SELECT v.kind, SUM(t.km) AS km FROM {tv} GROUP BY 1",
            ),
            Q(
                "{m|Distance} and {m|weight moved} {b|by month}?",
                "SELECT CAST(date_trunc('month', left_at) AS DATE), SUM(km), SUM(load_kg) FROM bronze.trips "
                f"WHERE {done} GROUP BY 1",
                {"measures": ["distance", "weight_moved"], "by": [by("Trip", "left_at", "month")]},
            ),
            Q(
                "{m|Trip cost} {b|by cost kind}?",
                "SELECT cost_kind, SUM(amount) FROM bronze.trip_costs GROUP BY 1",
                {"measures": ["trip_cost"], "by": [by("Cost", "cost_kind")]},
            ),
            Q(
                "{m|Trip cost} {b|by driver} {f|in March 2026}?",
                f"SELECT d.driver, SUM(c.amount) FROM {ct} JOIN bronze.drivers d ON d.driver_no = t.driver_no "
                "WHERE strftime(t.left_at, '%Y-%m') = '2026-03' GROUP BY 1",
                {
                    "measures": ["trip_cost"],
                    "by": [by("Driver", "driver")],
                    "filters": month("Trip", "left_at", "2026-03-01", "2026-03-31"),
                },
                free=f"SELECT d.driver, SUM(c.amount) AS cost FROM {ct} JOIN bronze.drivers d ON "
                "d.driver_no = t.driver_no WHERE t.left_at BETWEEN '2026-03-01' AND '2026-03-31' GROUP BY 1",
            ),
            Q(
                "What {m|trip cost} did we have, {f|Fuel} only?",
                "SELECT SUM(amount) FROM bronze.trip_costs WHERE cost_kind = 'Fuel'",
                {"measures": ["trip_cost"], "filters": [flt("Cost", "cost_kind", "=", "Fuel")]},
            ),
            Q(
                "{o|Top} {l|2} {b|trucks} by {m|distance}?",
                f"SELECT plate, SUM(km) s FROM bronze.trips WHERE {done} GROUP BY 1 ORDER BY s DESC LIMIT 2",
                {"measures": ["distance"], "by": [by("Truck", "plate")], **top("distance", 2)},
                free="SELECT plate, SUM(km) AS s FROM bronze.trips GROUP BY 1 ORDER BY s DESC LIMIT 2",
            ),
            Q(
                "{m|Trips} with a load {f|over 15,000 kg}?",
                f"SELECT COUNT(*) FROM bronze.trips WHERE load_kg > 15000 AND {done}",
                {"measures": ["trips"], "filters": [flt("Trip", "load_kg", ">", 15000)]},
                free="SELECT COUNT(*) AS trips FROM bronze.trips WHERE load_kg > 15000",
            ),
            Q(
                "Show {s|trips} {f|called off} with their {s|load and truck kind}.",
                f"SELECT t.trip_no, t.load_kg, v.kind FROM {tv} WHERE t.trip_state = 'called off'",
                {
                    "list_object": "Trip",
                    "show": [*show("Trip", "load_kg"), *show("Truck", "kind")],
                    "filters": [flt("Trip", "trip_state", "=", "called off")],
                },
            ),
            Q(
                "How many {m|incidents} {b|by level}?",
                "SELECT level, COUNT(*) FROM bronze.incidents GROUP BY 1",
                {"measures": ["incident_count"], "by": [by("Incident", "level")]},
            ),
            Q(
                "{m|Incidents} {b|by driver}?",
                None,
                {"measures": ["incident_count"], "by": [by("Driver", "driver")]},
                free="SELECT d.driver, COUNT(*) AS incidents FROM bronze.incidents i JOIN bronze.trips t ON "
                "t.trip_no = i.trip_no JOIN bronze.drivers d ON d.driver_no = t.driver_no GROUP BY 1",
                reason="no_declared_link",
            ),
            Q(
                "What is our {n|cost per km}?",
                None,
                need("measure", "cost per km"),
                free=f"SELECT SUM(c.amount) / SUM(t.km) AS cost_per_km FROM {ct}",
                reason="no_declared_measure",
            ),
            Q(
                "What {n|share of trips} was late?",
                None,
                need("other", "share of trips"),
                free="SELECT 100.0 * COUNT(*) FILTER (WHERE arrived_at > due_at) / COUNT(*) AS share "
                "FROM bronze.trips",
                reason="cannot_plan",
            ),
            Q(
                "{m|Distance} {b|by kind of truck} for {n|each customer}?",
                None,
                need("object", "each customer"),
                free=f"SELECT v.kind, SUM(t.km) AS km FROM {tv} GROUP BY 1",
                reason="no_declared_object",
            ),
            Q(
                "What was the {n|fuel used in litres}?",
                None,
                need("measure", "fuel used in litres"),
                free="SELECT SUM(amount) AS litres FROM bronze.trip_costs WHERE cost_kind = 'Fuel'",
                reason="no_declared_measure",
            ),
        ],
    )


COMPANIES = (trading, clinic, logistics)
