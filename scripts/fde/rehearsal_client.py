"""The made-up client of the FDE rehearsal: Teguh Distribution.

Built on the ``finance_ar`` scenario (seeded, so the truth is known) and then
made messy the way a small company's ERP is: keys nobody declared, one state
written three ways, a customer keyed in twice, dates left empty and personal
data next to the money. Truth is computed here, from these rows, and never read
from DMS.
"""

from __future__ import annotations

import os
import random
from collections import defaultdict
from datetime import date
from typing import Any

import scenarios

AS_OF = date(2026, 6, 30)

SPELLINGS = {
    "Selangor": ["Selangor", "SELANGOR", "Sel."],
    "Kuala Lumpur": ["Kuala Lumpur", "KL", "W.P. Kuala Lumpur"],
    "Johor": ["Johor", "JOHOR", "Johore"],
    "Penang": ["Penang", "Pulau Pinang", "P.Pinang"],
    "Perak": ["Perak", "PERAK", "Prk"],
    "Melaka": ["Melaka", "Malacca", "MELAKA"],
    "Sabah": ["Sabah", "SABAH", "Sbh"],
    "Sarawak": ["Sarawak", "SARAWAK", "Swk"],
    "Singapore": ["Singapore", "SG", "S'pore"],
}
REGION_STATES = {
    "Central": ["Selangor", "Kuala Lumpur"],
    "Northern": ["Penang", "Perak"],
    "Southern": ["Johor", "Melaka"],
    "East Malaysia": ["Sabah", "Sarawak"],
    "Singapore": ["Singapore"],
}

#: table -> (columns with MariaDB types, primary key, declared foreign keys).
#: Only one foreign key is declared. The other five are true and undeclared.
SCHEMA: dict[str, tuple[list[tuple[str, str]], list[str], list[tuple[str, str, str]]]] = {
    "debtor": (
        [
            ("cust_no", "VARCHAR(12)"),
            ("legal_name", "VARCHAR(120)"),
            ("state", "VARCHAR(40)"),
            ("region", "VARCHAR(40)"),
            ("credit_limit", "DECIMAL(12,2)"),
            ("terms_days", "INT"),
            ("contact_name", "VARCHAR(80)"),
            ("contact_email", "VARCHAR(120)"),
            ("contact_phone", "VARCHAR(30)"),
            ("ssm_no", "VARCHAR(20)"),
            ("last_review_date", "DATE"),
        ],
        ["cust_no"],
        [],
    ),
    "ar_invoice": (
        [
            ("invoice_no", "VARCHAR(20)"),
            ("cust_no", "VARCHAR(12)"),
            ("invoice_date", "DATE"),
            ("due_date", "DATE"),
            ("currency", "VARCHAR(3)"),
            ("status", "VARCHAR(10)"),
        ],
        ["invoice_no"],
        [],
    ),
    "ar_invoice_line": (
        [
            ("invoice_no", "VARCHAR(20)"),
            ("line_no", "INT"),
            ("charge_type", "VARCHAR(20)"),
            ("amount", "DECIMAL(12,2)"),
        ],
        ["invoice_no", "line_no"],
        [("invoice_no", "ar_invoice", "invoice_no")],
    ),
    "receipt": (
        [
            ("receipt_id", "INT"),
            ("acc_code", "VARCHAR(12)"),
            ("receipt_date", "DATE"),
            ("amount", "DECIMAL(12,2)"),
            ("method", "VARCHAR(20)"),
        ],
        ["receipt_id"],
        [],
    ),
    "receipt_alloc": (
        [
            ("receipt_id", "INT"),
            ("invoice_no", "VARCHAR(20)"),
            ("amount_applied", "DECIMAL(12,2)"),
        ],
        ["receipt_id", "invoice_no"],
        [],
    ),
    "credit_note": (
        [
            ("cn_no", "VARCHAR(12)"),
            ("inv_ref", "VARCHAR(20)"),
            ("issue_date", "DATE"),
            ("amount", "DECIMAL(12,2)"),
        ],
        ["cn_no"],
        [],
    ),
    "fx_rate": (
        [
            ("currency", "VARCHAR(3)"),
            ("rate_month", "VARCHAR(7)"),
            ("rate_to_myr", "DECIMAL(12,6)"),
        ],
        ["currency", "rate_month"],
        [],
    ),
}

#: child table, child column, parent table, parent column, declared in the ERP.
TRUE_LINKS = [
    ("ar_invoice", "cust_no", "debtor", "cust_no", False),
    ("ar_invoice_line", "invoice_no", "ar_invoice", "invoice_no", True),
    ("receipt", "acc_code", "debtor", "cust_no", False),
    ("receipt_alloc", "receipt_id", "receipt", "receipt_id", False),
    ("receipt_alloc", "invoice_no", "ar_invoice", "invoice_no", False),
    ("credit_note", "inv_ref", "ar_invoice", "invoice_no", False),
]
#: Columns a finance user adds up.
TRUE_MEASURES = {
    ("ar_invoice_line", "amount"),
    ("receipt", "amount"),
    ("receipt_alloc", "amount_applied"),
    ("credit_note", "amount"),
}
TRUE_PII = {
    ("debtor", "contact_name"),
    ("debtor", "contact_email"),
    ("debtor", "contact_phone"),
}

_WORDS = [
    "Maju",
    "Jaya",
    "Sinar",
    "Bestari",
    "Gemilang",
    "Harapan",
    "Mutiara",
    "Cahaya",
    "Permata",
    "Sejahtera",
    "Wawasan",
    "Kencana",
    "Seri",
    "Murni",
    "Utama",
    "Perdana",
]
_TRADES = ["Trading", "Hardware", "Enterprise", "Supplies", "Marketing", "Engineering"]
_PEOPLE = [
    "Aisyah Rahman",
    "Tan Wei Jie",
    "Priya Nair",
    "Daniel Lim",
    "Nurul Huda",
    "Kumar Raj",
    "Wong Mei Ling",
    "Hafiz Ismail",
    "Siti Aminah",
    "Jason Ng",
]


def build() -> dict[str, list[tuple[Any, ...]]]:
    base = scenarios.build("finance_ar")
    r = random.Random(9090 + int(os.environ.get("REHEARSAL_SEED", "0")))
    names: set[str] = set()
    rows: dict[str, list[tuple[Any, ...]]] = {}
    debtors = []
    for i, (cust, _old, region, limit, terms) in enumerate(base.table("customers").rows):
        while True:
            name = f"{r.choice(_WORDS)} {r.choice(_WORDS)} {r.choice(_TRADES)} Sdn Bhd"
            if name not in names:
                break
        names.add(name)
        person = r.choice(_PEOPLE)
        state = r.choice(REGION_STATES[region])
        debtors.append(
            (
                cust,
                name,
                r.choices(SPELLINGS[state], [6, 2, 2])[0],
                region,
                limit,
                terms,
                person,
                f"{person.split()[0].lower()}{i}@example.test",
                f"01{r.randint(0, 9)}-{r.randint(1000000, 9999999)}",
                f"{r.randint(200001000000, 202401999999)}",
                None if r.random() < 0.3 else date(2025, r.randint(1, 12), r.randint(1, 28)),
            )
        )
    invoices = [list(x) for x in base.table("invoices").rows]
    for inv in invoices:
        if r.random() < 0.02:
            inv[3] = None  # no due date keyed in
    # One company keyed in twice: same SSM number, second account, name in caps.
    twin = debtors[6]
    dup = ("C90001", twin[1].upper().replace(" SDN BHD", " SDN. BHD."), *twin[2:])
    debtors.append(dup)
    moved: set[str] = set()
    for inv in invoices:
        if inv[1] == twin[0] and r.random() < 0.5:
            inv[1] = "C90001"
            moved.add(inv[0])
    alloc = [tuple(x) for x in base.table("payment_allocations").rows]
    moved_pay = {a[0] for a in alloc if a[1] in moved}
    receipts = [
        (p[0], "C90001" if p[0] in moved_pay else p[1], p[2], p[3], p[4])
        for p in base.table("payments").rows
    ]
    rows["debtor"] = debtors
    rows["ar_invoice"] = [tuple(x) for x in invoices]
    rows["ar_invoice_line"] = [tuple(x) for x in base.table("invoice_lines").rows]
    rows["receipt"] = receipts
    rows["receipt_alloc"] = alloc
    rows["credit_note"] = [tuple(x) for x in base.table("credit_notes").rows]
    rows["fx_rate"] = [tuple(x) for x in base.table("fx_rates").rows]
    return rows


PRICE_LIST = [
    ("Goods", "G-01", "per carton", 1200.00),
    ("Freight", "F-01", "per trip", 350.00),
    ("Service", "S-01", "per visit", 480.00),
    ("Handling", "H-01", "per pallet", 95.00),
]
#: Region as the sales team writes it, the true region, Jan to Jun 2026 targets.
TARGETS = [
    ("Central Region", "Central", [620, 600, 650, 640, 660, 700]),
    ("NORTHERN", "Northern", [410, 400, 430, 420, 450, 470]),
    ("Sth", "Southern", [380, 370, 390, 400, 410, 420]),
    ("East M'sia", "East Malaysia", [360, 340, 370, 360, 380, 400]),
    ("Singapore", "Singapore", [300, 310, 320, 330, 340, 350]),
]
MONTHS = ["Jan-26", "Feb-26", "Mar-26", "Apr-26", "May-26", "Jun-26"]


def write_excels(folder: str) -> list[str]:
    """Two untidy workbooks: title rows, blank rows, money as text, wide months."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Price List"
    ws.append(["TEGUH DISTRIBUTION - PRICE LIST 2026"])
    ws.append([])
    ws.append(["Charge Type", "Code", "Unit", "Price (RM)"])
    for name, code, unit, price in PRICE_LIST:
        ws.append([name, code, unit, f"RM {price:,.2f}"])
    ws.append([])
    ws.append(["* prices before SST. Ask Ms Lee for discounts."])
    price_path = f"{folder}/price_list.xlsx"
    wb.save(price_path)
    wb = Workbook()
    ws = wb.active
    ws.title = "Targets"
    ws.append(["Sales target FY2026 (RM '000)"])
    ws.append([])
    ws.append(["Region", *MONTHS])
    for label, _true, values in TARGETS:
        ws.append([label, *values])
    ws.append(["TOTAL", *[sum(t[2][i] for t in TARGETS) for i in range(6)]])
    target_path = f"{folder}/sales_target.xlsx"
    wb.save(target_path)
    return [price_path, target_path]


class Truth:
    """Answers computed from the generated rows."""

    def __init__(self) -> None:
        d = build()
        self.d = d
        self.debtor = {x[0]: x for x in d["debtor"]}
        self.inv = {x[0]: x for x in d["ar_invoice"]}
        self.amt: dict[str, float] = defaultdict(float)
        for no, _ln, _t, a in d["ar_invoice_line"]:
            self.amt[no] += a
        self.fx = {(c, m): v for c, m, v in d["fx_rate"]}
        self.state_of = {s: canon for canon, spellings in SPELLINGS.items() for s in spellings}

    def myr(self, no: str, value: float) -> float:
        inv = self.inv[no]
        return value * self.fx[(inv[4], inv[2].strftime("%Y-%m"))]

    def open_amounts(self, as_of: date = AS_OF) -> dict[str, float]:
        """Outstanding per non-void invoice, in the invoice currency."""
        rec = {x[0]: x for x in self.d["receipt"]}
        out = {no: self.amt[no] for no, x in self.inv.items() if x[5] != "void" and x[2] <= as_of}
        for rid, no, a in self.d["receipt_alloc"]:
            if no in out and rec[rid][2] <= as_of:
                out[no] -= a
        for _cn, no, day, a in self.d["credit_note"]:
            if no in out and day <= as_of:
                out[no] -= a
        return out

    def invoiced_myr(self, lo: date, hi: date) -> float:
        return sum(
            self.myr(no, self.amt[no])
            for no, x in self.inv.items()
            if x[5] != "void" and lo <= x[2] <= hi
        )

    def invoiced_by_currency(self, lo: date, hi: date) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for no, x in self.inv.items():
            if x[5] != "void" and lo <= x[2] <= hi:
                out[x[4]] += self.amt[no]
        return dict(out)

    # A receipt is in the currency of the invoice it paid, so there is no one sum
    # across currencies. Receipts applied to no invoice have no stated currency.
    def received(self, lo: date, hi: date) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for rid, no, applied in self.d["receipt_alloc"]:
            if lo <= self._paid_on(rid) <= hi:
                out[self.inv[no][4]] += applied
        return dict(out)

    def received_by_method(self, lo: date, hi: date) -> dict[tuple[str, str], float]:
        how = {x[0]: x[4] for x in self.d["receipt"]}
        out: dict[tuple[str, str], float] = defaultdict(float)
        for rid, no, applied in self.d["receipt_alloc"]:
            if lo <= self._paid_on(rid) <= hi:
                out[(how[rid], self.inv[no][4])] += applied
        return dict(out)

    def _paid_on(self, rid: Any) -> date:
        return next(x[2] for x in self.d["receipt"] if x[0] == rid)

    def top_debtors_myr_invoices(self, n: int) -> list[tuple[str, float]]:
        """Outstanding on MYR invoices per company (the twin accounts added up)."""
        per: dict[str, float] = defaultdict(float)
        names: dict[str, str] = {}
        for no, v in self.open_amounts().items():
            inv = self.inv[no]
            if inv[4] != "MYR":
                continue
            deb = self.debtor[inv[1]]
            per[deb[9]] += v
            names.setdefault(deb[9], deb[1])
        top = sorted(per.items(), key=lambda kv: -kv[1])[:n]
        return [(names[k], round(v, 2)) for k, v in top]

    def top_outstanding_myr(self, n: int) -> list[tuple[str, float]]:
        """Outstanding in every currency at the invoice month's rate, per company."""
        per: dict[str, float] = defaultdict(float)
        names: dict[str, str] = {}
        for no, v in self.open_amounts().items():
            deb = self.debtor[self.inv[no][1]]
            per[deb[9]] += self.myr(no, v)
            names.setdefault(deb[9], deb[1])
        top = sorted(per.items(), key=lambda kv: -kv[1])[:n]
        return [(names[k], round(v, 2)) for k, v in top]

    def overdue(self, currency: str = "MYR") -> tuple[int, float]:
        rows = [
            v
            for no, v in self.open_amounts().items()
            if v > 0.005
            and self.inv[no][4] == currency
            and self.inv[no][3] is not None
            and self.inv[no][3] < AS_OF
        ]
        return len(rows), round(sum(rows), 2)

    def outstanding_by_region(self, currency: str = "MYR") -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for no, v in self.open_amounts().items():
            if self.inv[no][4] == currency:
                out[self.debtor[self.inv[no][1]][3]] += v
        return {k: round(v, 2) for k, v in out.items() if abs(v) > 0.005}

    def debtors_in_state(self, canon: str) -> int:
        """Accounts, the way a list of accounts is counted."""
        return sum(1 for x in self.d["debtor"] if self.state_of[x[2]] == canon)

    def invoice_count(self, lo: date, hi: date, status: str | None = None) -> int:
        return sum(
            1 for x in self.inv.values() if lo <= x[2] <= hi and (status is None or x[5] == status)
        )

    def credit_notes_total(self, lo: date, hi: date) -> tuple[int, dict[str, float]]:
        """Count, and the face amount in each invoice currency."""
        rows = [x for x in self.d["credit_note"] if lo <= x[2] <= hi]
        by_currency: dict[str, float] = defaultdict(float)
        for x in rows:
            by_currency[self.inv[x[1]][4]] += x[3]
        return len(rows), dict(by_currency)

    def missing_review(self) -> int:
        return sum(1 for x in self.d["debtor"] if x[10] is None)

    def missing_due(self) -> int:
        return sum(1 for x in self.inv.values() if x[3] is None)

    def lapsed(self) -> int:
        """Accounts that bought in 2025 and nothing in 2026 (non-void)."""
        y25 = {x[1] for x in self.inv.values() if x[5] != "void" and x[2].year == 2025}
        y26 = {x[1] for x in self.inv.values() if x[5] != "void" and x[2].year == 2026}
        return len(y25 - y26)
