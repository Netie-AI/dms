"""The trial company: Kelopak Hospitality Supplies (invented).

Sells kitchen equipment and consumables to hotels, cafes and caterers. Two
sources: an ERP database (17 tables) and two Excel workbooks. Messy on purpose:
no foreign keys declared, one state written several ways, void invoices that keep
their amounts, credit notes stored as positive numbers, three currencies, service
lines with no item master row, personal data next to money. Deterministic.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

NAME = "Kelopak Hospitality Supplies"
SPACE = "Kelopak"
DB = "kelopak_erp"
STEWARD_WHO = "Farah Idris, finance lead and data steward"
AS_OF = date(2026, 11, 30)
START = date(2024, 12, 1)

MONTHS = [
    f"{y}-{m:02d}"
    for y in (2024, 2025, 2026)
    for m in range(1, 13)
    if date(START.year, START.month, 1) <= date(y, m, 1) <= AS_OF
]

STATES = {
    "Kuala Lumpur": ["Kuala Lumpur", "KL", "W.P. Kuala Lumpur", "K.Lumpur"],
    "Selangor": ["Selangor", "SELANGOR", "Sel"],
    "Penang": ["Penang", "Pulau Pinang", "P. Pinang"],
    "Johor": ["Johor", "Johore", "JOHOR"],
    "Sabah": ["Sabah", "SABAH"],
    "Singapore": ["Singapore", "SG"],
}
GROUPS = {"HTL": "hotel", "CAF": "cafe", "CTR": "caterer", "RTL": "reseller"}
CATEGORIES = [
    ("CK", "Cookware"),
    ("SM", "Small Appliances"),
    ("CN", "Consumables"),
    ("RF", "Refrigeration"),
    ("TW", "Tableware"),
]
#: how the budget workbook spells the same categories
BUDGET_NAMES = {
    "CK": "COOKWARE",
    "SM": "Small appliance",
    "CN": "Consumables",
    "RF": "Refrigeration Equip.",
    "TW": "Table ware",
}
WAREHOUSES = [("PJ", "Petaling Jaya DC"), ("PG", "Penang Store"), ("JB", "Johor Store")]
DEPTS = ["SALES", "WHSE", "FIN", "ADMIN", "SVC"]
SALESMEN = [
    ("S01", "Ahmad Faizal bin Razak"),
    ("S02", "Tan Wei Ling"),
    ("S03", "Priya Nair"),
    ("S04", "Lim Chee Keong"),
    ("S05", "Nurul Huda binti Osman"),
]
#: how the target workbook spells them
TARGET_NAMES = {
    "S01": "Ahmad Faizal",
    "S02": "Wei Ling Tan",
    "S03": "PRIYA",
    "S04": "C.K. Lim",
    "S05": "Nurul Huda",
}

V, I, D, M, R = "VARCHAR(120)", "INT", "DATE", "DECIMAL(14,2)", "DECIMAL(12,6)"

#: table -> (columns, primary key). No foreign key is declared anywhere.
SCHEMA: dict[str, tuple[list[tuple[str, str]], list[str]]] = {
    "cust_mst": (
        [
            ("cust_id", V),
            ("cust_nm", V),
            ("cust_grp_cd", V),
            ("state_txt", V),
            ("contact_person", V),
            ("contact_phone", V),
            ("contact_email", V),
            ("credit_lmt", M),
            ("created_dt", D),
        ],
        ["cust_id"],
    ),
    "emp_mst": (
        [
            ("emp_no", V),
            ("emp_nm", V),
            ("ic_no", V),
            ("dept_cd", V),
            ("job_title", V),
            ("join_dt", D),
            ("resign_dt", D),
            ("basic_sal", M),
            ("salesman_cd", V),
        ],
        ["emp_no"],
    ),
    "payroll": (
        [("emp_no", V), ("pay_mth", V), ("gross_pay", M), ("epf_er", M), ("net_pay", M)],
        ["emp_no", "pay_mth"],
    ),
    "item_cat": ([("cat_cd", V), ("cat_nm", V)], ["cat_cd"]),
    "item_mst": (
        [
            ("sku", V),
            ("item_desc", V),
            ("cat_cd", V),
            ("uom", V),
            ("std_cost", M),
            ("active_flg", V),
        ],
        ["sku"],
    ),
    "sls_hdr": (
        [
            ("inv_no", V),
            ("doc_type", V),
            ("cust_id", V),
            ("inv_dt", D),
            ("due_dt", D),
            ("ccy", V),
            ("status", V),
            ("salesman_cd", V),
            ("ref_inv_no", V),
        ],
        ["inv_no"],
    ),
    "sls_ln": (
        [
            ("inv_no", V),
            ("ln_no", I),
            ("sku", V),
            ("qty", I),
            ("unit_prc", M),
            ("disc_pct", M),
            ("line_amt", M),
            ("tax_amt", M),
        ],
        ["inv_no", "ln_no"],
    ),
    "rcpt": (
        [("rcpt_no", V), ("cust_id", V), ("rcpt_dt", D), ("amt", M), ("ccy", V), ("method", V)],
        ["rcpt_no"],
    ),
    "rcpt_alloc": ([("rcpt_no", V), ("inv_no", V), ("alloc_amt", M)], ["rcpt_no", "inv_no"]),
    "fx_mth": ([("ccy", V), ("yr_mth", V), ("rate_to_myr", R)], ["ccy", "yr_mth"]),
    "supp_mst": (
        [
            ("supp_id", V),
            ("supp_nm", V),
            ("country", V),
            ("ccy", V),
            ("bank_acct_no", V),
            ("contact_email", V),
        ],
        ["supp_id"],
    ),
    "po_hdr": ([("po_no", V), ("supp_id", V), ("po_dt", D), ("ccy", V), ("status", V)], ["po_no"]),
    "po_ln": (
        [("po_no", V), ("ln_no", I), ("sku", V), ("qty_ord", I), ("unit_cost", M)],
        ["po_no", "ln_no"],
    ),
    "grn": (
        [("grn_no", V), ("po_no", V), ("sku", V), ("qty_rcv", I), ("grn_dt", D), ("wh_cd", V)],
        ["grn_no"],
    ),
    "wh_mst": ([("wh_cd", V), ("wh_nm", V)], ["wh_cd"]),
    "stk_mov": (
        [("mov_id", I), ("sku", V), ("wh_cd", V), ("mov_dt", D), ("mov_type", V), ("qty", I)],
        ["mov_id"],
    ),
    "ap_inv": (
        [
            ("ap_no", V),
            ("supp_id", V),
            ("supp_inv_no", V),
            ("inv_dt", D),
            ("due_dt", D),
            ("amt", M),
            ("ccy", V),
            ("paid_flg", V),
        ],
        ["ap_no"],
    ),
}

#: true joins: (child, child columns, parent, parent columns). Month joins use yr_mth.
TRUE_LINKS = [
    ("sls_hdr", "cust_id", "cust_mst", "cust_id"),
    ("sls_hdr", "salesman_cd", "emp_mst", "salesman_cd"),
    ("sls_hdr", "ref_inv_no", "sls_hdr", "inv_no"),
    ("sls_ln", "inv_no", "sls_hdr", "inv_no"),
    ("sls_ln", "sku", "item_mst", "sku"),
    ("item_mst", "cat_cd", "item_cat", "cat_cd"),
    ("rcpt", "cust_id", "cust_mst", "cust_id"),
    ("rcpt_alloc", "rcpt_no", "rcpt", "rcpt_no"),
    ("rcpt_alloc", "inv_no", "sls_hdr", "inv_no"),
    ("payroll", "emp_no", "emp_mst", "emp_no"),
    ("po_hdr", "supp_id", "supp_mst", "supp_id"),
    ("po_ln", "po_no", "po_hdr", "po_no"),
    ("po_ln", "sku", "item_mst", "sku"),
    ("grn", "po_no", "po_hdr", "po_no"),
    ("grn", "sku", "item_mst", "sku"),
    ("grn", "wh_cd", "wh_mst", "wh_cd"),
    ("stk_mov", "sku", "item_mst", "sku"),
    ("stk_mov", "wh_cd", "wh_mst", "wh_cd"),
    ("ap_inv", "supp_id", "supp_mst", "supp_id"),
]
TRUE_PII = {
    ("cust_mst", "contact_person"),
    ("cust_mst", "contact_phone"),
    ("cust_mst", "contact_email"),
    ("emp_mst", "emp_nm"),
    ("emp_mst", "ic_no"),
    ("emp_mst", "basic_sal"),
    ("payroll", "gross_pay"),
    ("payroll", "net_pay"),
    ("supp_mst", "bank_acct_no"),
    ("supp_mst", "contact_email"),
}
#: (name, table, expression a certified measure should carry, condition it must respect)
TRUE_MEASURES = [
    ("sales_before_tax", "sls_ln", "SUM(line_amt)", "credit notes subtract, void excluded"),
    ("sales_tax", "sls_ln", "SUM(tax_amt)", "credit notes subtract, void excluded"),
    ("units_sold", "sls_ln", "SUM(qty)", "credit notes subtract, void excluded"),
    ("invoice_count", "sls_hdr", "COUNT(*)", "doc_type IN, void excluded"),
    ("collections", "rcpt", "SUM(amt)", "per currency"),
    ("purchase_value", "po_ln", "SUM(qty_ord*unit_cost)", "cancelled PO excluded"),
    ("qty_received", "grn", "SUM(qty_rcv)", ""),
    ("stock_on_hand", "stk_mov", "SUM(qty)", "IN plus, OUT minus, ADJ signed"),
    ("payroll_cost", "payroll", "SUM(gross_pay+epf_er)", ""),
    ("supplier_unpaid", "ap_inv", "SUM(amt)", "paid_flg N"),
]


def _day(rng: random.Random, lo: date, hi: date) -> date:
    return lo + timedelta(days=rng.randrange((hi - lo).days + 1))


def build() -> dict[str, list[list[Any]]]:
    rng = random.Random(20261224)
    d: dict[str, list[list[Any]]] = {t: [] for t in SCHEMA}
    d["item_cat"] = [list(c) for c in CATEGORIES]
    d["wh_mst"] = [list(w) for w in WAREHOUSES]

    first = ["Aina", "Boon", "Chong", "Devi", "Farid", "Grace", "Hafiz", "Ivy", "Jason", "Kavi"]
    last = ["Abdullah", "Lee", "Kumar", "Wong", "Ismail", "Ng", "Raj", "Yusof", "Goh", "Hassan"]
    person = lambda: f"{rng.choice(first)} {rng.choice(last)}"  # noqa: E731
    phone = lambda: f"01{rng.randrange(1, 9)}-{rng.randrange(1000000, 9999999)}"  # noqa: E731

    # staff
    for n in range(1, 41):
        code = None
        name = person()
        dept = DEPTS[n % len(DEPTS)]
        if n <= 5:
            code, name = SALESMEN[n - 1]
            dept = "SALES"
        join = _day(rng, date(2019, 1, 1), date(2026, 8, 1))
        resign = None
        if n > 5 and rng.random() < 0.2:
            resign = _day(rng, max(join, date(2025, 1, 1)), AS_OF)
        if n <= 5:
            join = date(2021, 3, 1)
        ic = (
            f"{rng.randrange(70, 99)}{rng.randrange(1, 13):02d}{rng.randrange(1, 28):02d}-"
            f"{rng.randrange(1, 15):02d}-{rng.randrange(1000, 9999)}"
        )
        d["emp_mst"].append(
            [
                f"E{n:03d}",
                name,
                ic,
                dept,
                "Executive" if n % 7 else "Manager",
                join,
                resign,
                float(rng.randrange(25, 90) * 100),
                code,
            ]
        )
    for e in d["emp_mst"]:
        for m in MONTHS:
            y, mm = int(m[:4]), int(m[5:])
            start = date(y, mm, 1)
            if e[5] <= start and (e[6] is None or e[6] >= start):
                gross = float(e[7]) + rng.randrange(0, 6) * 50
                d["payroll"].append(
                    [e[0], m, gross, round(gross * 0.13, 2), round(gross * 0.87, 2)]
                )

    # customers
    towns = [
        "Seri",
        "Damai",
        "Mutiara",
        "Bayu",
        "Indah",
        "Pelangi",
        "Sentosa",
        "Harmoni",
        "Cahaya",
        "Permata",
        "Anggerik",
        "Kenanga",
    ]
    kinds = {"HTL": "Hotel", "CAF": "Cafe", "CTR": "Catering", "RTL": "Trading"}
    states = list(STATES)
    weights = [30, 25, 15, 12, 6, 12]
    names = set()
    for n in range(1, 81):
        grp = rng.choice(list(GROUPS))
        while True:
            nm = f"{rng.choice(towns)} {rng.choice(towns)} {kinds[grp]} Sdn Bhd"
            if nm not in names and len(set(nm.split()[:2])) == 2:
                break
        names.add(nm)
        state = rng.choices(states, weights)[0]
        d["cust_mst"].append(
            [
                f"C{n:04d}",
                nm,
                grp,
                rng.choice(STATES[state]),
                person(),
                phone(),
                f"buyer{n}@example.com",
                float(rng.choice([30, 50, 80, 120, 150]) * 1000),
                _day(rng, date(2018, 1, 1), date(2026, 3, 1)),
            ]
        )
    state_of = {s: k for k, v in STATES.items() for s in v}

    # items
    words = {
        "CK": ["Wok", "Stock Pot", "Fry Pan", "Gastronorm Tray"],
        "SM": ["Blender", "Toaster", "Kettle", "Mixer"],
        "CN": ["Cling Film", "Takeaway Box", "Napkin", "Detergent"],
        "RF": ["Chiller", "Freezer", "Ice Maker", "Display Fridge"],
        "TW": ["Plate", "Bowl", "Cutlery Set", "Glass"],
    }
    base = {"CK": 90, "SM": 220, "CN": 25, "RF": 2600, "TW": 18}
    k = 0
    for cat, _nm in CATEGORIES:
        for w in words[cat]:
            for size in ("S", "L"):
                k += 1
                cost = round(base[cat] * rng.uniform(0.8, 1.3) * (1.4 if size == "L" else 1), 2)
                d["item_mst"].append(
                    [
                        f"{cat}-{k:03d}",
                        f"{w} {size}",
                        cat,
                        "CTN" if cat == "CN" else "PCS",
                        cost,
                        "N" if k % 13 == 0 else "Y",
                    ]
                )

    # rates
    for m in MONTHS:
        y, mm = int(m[:4]), int(m[5:])
        t = (y - 2024) * 12 + mm
        d["fx_mth"].append(["SGD", m, round(3.30 + 0.002 * t + rng.uniform(-0.02, 0.02), 4)])
        d["fx_mth"].append(["USD", m, round(4.45 - 0.006 * t + rng.uniform(-0.03, 0.03), 4)])
        d["fx_mth"].append(["MYR", m, 1.0])

    # sales
    inv_n = cn_n = rc_n = 0
    days = (AS_OF - START).days
    for i in range(2400):
        inv_dt = START + timedelta(days=min(days, int(i * days / 2400 + rng.randrange(0, 4))))
        cust = rng.choice(d["cust_mst"])
        # six accounts stopped buying at the end of 2025
        while inv_dt.year == 2026 and int(cust[0][1:]) % 13 == 0:
            cust = rng.choice(d["cust_mst"])
        ccy = (
            "SGD" if state_of[cust[3]] == "Singapore" else ("USD" if rng.random() < 0.03 else "MYR")
        )
        inv_n += 1
        no = f"INV{inv_n:05d}"
        status = "V" if rng.random() < 0.035 else "P"
        sm = SALESMEN[int(cust[0][1:]) % 5][0] if rng.random() > 0.04 else None
        d["sls_hdr"].append(
            [no, "IN", cust[0], inv_dt, inv_dt + timedelta(days=30), ccy, status, sm, None]
        )
        lines = []
        for ln in range(1, rng.randrange(2, 6)):
            item = rng.choice(d["item_mst"])
            qty = rng.randrange(1, 4 if item[2] == "RF" else 30)
            prc = round(float(item[4]) * rng.uniform(1.18, 1.55), 2)
            if ccy == "SGD":
                prc = round(prc / 3.35, 2)
            elif ccy == "USD":
                prc = round(prc / 4.3, 2)
            disc = float(rng.choice([0, 0, 0, 5, 10]))
            amt = round(qty * prc * (1 - disc / 100), 2)
            tax = 0.0 if ccy != "MYR" else round(amt * 0.08, 2)
            lines.append([no, ln, item[0], qty, prc, disc, amt, tax])
        if rng.random() < 0.15:  # delivery charge: no item master row
            amt = float(rng.choice([30, 50, 80]))
            lines.append(
                [
                    no,
                    len(lines) + 1,
                    "SVC-DEL",
                    1,
                    amt,
                    0.0,
                    amt,
                    0.0 if ccy != "MYR" else round(amt * 0.08, 2),
                ]
            )
        d["sls_ln"].extend(lines)
        total = round(sum(x[6] + x[7] for x in lines), 2)
        credited = 0.0
        if status == "P" and rng.random() < 0.06:
            cn_n += 1
            cno = f"CN{cn_n:05d}"
            x = lines[0]
            q = max(1, x[3] // 2)
            amt = round(q * x[4] * (1 - x[5] / 100), 2)
            tax = 0.0 if ccy != "MYR" else round(amt * 0.08, 2)
            d["sls_hdr"].append(
                [
                    cno,
                    "CN",
                    cust[0],
                    min(AS_OF, inv_dt + timedelta(days=rng.randrange(3, 20))),
                    None,
                    ccy,
                    "P",
                    sm,
                    no,
                ]
            )
            d["sls_ln"].append([cno, 1, x[2], q, x[4], x[5], amt, tax])
            credited = round(amt + tax, 2)
        # payment
        age = (AS_OF - inv_dt).days
        if status == "P" and age > 20 and rng.random() < (0.93 if age > 90 else 0.6):
            pay = round(total - credited, 2)
            if rng.random() < 0.08:
                pay = round(pay * rng.choice([0.3, 0.5]), 2)
            if pay > 0:
                rc_n += 1
                rno = f"RC{rc_n:05d}"
                rdt = min(AS_OF, inv_dt + timedelta(days=rng.randrange(10, 60)))
                d["rcpt"].append(
                    [
                        rno,
                        cust[0],
                        rdt,
                        pay,
                        ccy,
                        rng.choice(["TT", "TT", "CHQ", "CASH", "DUITNOW"]),
                    ]
                )
                d["rcpt_alloc"].append([rno, no, pay])

    # purchasing
    countries = [("China", "USD"), ("Malaysia", "MYR"), ("Singapore", "SGD"), ("Italy", "USD")]
    sn = ["Golden", "Eastern", "Prima", "Union", "Apex", "Sinar", "Mega", "Pacific"]
    st = ["Kitchenware", "Appliances", "Packaging", "Cooling Systems", "Ceramics"]
    for n in range(1, 21):
        country, ccy = countries[n % 4]
        d["supp_mst"].append(
            [
                f"V{n:03d}",
                f"{sn[n % 8]} {st[n % 5]} {'Co Ltd' if ccy == 'USD' else 'Sdn Bhd'}",
                country,
                ccy,
                f"{rng.randrange(10**11, 10**12)}",
                f"ap{n}@example.net",
            ]
        )
    po_n = grn_n = ap_n = 0
    for i in range(420):
        po_dt = START + timedelta(days=int(i * days / 420))
        supp = rng.choice(d["supp_mst"])
        status = "X" if rng.random() < 0.06 else ("O" if (AS_OF - po_dt).days < 30 else "C")
        po_n += 1
        po = f"PO{po_n:05d}"
        d["po_hdr"].append([po, supp[0], po_dt, supp[3], status])
        value = 0.0
        for ln in range(1, rng.randrange(2, 5)):
            item = rng.choice(d["item_mst"])
            qty = rng.randrange(10, 24) if item[2] == "RF" else rng.randrange(60, 260)
            cost = round(float(item[4]) / {"MYR": 1, "SGD": 3.35, "USD": 4.3}[supp[3]], 2)
            d["po_ln"].append([po, ln, item[0], qty, cost])
            value += qty * cost
            if status == "C":
                got = qty if rng.random() > 0.1 else qty - rng.randrange(1, max(2, qty // 5))
                grn_n += 1
                wh = rng.choices(["PJ", "PG", "JB"], [60, 25, 15])[0]
                gdt = min(AS_OF, po_dt + timedelta(days=rng.randrange(7, 35)))
                d["grn"].append([f"GRN{grn_n:05d}", po, item[0], got, gdt, wh])
        if status == "C":
            ap_n += 1
            idt = min(AS_OF, po_dt + timedelta(days=rng.randrange(10, 30)))
            paid = "Y" if (AS_OF - idt).days > 60 and rng.random() < 0.94 else "N"
            d["ap_inv"].append(
                [
                    f"AP{ap_n:05d}",
                    supp[0],
                    f"SI-{rng.randrange(1000, 99999)}",
                    idt,
                    idt + timedelta(days=45),
                    round(value, 2),
                    supp[3],
                    paid,
                ]
            )

    # stock movements: receipts in, sales out, a few adjustments
    mov = 0

    def add(sku: str, wh: str, day: date, kind: str, qty: int) -> None:
        nonlocal mov
        mov += 1
        d["stk_mov"].append([mov, sku, wh, day, kind, qty])

    for g in d["grn"]:
        add(g[2], g[5], g[4], "IN", g[3])
    hdr = {h[0]: h for h in d["sls_hdr"]}
    for x in d["sls_ln"]:
        h = hdr[x[0]]
        if x[2] != "SVC-DEL" and h[6] == "P" and h[1] == "IN":
            add(x[2], rng.choices(["PJ", "PG", "JB"], [60, 25, 15])[0], h[3], "OUT", -x[3])
    for _ in range(60):
        add(
            rng.choice(d["item_mst"])[0],
            rng.choice(["PJ", "PG", "JB"]),
            _day(rng, START, AS_OF),
            "ADJ",
            rng.choice([-5, -3, -1, 2, 4]),
        )
    return d


def budget_rows() -> list[tuple[str, str, float]]:
    """(cat_cd, month, budget RM) for 2026, from the sales-budget workbook."""
    rng = random.Random(7)
    base = {"CK": 90, "SM": 120, "CN": 45, "RF": 330, "TW": 30}
    return [
        (cat, f"2026-{m:02d}", float(round(base[cat] * rng.uniform(0.9, 1.2)) * 1000))
        for cat, _ in CATEGORIES
        for m in range(1, 13)
    ]


def target_rows() -> list[tuple[str, str, float]]:
    """(salesman_cd, month, target RM) for 2026."""
    rng = random.Random(11)
    return [
        (code, f"2026-{m:02d}", float(rng.randrange(90, 160) * 1000))
        for code, _ in SALESMEN
        for m in range(1, 13)
    ]


def write_excels(folder: str) -> list[str]:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Budget FY2026"
    ws.append(["KELOPAK - SALES BUDGET FY2026 (RM, before tax)"])
    ws.append([])
    ws.append(["Category", "Month", "Budget (RM)"])
    for cat, month, value in budget_rows():
        ws.append([BUDGET_NAMES[cat], month, value])
    ws.append([])
    ws.append(["Prepared by Finance. Figures exclude service tax."])
    budget = f"{folder}/sales_budget_2026.xlsx"
    wb.save(budget)
    wb = Workbook()
    ws = wb.active
    ws.title = "Targets"
    ws.append(["Salesman monthly targets 2026"])
    ws.append([])
    ws.append(["Salesman", "Code", "Month", "Target RM"])
    for code, month, value in target_rows():
        ws.append([TARGET_NAMES[code], code, month, value])
    target = f"{folder}/salesman_targets_2026.xlsx"
    wb.save(target)
    return [budget, target]


def private_values() -> list[str]:
    """Strings that must never show in an answer."""
    return [x for row in build()["cust_mst"] for x in (row[4], row[5], row[6])]


EXAMPLE_QUESTIONS = [
    "Net sales last month by product category.",
    "Outstanding amount for one named customer.",
    "Invoices issued last week with their totals.",
    "Purchase orders still open.",
    "Stock on hand for one item by warehouse.",
    "Money received last month by payment method.",
    "Headcount by job title.",
    "Unpaid supplier bills due in the next 30 days.",
]
