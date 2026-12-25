"""The second trial company: Sinar Angkat Machinery Rental (invented).

Hires out construction machines from four depots. One ERP database (12 tables)
and one Excel workbook. No foreign keys declared, deposits billed beside rent,
credit notes as positive numbers, draft and void bills that keep their amounts,
two currencies, machines still out with no off-hire date, staff pay beside
operations. Deterministic.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

NAME = "Sinar Angkat Machinery Rental"
SPACE = "Sinar Angkat"
DB = "sinar_erp"
STEWARD_WHO = "Nadia Karim, finance manager and data steward"
AS_OF = date(2026, 10, 31)
START = date(2025, 1, 1)

V, I, D, M, R = "VARCHAR(120)", "INT", "DATE", "DECIMAL(14,2)", "DECIMAL(12,6)"

SCHEMA: dict[str, tuple[list[tuple[str, str]], list[str]]] = {
    "cust": (
        [
            ("cust_no", V),
            ("cust_name", V),
            ("industry", V),
            ("state_name", V),
            ("pic_name", V),
            ("pic_phone", V),
            ("credit_days", I),
            ("opened_on", D),
        ],
        ["cust_no"],
    ),
    "depot": ([("depot_id", V), ("depot_name", V)], ["depot_id"]),
    "eq_class": ([("class_cd", V), ("class_name", V)], ["class_cd"]),
    "equipment": (
        [
            ("eq_no", V),
            ("class_cd", V),
            ("model", V),
            ("depot_id", V),
            ("acquired_on", D),
            ("purchase_cost", M),
            ("disposed_on", D),
        ],
        ["eq_no"],
    ),
    "staff": (
        [
            ("staff_id", V),
            ("staff_name", V),
            ("mykad", V),
            ("job_role", V),
            ("depot_id", V),
            ("monthly_salary", M),
            ("joined_on", D),
        ],
        ["staff_id"],
    ),
    "hire": (
        [
            ("hire_no", V),
            ("cust_no", V),
            ("depot_id", V),
            ("rep_id", V),
            ("start_on", D),
            ("end_on", D),
            ("hire_status", V),
            ("ccy", V),
        ],
        ["hire_no"],
    ),
    "hire_line": (
        [
            ("hire_no", V),
            ("line_no", I),
            ("eq_no", V),
            ("day_rate", M),
            ("on_hire", D),
            ("off_hire", D),
        ],
        ["hire_no", "line_no"],
    ),
    "bill": (
        [
            ("bill_no", V),
            ("hire_no", V),
            ("cust_no", V),
            ("bill_date", D),
            ("due_on", D),
            ("kind", V),
            ("ref_bill", V),
            ("ccy", V),
            ("bill_status", V),
        ],
        ["bill_no"],
    ),
    "bill_line": (
        [
            ("bill_no", V),
            ("line_no", I),
            ("charge_type", V),
            ("eq_no", V),
            ("amount", M),
            ("sst", M),
        ],
        ["bill_no", "line_no"],
    ),
    "payment": (
        [("pay_no", V), ("bill_no", V), ("paid_on", D), ("amount", M), ("method", V)],
        ["pay_no"],
    ),
    "fx": ([("ccy", V), ("month_key", V), ("to_myr", R)], ["ccy", "month_key"]),
    "workorder": (
        [
            ("wo_no", V),
            ("eq_no", V),
            ("opened_on", D),
            ("closed_on", D),
            ("wo_type", V),
            ("tech_id", V),
            ("cost_myr", M),
        ],
        ["wo_no"],
    ),
}

#: (child, column, parent, parent column)
TRUE_LINKS = [
    ("equipment", "class_cd", "eq_class", "class_cd"),
    ("equipment", "depot_id", "depot", "depot_id"),
    ("staff", "depot_id", "depot", "depot_id"),
    ("hire", "cust_no", "cust", "cust_no"),
    ("hire", "depot_id", "depot", "depot_id"),
    ("hire", "rep_id", "staff", "staff_id"),
    ("hire_line", "hire_no", "hire", "hire_no"),
    ("hire_line", "eq_no", "equipment", "eq_no"),
    ("bill", "hire_no", "hire", "hire_no"),
    ("bill", "cust_no", "cust", "cust_no"),
    ("bill", "ref_bill", "bill", "bill_no"),
    ("bill_line", "bill_no", "bill", "bill_no"),
    ("bill_line", "eq_no", "equipment", "eq_no"),
    ("payment", "bill_no", "bill", "bill_no"),
    ("workorder", "eq_no", "equipment", "eq_no"),
    ("workorder", "tech_id", "staff", "staff_id"),
]
TRUE_PII = {
    ("cust", "pic_name"),
    ("cust", "pic_phone"),
    ("staff", "staff_name"),
    ("staff", "mykad"),
    ("staff", "monthly_salary"),
}
TRUE_MEASURES = [
    ("revenue", "bill_line", "SUM(amount)", "posted only, credit notes subtract, no deposits"),
    ("service_tax", "bill_line", "SUM(sst)", "posted only, credit notes subtract"),
    ("collections", "payment", "SUM(amount)", "per currency"),
    ("maintenance_cost", "workorder", "SUM(cost_myr)", ""),
    ("fleet_cost", "equipment", "SUM(purchase_cost)", "not disposed"),
]

DEPOTS = [("D1", "Shah Alam"), ("D2", "Pasir Gudang"), ("D3", "Butterworth"), ("D4", "Kuantan")]
#: how the budget workbook spells the depots
BUDGET_NAMES = {"D1": "SHAH ALAM HQ", "D2": "Pasir Gudang (JB)", "D3": "B'worth", "D4": "Kuantan "}
CLASSES = [
    ("EX", "Excavator", 650, 380_000),
    ("BH", "Backhoe Loader", 420, 260_000),
    ("SL", "Scissor Lift", 180, 75_000),
    ("BL", "Boom Lift", 390, 240_000),
    ("GN", "Generator", 210, 90_000),
    ("CM", "Compactor", 260, 150_000),
]
MONTHS = [f"{y}-{m:02d}" for y in (2025, 2026) for m in range(1, 13) if date(y, m, 1) <= AS_OF]


def _day(rng: random.Random, lo: date, hi: date) -> date:
    return lo + timedelta(days=rng.randrange((hi - lo).days + 1))


def build() -> dict[str, list[list[Any]]]:
    rng = random.Random(20261031)
    d: dict[str, list[list[Any]]] = {t: [] for t in SCHEMA}
    d["depot"] = [list(x) for x in DEPOTS]
    d["eq_class"] = [[c, n] for c, n, _r, _p in CLASSES]
    first = ["Amir", "Bala", "Chin", "Dina", "Eka", "Faris", "Gopal", "Hana", "Irfan", "Joyce"]
    last = ["Rahman", "Tan", "Raju", "Lim", "Ismail", "Yap", "Menon", "Zaki", "Ho", "Salleh"]
    person = lambda: f"{rng.choice(first)} {rng.choice(last)}"  # noqa: E731
    mobile = lambda: f"01{rng.randrange(1, 9)}-{rng.randrange(1000000, 9999999)}"  # noqa: E731

    for n in range(1, 37):
        role = "SALES" if n <= 8 else ("TECH" if n <= 22 else rng.choice(["OPS", "ADMIN", "FIN"]))
        d["staff"].append(
            [
                f"ST{n:03d}",
                person(),
                f"{rng.randrange(70, 99)}0{rng.randrange(1, 9)}1{rng.randrange(1, 9)}-"
                f"{rng.randrange(10, 14)}-{rng.randrange(1000, 9999)}",
                role,
                DEPOTS[n % 4][0],
                float(rng.randrange(28, 95) * 100),
                _day(rng, date(2018, 1, 1), date(2026, 6, 1)),
            ]
        )
    reps = [s[0] for s in d["staff"] if s[3] == "SALES"]
    techs = [s[0] for s in d["staff"] if s[3] == "TECH"]

    places = ["Jaya", "Maju", "Teguh", "Sinergi", "Bina", "Padu", "Utama", "Wawasan", "Setia"]
    trades = {
        "construction": "Construction",
        "oil_gas": "Engineering",
        "events": "Events",
        "manufacturing": "Industries",
        "government": "Works",
    }
    seen: set[str] = set()
    for n in range(1, 61):
        industry = rng.choice(list(trades))
        while True:
            name = f"{rng.choice(places)} {rng.choice(places)} {trades[industry]} Sdn Bhd"
            if n > 54:
                name = f"{rng.choice(places)} {rng.choice(places)} {trades[industry]} Pte Ltd"
            if name not in seen and len(set(name.split()[:2])) == 2:
                break
        seen.add(name)
        state = "Singapore" if n > 54 else rng.choice(["Selangor", "Johor", "Penang", "Pahang"])
        d["cust"].append(
            [
                f"C{n:03d}",
                name,
                industry,
                state,
                person(),
                mobile(),
                rng.choice([30, 30, 45, 60]),
                _day(rng, date(2017, 1, 1), date(2026, 5, 1)),
            ]
        )

    k = 0
    for code, name, rate, price in CLASSES:
        for _ in range(14):
            k += 1
            got = _day(rng, date(2019, 1, 1), date(2026, 3, 1))
            gone = _day(rng, date(2026, 1, 1), AS_OF) if k % 17 == 0 else None
            d["equipment"].append(
                [
                    f"EQ{k:04d}",
                    code,
                    f"{name} {rng.choice('ABCD')}{rng.randrange(10, 90)}",
                    rng.choice(DEPOTS)[0],
                    got,
                    float(round(price * rng.uniform(0.85, 1.2), -2)),
                    gone,
                ]
            )
    rate_of = {c: r for c, _n, r, _p in CLASSES}

    for m in MONTHS:
        t = (int(m[:4]) - 2025) * 12 + int(m[5:])
        d["fx"].append(["SGD", m, round(3.29 + 0.004 * t + rng.uniform(-0.015, 0.015), 4)])
        d["fx"].append(["MYR", m, 1.0])

    bn = cn = pn = 0
    span = (AS_OF - START).days
    free_from = {e[0]: START for e in d["equipment"]}
    for i in range(900):
        start = START + timedelta(days=int(i * span / 900))
        cust = rng.choice(d["cust"][:54] if rng.random() > 0.1 else d["cust"][54:])
        ccy = "SGD" if cust[3] == "Singapore" else "MYR"
        depot = rng.choice(DEPOTS)[0]
        ready = [
            e
            for e in d["equipment"]
            if e[3] == depot
            and free_from[e[0]] <= start
            and e[4] <= start
            and (e[6] is None or e[6] > start + timedelta(days=60))
        ]
        if not ready:
            continue
        hire_no = f"H{i + 1:05d}"
        cancelled = rng.random() < 0.05
        picked = rng.sample(ready, min(len(ready), rng.choice([1, 1, 1, 2, 3])))
        lines = []
        ends = []
        for ln, e in enumerate(picked, 1):
            days = rng.randrange(3, 55)
            off: date | None = start + timedelta(days=days - 1)
            if off > AS_OF:
                off = None
            rate = float(
                round(rate_of[e[1]] * rng.uniform(0.9, 1.1) / (3.3 if ccy == "SGD" else 1))
            )
            d["hire_line"].append([hire_no, ln, e[0], rate, start, off])
            lines.append((e[0], rate, start, off))
            ends.append(off)
            if not cancelled:
                free_from[e[0]] = (off or AS_OF) + timedelta(days=2)
        end = None if any(x is None for x in ends) else max(x for x in ends if x)
        status = "CANC" if cancelled else ("OPEN" if end is None else "CLOSED")
        d["hire"].append([hire_no, cust[0], depot, rng.choice(reps), start, end, status, ccy])
        if cancelled:
            continue
        # one bill per hire, raised when it ends or at month end while still out
        billed = min(AS_OF, end or AS_OF)
        bn += 1
        bill = f"B{bn:05d}"
        state = "POSTED"
        if rng.random() < 0.03:
            state = "VOID"
        elif (AS_OF - billed).days < 10 and rng.random() < 0.4:
            state = "DRAFT"
        due = billed + timedelta(days=cust[6])
        d["bill"].append([bill, hire_no, cust[0], billed, due, "INV", None, ccy, state])
        total = 0.0
        ln = 0

        def add(kind: str, eq: str | None, amount: float) -> None:
            nonlocal ln, total
            ln += 1
            tax = round(amount * 0.08, 2) if kind != "DEPOSIT" and ccy == "MYR" else 0.0
            d["bill_line"].append([bill, ln, kind, eq, round(amount, 2), tax])
            total += amount + tax

        for eq, rate, on, off in lines:
            used = ((off or billed) - on).days + 1
            add("RENT", eq, rate * used)
        add("TRANSPORT", None, float(rng.randrange(2, 9) * 100) / (3.3 if ccy == "SGD" else 1))
        if rng.random() < 0.06:
            add("DAMAGE", picked[0][0], float(rng.randrange(3, 40) * 100))
        if rng.random() < 0.25:
            add("DEPOSIT", None, float(rng.choice([1000, 2000, 5000])))
        credited = 0.0
        if state == "POSTED" and rng.random() < 0.06:
            cn += 1
            note = f"CN{cn:04d}"
            amount = round(lines[0][1] * rng.randrange(1, 4), 2)
            tax = round(amount * 0.08, 2) if ccy == "MYR" else 0.0
            when = min(AS_OF, billed + timedelta(days=rng.randrange(3, 25)))
            d["bill"].append([note, hire_no, cust[0], when, None, "CRN", bill, ccy, "POSTED"])
            d["bill_line"].append([note, 1, "RENT", lines[0][0], amount, tax])
            credited = amount + tax
        age = (AS_OF - billed).days
        if state == "POSTED" and age > 15 and rng.random() < (0.9 if age > 90 else 0.55):
            paid = round(total - credited, 2)
            if rng.random() < 0.1:
                paid = round(paid * 0.5, 2)
            pn += 1
            when = min(AS_OF, billed + timedelta(days=rng.randrange(8, 75)))
            d["payment"].append(
                [f"P{pn:05d}", bill, when, paid, rng.choice(["TT", "TT", "CHQ", "FPX"])]
            )

    for n in range(1, 521):
        e = rng.choice(d["equipment"])
        opened = _day(rng, START, AS_OF)
        closed: date | None = opened + timedelta(days=rng.randrange(0, 14))
        if closed > AS_OF:
            closed = None
        kind = "SERVICE" if rng.random() < 0.65 else "REPAIR"
        d["workorder"].append(
            [
                f"W{n:05d}",
                e[0],
                opened,
                closed,
                kind,
                rng.choice(techs),
                float(rng.randrange(2, 18 if kind == "SERVICE" else 90) * 100),
            ]
        )
    return d


def budget_rows() -> list[tuple[str, str, float]]:
    """(depot_id, month, revenue budget RM) for 2026."""
    rng = random.Random(3)
    return [
        (dep, f"2026-{m:02d}", float(rng.randrange(150, 260) * 1000))
        for dep, _ in DEPOTS
        for m in range(1, 13)
    ]


def write_excels(folder: str) -> list[str]:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Revenue Budget 2026"
    ws.append(["SINAR ANGKAT - REVENUE BUDGET 2026 (RM, excl. SST and deposits)"])
    ws.append([])
    ws.append(["Depot", "Month", "Budget RM"])
    for dep, month, value in budget_rows():
        ws.append([BUDGET_NAMES[dep], month, value])
    path = f"{folder}/depot_budget_2026.xlsx"
    wb.save(path)
    return [path]


def private_values() -> list[str]:
    """Strings that must never show in an answer."""
    rows = build()
    out = [x for r in rows["cust"] for x in (r[4], r[5])]
    out += [x for r in rows["staff"] for x in (r[1], r[2])]
    return out


EXAMPLE_QUESTIONS = [
    "Revenue last month by equipment class.",
    "Outstanding amount for one named customer.",
    "Hires that started last week.",
    "Machines with an open work order.",
    "Money received last month by payment method.",
    "Headcount by job role.",
    "Number of machines at each depot.",
    "Maintenance cost last quarter by work order type.",
]
