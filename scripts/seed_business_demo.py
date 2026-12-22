"""Write a made-up trading company as CSV files for a demo Space (BUSINESS-VIEW-01).

Usage: python scripts/seed_business_demo.py OUT_DIR

ERP side: customers, products, suppliers, invoices, invoice lines, payments, stock,
purchase orders. CRM side: deals. One definitions table says what "sales" and "owed" mean.
Every name and figure is invented. The seed is fixed, so two runs write the same files.
"""

from __future__ import annotations

import csv
import datetime as dt
import random
import sys
from pathlib import Path

START, TODAY = dt.date(2025, 1, 1), dt.date(2026, 12, 20)
#: Monthly demand, so the charts have a shape: a dip in February, a strong year end.
SEASON = {1: 0.9, 2: 0.7, 3: 1.0, 4: 0.85, 5: 1.0, 6: 0.95, 7: 1.05, 8: 1.0}
SEASON |= {9: 1.1, 10: 1.15, 11: 1.3, 12: 1.2}
STATES = ["Selangor", "Sel.", "Penang", "Pulau Pinang", "P. Pinang", "Johor", "JOHOR"]
STATES += ["Kuala Lumpur", "KL", "Perak", "Sabah"]
PRODUCTS = [
    ("Nitrile gloves, box 100", "Safety", 11.5, 19.9),
    ("Safety helmet", "Safety", 18.0, 34.0),
    ("Ear plugs, box 200", "Safety", 22.0, 41.0),
    ("Degreaser 5 L", "Chemicals", 24.0, 42.0),
    ("Contact cleaner 400 ml", "Chemicals", 9.5, 18.5),
    ("Epoxy adhesive 1 kg", "Chemicals", 31.0, 55.0),
    ("Hex bolt M10, 100 pcs", "Fasteners", 14.0, 26.0),
    ("Cable tie 200 mm, 100 pcs", "Fasteners", 3.2, 7.5),
    ("Anchor bolt M12, 50 pcs", "Fasteners", 27.0, 46.0),
    ("Bearing 6204", "Machine parts", 8.8, 17.0),
    ("V-belt A42", "Machine parts", 12.0, 23.0),
    ("Hydraulic hose 1/2 in, 5 m", "Machine parts", 58.0, 98.0),
    ("LED high bay 150 W", "Electrical", 96.0, 159.0),
    ("Contactor 25 A", "Electrical", 44.0, 78.0),
    ("Stretch film, roll", "Packaging", 9.0, 16.5),
    ("Carton 400 mm, 25 pcs", "Packaging", 21.0, 36.0),
]
FIRST = ["Delima", "Seraya", "Tembusu", "Cengal", "Meranti", "Angsana", "Kasturi", "Pelangi"]
SECOND = ["Precision", "Foods", "Plastics", "Marine", "Packaging", "Engineering", "Rubber"]
OWNERS = ["Aina", "Wei Jie", "Kavitha", "Farid"]
STAGES = [("Enquiry", 0.1), ("Quoted", 0.35), ("Negotiating", 0.65), ("Verbal yes", 0.85)]
NEEDS = ["Annual supply contract", "New line fit-out", "Safety gear refresh", "Shutdown spares"]
NEEDS += ["Warehouse lighting", "Packaging switch", "Second plant", "Price review"]
NOTES = [
    ("sales", "Sales is the sum of line_amount_rm on ISSUED invoices, by issued_on."),
    ("gross profit", "Gross profit is line_amount_rm minus qty times unit_cost_rm, ISSUED only."),
    ("owed", "Owed is the invoice total minus its payments, for ISSUED invoices only."),
    (
        "state",
        "state was typed by hand. Sel. is Selangor. KL is Kuala Lumpur. P. Pinang and "
        "Pulau Pinang are Penang.",
    ),
    ("open deal", "A deal is open while its stage is not Won and not Lost."),
]


def build() -> dict[str, tuple[list[str], list[tuple[object, ...]]]]:
    r = random.Random(260812)
    names = [f"{a} {b} Sdn Bhd" for a in FIRST for b in SECOND]
    r.shuffle(names)
    customers = [
        (i, name, r.choice(STATES), r.choice([14, 30, 30, 45, 60]), r.choice(OWNERS))
        for i, name in enumerate(names[:42], 1)
    ]
    size = {c[0]: r.lognormvariate(0, 0.75) for c in customers}
    #: Five customers stop buying; the page should notice.
    stopped = {c: TODAY - dt.timedelta(days=r.randint(110, 230)) for c in r.sample(range(1, 43), 5)}
    products = [(i, *p, r.randint(1, 5)) for i, p in enumerate(PRODUCTS, 1)]
    invoices, lines, payments = [], [], []
    day, number, line_id, pay_id = START, 0, 0, 0
    while day <= TODAY:
        growth = 1 + 0.35 * (day - START).days / 730
        demand = 2.1 * SEASON[day.month] * growth if day.weekday() < 5 else 0
        for _ in range(int(r.random() + demand) if demand else 0):
            alive = [c for c in customers if day <= stopped.get(c[0], TODAY)]
            who = r.choices(alive, [size[c[0]] for c in alive])[0]
            number += 1
            status = "VOID" if r.random() < 0.04 else "ISSUED"
            due = day + dt.timedelta(days=int(who[3]))
            invoices.append((number, f"KS-{number:05d}", day, due, who[0], status))
            total = 0.0
            for p in r.sample(products, r.randint(1, 5)):
                line_id += 1
                qty = r.choice([5, 10, 10, 20, 25, 40, 60])
                amount = round(qty * p[4] * r.uniform(0.9, 1.02), 2)
                total += amount
                lines.append((line_id, number, p[0], qty, amount))
            paid = day + dt.timedelta(days=int(who[3]) + int(r.gauss(9, 16)))
            slow = who[0] % 11 == 0 and (TODAY - day).days < 260
            if status == "ISSUED" and paid <= TODAY and not slow and r.random() < 0.97:
                pay_id += 1
                payments.append((pay_id, number, max(paid, day), round(total, 2)))
        day += dt.timedelta(days=1)
    stock = [
        (p[0], place, max(0, int(r.gauss(150, 85))), 80)
        for p in products
        for place in ("Klang", "Perai")
    ]
    makers = ["Hanwei Industrial", "Siam Fasten", "Nusantara Chem", "Kyokuto Parts", "Setia Pack"]
    suppliers = [(i, n) for i, n in enumerate(makers, 1)]
    lag = {1: 6, 2: 1, 3: 9, 4: 0, 5: 2}
    orders = []
    for i in range(1, 181):
        ordered = START + dt.timedelta(days=r.randrange(700))
        promised = ordered + dt.timedelta(days=r.choice([14, 21, 30]))
        got = promised + dt.timedelta(days=int(r.gauss(lag[1 + i % 5] - 2, 5)))
        amount = round(r.uniform(2500, 26000), 2)
        orders.append((i, 1 + i % 5, ordered, promised, got if got <= TODAY else None, amount))
    deals = []
    for i in range(1, 97):
        opened = TODAY - dt.timedelta(days=r.randrange(5, 420))
        who = r.choice(customers)
        old = (TODAY - opened).days > 150
        stage = r.choices(["Won", "Lost"], [55, 45])[0] if old else r.choices(STAGES)[0][0]
        chance = {"Won": 1.0, "Lost": 0.0, **dict(STAGES)}[stage]
        close = opened + dt.timedelta(days=r.randint(30, 140))
        close = close if old else max(close, TODAY + dt.timedelta(days=r.randint(-12, 70)))
        value = round(r.lognormvariate(9.6, 0.7), -2)
        deals.append((i, r.choice(NEEDS), who[0], stage, value, chance, opened, close, who[4]))
    return {
        "customers": (
            ["customer_id", "customer", "state", "terms_days", "account_owner"],
            customers,
        ),
        "products": (
            ["product_id", "product", "category", "unit_cost_rm", "list_price_rm", "supplier_id"],
            products,
        ),
        "suppliers": (["supplier_id", "supplier"], suppliers),
        "invoices": (
            ["invoice_id", "invoice_no", "issued_on", "due_on", "customer_id", "status"],
            invoices,
        ),
        "invoice_lines": (["line_id", "invoice_id", "product_id", "qty", "line_amount_rm"], lines),
        "payments": (["payment_id", "invoice_id", "paid_on", "amount_rm"], payments),
        "stock": (["product_id", "warehouse", "qty_on_hand", "reorder_level"], stock),
        "purchase_orders": (
            ["po_id", "supplier_id", "ordered_on", "promised_on", "received_on", "amount_rm"],
            orders,
        ),
        "deals": (
            ["deal_id", "deal", "customer_id", "stage", "value_rm", "chance", "opened_on"]
            + ["expected_close_on", "owner"],
            deals,
        ),
        "definitions": (["term", "meaning"], list(NOTES)),
    }


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    for name, (header, rows) in build().items():
        with (out / f"kinabalu_{name}.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerows(rows)
        print(f"kinabalu_{name}.csv {len(rows)}")


if __name__ == "__main__":
    main()
