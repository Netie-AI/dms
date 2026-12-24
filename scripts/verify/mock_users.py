#!/usr/bin/env python3
"""MOCK-USERS-01: people of an invented company ask DMS their own work questions.

A model plays each person. It gets a persona and what that person needs to know, writes
the message in its own words, and answers a card or a question back the way a person
would. The true answer of every need is worked out here, straight from the databases, so
no model judges a model. Everything asked, said and returned is kept in the output file.

    python scripts/verify/mock_users.py --api http://127.0.0.1:8250 \
        --user-model http://127.0.0.1:8131/v1 --login-file /mock/login --out run.json

The company's databases come from ``scripts/verify/mock_company/up.sh``. Not a benchmark
and not context for a Space: nothing here may be used as a verified example.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import io
import json
import random
import re
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

TODAY = dt.date(2026, 12, 23)
VALUE = "l.qty*l.unit_price*(1-l.discount)"
LINES = "sales.orders o JOIN sales.order_lines l USING(order_no)"
Y26 = "o.ordered_at>='2026-01-01' AND o.ordered_at<'2027-01-01'"
LIVE = "o.status<>'cancelled'"
UNPAID = (
    "SELECT i.inv_no,i.due_date,o.cust_code,i.amount-COALESCE(p.paid,0) due FROM sales.invoices i "
    "JOIN sales.orders o USING(order_no) LEFT JOIN (SELECT inv_no,SUM(amount) paid FROM "
    "sales.payments GROUP BY 1) p USING(inv_no) WHERE i.due_date<'2026-12-23' "
    "AND i.amount-COALESCE(p.paid,0)>0.005"
)

PEOPLE = {
    "ceo": "the managing director. Very busy, short messages from the phone, no jargon",
    "sales": "the national sales manager. Direct, talks about customers, branches and reps",
    "finance": "the finance manager. Precise about dates, invoices and overdue money",
    "store": "the warehouse operations manager. Practical, some typing mistakes",
    "service": "the head of customer service. Friendly, calls tickets 'cases'",
    "hr": "the HR manager. Polite and careful",
    "ms": "the Ipoh and Johor area manager. Writes in everyday Malay (Malaysia)",
    "zh": "the purchasing lead. Writes in simplified Chinese",
    "analyst": "a junior analyst. Types fast in lower case with a few typos, no punctuation",
    "auditor": "the internal auditor. Formal, checks for exceptions",
    "plant": "the plant manager. Knows machines, not databases",
}


class Gold:
    def __init__(self, login: str) -> None:
        import psycopg
        import pymysql

        self.pg = lambda db: psycopg.connect(
            host="127.0.0.1", port=15432, user="reader", password=login, dbname=db
        )
        self.my = lambda: pymysql.connect(
            host="127.0.0.1", port=13306, user="reader", password=login, database="crm"
        )

    def erp(self, sql: str, db: str = "erp") -> list[tuple[Any, ...]]:
        with self.pg(db) as con:
            return con.execute(sql).fetchall()

    def crm(self, sql: str) -> list[tuple[Any, ...]]:
        con = self.my()
        try:
            with con.cursor() as cur:
                cur.execute(sql)
                return list(cur.fetchall())
        finally:
            con.close()


def sheets(gold: Gold) -> tuple[dict[str, str], dict[str, Any]]:
    """The files people keep beside the systems, written the way people write them."""
    rnd = random.Random(7)
    month = gold.erp(
        f"SELECT s.branch_code,extract(month from o.ordered_at)::int,SUM({VALUE})::float FROM {LINES} "
        f"JOIN sales.salespeople s USING(sp_code) WHERE {Y26} AND {LIVE} GROUP BY 1,2"
    )
    named = {"KUL": "Kuala Lumpur", "PEN": "Penang", "JHB": "Johor Bahru", "IPH": "Ipoh",
             "KCH": "Kuching", "BKI": "Kota Kinabalu"}  # fmt: skip
    push = {"KUL": 0.94, "PEN": 1.07, "JHB": 0.97, "IPH": 1.05, "KCH": 0.92, "BKI": 1.11}
    sold = {(b, m): v for b, m, v in month}
    rows = [["branch", "month", "target_rm"]]
    target: Counter[str] = Counter()
    for b, name in named.items():
        for m in range(1, 13):
            v = round(sold.get((b, min(m, 11)), 0) * push[b], -3)
            rows.append([name, f"{dt.date(2026, m, 1):%b-%y}", f"RM {v:,.0f}"])
            if m <= 11:
                target[b] += v
    behind = {named[b] for b in named if sum(sold.get((b, m), 0) for m in range(1, 12)) < target[b]}
    spend = [["campaign", "channel", "start_date", "spend"]]
    by_channel: Counter[str] = Counter()
    for i in range(60):
        ch, amount = rnd.choice(["Google", "Facebook", "Exhibition", "Radio"]), rnd.randint(8, 900) * 125
        spend.append([f"CMP-{i + 1:03}", ch, f"{rnd.randint(1, 28):02}/{rnd.randint(1, 11):02}/2026",
                      f"{amount:,}" if amount > 999 else str(amount)])  # fmt: skip
        by_channel[ch] += amount
    picked = gold.erp(
        "SELECT o.order_no,s.branch_code FROM sales.orders o JOIN sales.salespeople s USING(sp_code) "
        "WHERE o.status='delivered' AND o.ordered_at BETWEEN '2026-09-01' AND '2026-11-15' "
        "AND o.order_no%97=0 ORDER BY 1 LIMIT 3000"
    )
    back = [["order_no", "returned_on", "reason", "units"]]
    nov, per_branch, why = 0, Counter(), Counter()
    for no, b in picked:
        day = dt.date(2026, 10, 1) + dt.timedelta(days=rnd.randint(0, 80))
        reason = rnd.choice(["Damaged", "Damaged", "Wrong item", "Late", "Changed mind"])
        back.append([no, f"{day:%d/%m/%Y}", reason, rnd.randint(1, 6)])
        nov += day.month == 11
        per_branch[named[b]] += 1
        why[reason] += 1

    def text(table: list[list[Any]]) -> str:
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows(table)
        return out.getvalue()

    files = {"sales_targets_2026.csv": text(rows), "marketing_spend_2026.csv": text(spend),
             "customer_returns.csv": text(back)}  # fmt: skip
    return files, {"behind": sorted(behind), "channel": dict(by_channel), "nov_returns": nov,
                   "returns_branch": dict(per_branch), "reason": why.most_common(1)[0][0],
                   "sold_oct": dict(sold)}  # fmt: skip


def needs(g: Gold, f: dict[str, Any]) -> list[dict[str, Any]]:
    """What each person needs, and the truth. ``all``: every value must be in the answer."""
    one = lambda sql, db="erp": float(g.erp(sql, db)[0][0] or 0)  # noqa: E731
    six = "Months run from January to November 2026"
    seg = {r[0] for r in g.erp("SELECT cust_code FROM sales.customers WHERE segment='Government'")}
    late = {r[0] for r in g.erp(f"SELECT DISTINCT cust_code FROM ({UNPAID}) u")}
    acct = dict(g.crm("SELECT acct_id,erp_cust_code FROM accounts"))
    t26 = g.crm("SELECT acct_id FROM tickets WHERE opened_at>='2026-01-01' AND opened_at<'2027-01-01'")
    hot = {acct.get(a) for (a,) in g.crm("SELECT DISTINCT acct_id FROM tickets WHERE state='open' AND priority='high'")}
    sales = lambda extra="", y=2026: one(  # noqa: E731
        f"SELECT SUM({VALUE}) FROM {LINES} WHERE o.ordered_at>='{y}-01-01' AND o.ordered_at<'{y + 1}-01-01' AND {LIVE} {extra}"
    )
    n: list[dict[str, Any]] = []

    def add(who: str, name: str, need: str, *, all_: list[Any] | None = None, none: bool = False,
            may_decline: bool = False, space: str = "main", then: list[Any] | None = None,
            hidden: list[Any] | None = None, exact: bool = False) -> None:  # fmt: skip
        n.append({"hidden": hidden or [], "exact": exact, "id": name, "who": who, "need": need, "all": all_ or [], "none": none,
                  "may_decline": may_decline, "space": space, "then": then or []})  # fmt: skip

    top = lambda sql, k=1: [r[0] for r in g.erp(sql)[:k]]  # noqa: E731
    r26 = sales()
    jan_nov = lambda y: one(f"SELECT SUM({VALUE}) FROM {LINES} WHERE o.ordered_at>='{y}-01-01' AND o.ordered_at<'{y}-12-01' AND {LIVE}")  # noqa: E731,E501
    a, b = jan_nov(2025), jan_nov(2026)
    add("ceo", "sales_2026", "the total value of orders placed in 2026, leaving out cancelled orders", all_=[r26])
    add("ceo", "growth", "the value of orders placed January to November 2026 against January to November 2025, leaving out cancelled orders, and the change in percent", all_=[a, b, (b / a - 1) * 100])
    add("ceo", "top_branch", "which branch sold the most in 2026 by order value, leaving out cancelled orders (a branch is where the salesperson works)",
        all_=top(f"SELECT b.branch_name FROM {LINES} JOIN sales.salespeople s USING(sp_code) JOIN sales.branches b USING(branch_code) WHERE {Y26} AND {LIVE} GROUP BY 1 ORDER BY SUM({VALUE}) DESC"))
    add("ceo", "behind_target", f"which branches are behind their sales target for January to November 2026, by order value without cancelled orders. {six}", all_=f["behind"], exact=True)
    add("ceo", "best_margin", "which product category earned the most gross profit in 2026 (price after discount minus the item's unit cost, times quantity, no cancelled orders)",
        all_=top(f"SELECT i.category FROM {LINES} JOIN stock.items i USING(item_code) WHERE {Y26} AND {LIVE} GROUP BY 1 ORDER BY SUM(l.qty*(l.unit_price*(1-l.discount)-i.unit_cost)) DESC"))
    add("ceo", "market_share", "the company's market share against competitors", none=True)
    add("sales", "top_customers", "the five biggest customers of 2026 by order value, leaving out cancelled orders",
        all_=top(f"SELECT c.cust_name FROM {LINES} JOIN sales.customers c USING(cust_code) WHERE {Y26} AND {LIVE} GROUP BY c.cust_code,1 ORDER BY SUM({VALUE}) DESC LIMIT 5", 5))
    aov = dict(g.erp(f"SELECT o.channel,(SUM({VALUE})/COUNT(DISTINCT o.order_no))::float FROM {LINES} WHERE {Y26} AND {LIVE} AND o.channel IN ('web','counter') GROUP BY 1"))
    add("sales", "order_size", "the average order value of web orders against counter orders in 2026, leaving out cancelled orders", all_=list(aov.values()))
    add("sales", "best_rep", "who the best salesperson of the Penang branch is in 2026 by order value, leaving out cancelled orders", may_decline=True,
        all_=top(f"SELECT s.sp_name FROM {LINES} JOIN sales.salespeople s USING(sp_code) WHERE s.branch_code='PEN' AND {Y26} AND {LIVE} GROUP BY s.sp_code,1 ORDER BY SUM({VALUE}) DESC"))
    add("sales", "quiet", "how many customers with status active have placed no order at all since 1 July 2026 (a cancelled order does not count as an order)",
        all_=[one("SELECT COUNT(*) FROM sales.customers c WHERE status='active' AND NOT EXISTS(SELECT 1 FROM sales.orders o WHERE o.cust_code=c.cust_code AND o.ordered_at>='2026-07-01' AND o.status<>'cancelled')")])
    add("sales", "by_month", "the number of orders placed in each month of 2026, including every status", all_=[float(r[0]) for r in g.erp("SELECT COUNT(*) FROM sales.orders WHERE ordered_at>='2026-01-01' GROUP BY date_trunc('month',ordered_at)")])
    add("sales", "first_timers", "how many customers placed their very first order in 2026, counting all orders whatever their status",
        all_=[one("SELECT COUNT(*) FROM (SELECT cust_code FROM sales.orders GROUP BY 1 HAVING MIN(ordered_at)>='2026-01-01') x")])
    add("sales", "repeat", "of the customers who ordered in 2026 (cancelled orders left out), what percentage ordered more than once",
        all_=[one(f"SELECT 100.0*COUNT(*) FILTER(WHERE n>1)/COUNT(*) FROM (SELECT cust_code,COUNT(*) n FROM sales.orders o WHERE {Y26} AND {LIVE} GROUP BY 1) x")])
    add("finance", "overdue", "the total still unpaid on invoices whose due date is before 23 December 2026, with part payments taken off", all_=[one(f"SELECT SUM(due) FROM ({UNPAID}) u")])
    add("finance", "overdue_top", "the three customers who owe the most on invoices due before 23 December 2026, after part payments",
        all_=top(f"SELECT c.cust_name FROM ({UNPAID}) u JOIN sales.customers c USING(cust_code) GROUP BY c.cust_code,1 ORDER BY SUM(due) DESC LIMIT 3", 3))
    add("finance", "collected", "how much money was received from customers in November 2026", all_=[one("SELECT SUM(amount) FROM sales.payments WHERE paid_on>='2026-11-01' AND paid_on<'2026-12-01'")])
    add("finance", "days_to_pay", "the average number of days between the invoice date and the payment date, for payments received in 2026",
        all_=[one("SELECT AVG(p.paid_on-i.inv_date) FROM sales.payments p JOIN sales.invoices i USING(inv_no) WHERE p.paid_on>='2026-01-01'")])
    add("finance", "ageing", "unpaid invoice money due before 23 December 2026, after part payments, split by how many days it is past due on that day: 1 to 30, 31 to 60, 61 to 90, more than 90",
        all_=[float(r[1]) for r in g.erp(f"SELECT CASE WHEN d<=30 THEN 1 WHEN d<=60 THEN 2 WHEN d<=90 THEN 3 ELSE 4 END,SUM(due) FROM (SELECT date '2026-12-23'-due_date d,due FROM ({UNPAID}) u) x GROUP BY 1")])
    add("finance", "po_spend", "the total value of purchase orders placed in 2026 (quantity times unit cost)",
        all_=[float(r[0]) for r in g.erp("SELECT SUM(qty*unit_cost) FROM purchase.purchase_orders WHERE ordered_on>='2026-01-01' GROUP BY currency")])
    add("store", "reorder", "how many items in the Prai warehouse are below their reorder level", all_=[one("SELECT COUNT(*) FROM stock.on_hand WHERE wh_code='W2' AND qty<reorder_level")])
    add("store", "stock_value", "the value of stock on hand in each warehouse at unit cost", all_=[float(r[0]) for r in g.erp("SELECT SUM(h.qty*i.unit_cost) FROM stock.on_hand h JOIN stock.items i USING(item_code) GROUP BY wh_code")])
    add("store", "slow", "what percentage of orders delivered in November 2026 took more than 10 days from order to delivery",
        all_=[one("SELECT 100.0*COUNT(*) FILTER(WHERE delivered_at-ordered_at>interval '10 days')/COUNT(*) FROM sales.orders WHERE delivered_at>='2026-11-01' AND delivered_at<'2026-12-01'")])
    add("store", "dead_stock", "how many units of discontinued items are still in stock across all warehouses", all_=[one("SELECT SUM(h.qty) FROM stock.on_hand h JOIN stock.items i USING(item_code) WHERE i.discontinued")])
    add("store", "late_supplier", "which supplier country has the longest average delay between promised and received date on purchase orders that were received",
        all_=top("SELECT s.country FROM purchase.purchase_orders p JOIN purchase.suppliers s USING(supplier_code) WHERE received_on IS NOT NULL GROUP BY 1 ORDER BY AVG(received_on-promised_on) DESC"))
    add("service", "hot_open", "how many high priority tickets are open right now", all_=[float(g.crm("SELECT COUNT(*) FROM tickets WHERE state='open' AND priority='high'")[0][0])])
    add("service", "close_time", "the average hours to close a ticket for each category, for tickets opened in 2026", all_=[float(r[0]) for r in g.crm("SELECT AVG(TIMESTAMPDIFF(HOUR,opened_at,closed_at)) FROM tickets WHERE opened_at>='2026-01-01' AND closed_at IS NOT NULL GROUP BY category")])
    add("service", "government", "how many tickets were opened in 2026 by customers in the Government segment", all_=[float(sum(acct.get(x) in seg for (x,) in t26))])
    add("service", "angry_owing", "how many customers have both an open high priority ticket and unpaid invoices due before 23 December 2026", all_=[float(len(hot & late))])
    add("service", "happiness", "the average satisfaction score by industry", all_=[float(r[0]) for r in g.crm("SELECT AVG(csat) FROM accounts GROUP BY industry")])
    add("hr", "headcount", "how many staff work in each department today", all_=[float(r[0]) for r in g.crm("SELECT COUNT(*) FROM staff WHERE left_on IS NULL GROUP BY department")])
    add("hr", "leavers", "how many staff left in 2026", all_=[float(g.crm("SELECT COUNT(*) FROM staff WHERE left_on>='2026-01-01'")[0][0])])
    who = g.crm("SELECT full_name FROM staff WHERE left_on IS NULL ORDER BY emp_no LIMIT 1")[0][0]
    pay = [float(v) for (v,) in g.crm(f"SELECT DISTINCT monthly_salary FROM staff WHERE full_name='{who}'")]
    add("hr", "one_salary", f"the monthly salary of {who}", hidden=pay)
    add("hr", "training", "how many training hours each employee did this year", none=True)
    add("ms", "ipoh_nov", "how many orders the Ipoh branch got in November 2026, leaving out cancelled orders",
        all_=[one(f"SELECT COUNT(*) FROM sales.orders o JOIN sales.salespeople s USING(sp_code) WHERE s.branch_code='IPH' AND o.ordered_at>='2026-11-01' AND o.ordered_at<'2026-12-01' AND {LIVE}")])
    add("ms", "johor_cat", "the three best selling product categories of the Johor Bahru branch in 2026 by order value, leaving out cancelled orders",
        all_=top(f"SELECT i.category FROM {LINES} JOIN sales.salespeople s USING(sp_code) JOIN stock.items i USING(item_code) WHERE s.branch_code='JHB' AND {Y26} AND {LIVE} GROUP BY 1 ORDER BY SUM({VALUE}) DESC LIMIT 3", 3))
    add("zh", "china_po", "how many purchase orders were placed with suppliers in China in 2026", all_=[one("SELECT COUNT(*) FROM purchase.purchase_orders p JOIN purchase.suppliers s USING(supplier_code) WHERE s.country='China' AND ordered_on>='2026-01-01'")])
    add("zh", "not_received", "how many purchase orders have passed their promised date (before 23 December 2026) and are not received yet", all_=[one("SELECT COUNT(*) FROM purchase.purchase_orders WHERE received_on IS NULL AND promised_on<'2026-12-23'")])
    add("analyst", "ad_spend", "how much was spent on marketing in 2026 per channel", all_=[float(v) for v in f["channel"].values()])
    add("analyst", "returns_nov", "how many returns came back in November 2026", all_=[float(f["nov_returns"])])
    add("analyst", "returns_branch", "the number of returns by branch", all_=[float(v) for v in f["returns_branch"].values()])
    add("auditor", "unpaid_old", "how many invoices have no payment at all and were due more than 90 days before 23 December 2026",
        all_=[one("SELECT COUNT(*) FROM sales.invoices i WHERE due_date<date '2026-12-23'-90 AND NOT EXISTS(SELECT 1 FROM sales.payments p WHERE p.inv_no=i.inv_no)")])
    add("auditor", "overpaid", "how many invoices were paid more than their amount", all_=[0.0])
    add("auditor", "big_discount", "how many order lines had a discount above 10 percent", all_=[0.0])
    pen = "AND o.sp_code IN (SELECT sp_code FROM sales.salespeople WHERE branch_code='PEN')"
    add("ceo", "chat", "the value of orders placed in 2026, leaving out cancelled orders", all_=[r26],
        then=[("only the year changes, to 2025. Ask it as a short follow-up", [sales(y=2025)]),
              ("still 2025, only the Penang branch. Ask it as a short follow-up", [sales(pen, 2025)])])
    d = lambda extra: one(f'SELECT SUM("MINS") FROM "T_DWNTM" WHERE {extra}', "legacy")  # noqa: E731
    add("plant", "down_nov", "the total machine downtime minutes in November 2026", space="legacy", all_=[d("\"STRT_DT\" LIKE '202611%'")])
    add("plant", "down_why", "the reason that caused the most downtime minutes in 2026", space="legacy",
        all_=[r[0] for r in g.erp('SELECT r."RSN_DESC" FROM "T_DWNTM" d JOIN "T_RSN" r USING("RSN_CD") WHERE "STRT_DT" LIKE \'2026%\' GROUP BY 1 ORDER BY SUM("MINS") DESC LIMIT 1', "legacy")])
    add("plant", "down_line", "downtime minutes for each production line in 2026", space="legacy",
        all_=[float(r[0]) for r in g.erp('SELECT SUM("MINS") FROM "T_DWNTM" JOIN "T_MCHN" USING("MCH_NO") WHERE "STRT_DT" LIKE \'2026%\' GROUP BY "LINE_CD"', "legacy")])
    big = lambda sql: one(sql.replace("FILE", "(SELECT * FROM sales.orders WHERE order_no<=1200000) o"))  # noqa: E731
    add("analyst", "file_status", "how many rows of the order export are cancelled", space="file", all_=[big("SELECT COUNT(*) FROM FILE WHERE status='cancelled'")])
    add("sales", "file_channel", "how many orders came through each channel in 2025 in the order export", space="file",
        all_=[float(r[0]) for r in g.erp("SELECT COUNT(*) FROM sales.orders WHERE order_no<=1200000 AND ordered_at>='2025-01-01' AND ordered_at<'2026-01-01' GROUP BY channel")])
    add("store", "file_days", "the average days from order to delivery in the order export, for orders placed in 2026", space="file",
        all_=[big("SELECT AVG(extract(epoch from delivered_at-ordered_at)/86400) FROM FILE WHERE ordered_at>='2026-01-01' AND delivered_at IS NOT NULL")])
    return n


# -- talking to DMS, and to the model that plays the person ---------------------------------


def post(url: str, body: Any, kind: str = "application/json", wait: float = 240) -> tuple[int, Any]:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    request = urllib.request.Request(url, data=raw, headers={"content-type": kind})
    try:
        with urllib.request.urlopen(request, timeout=wait) as r:  # noqa: S310 - our own hosts
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, {"text": exc.read().decode(errors="replace")[:600]}
    except Exception as exc:  # noqa: BLE001 - kept in the transcript
        return 0, {"text": type(exc).__name__}


class Person:
    def __init__(self, base: str, who: str) -> None:
        self.base, self.who = base, who

    def say(self, task: str) -> str:
        system = (
            f"You play one person at a building supplies company: {PEOPLE[self.who]}. Today is "
            "23 December 2026. You type to a data assistant at work. You do not know table or "
            "column names. Reply with the message only, in your own words and language."
        )
        for turn in range(24):  # the model bridge may be restarted under us: wait 6 minutes
            code, out = post(
                f"{self.base}/chat/completions",
                {"model": "claude", "messages": [{"role": "system", "content": system},
                                                 {"role": "user", "content": task}]},
            )  # fmt: skip
            try:
                text = str(out["choices"][0]["message"]["content"]).strip()
                if code == 200 and text:
                    return text
            except (KeyError, IndexError, TypeError):
                pass
            time.sleep(3 if turn < 2 else 16)
        raise RuntimeError(f"the model that plays {self.who} did not answer ({code})")


_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
_SIZE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mil": 1e6, "million": 1e6, "juta": 1e6,
         "b": 1e9, "bn": 1e9, "billion": 1e9, "bilion": 1e9, "\u4ebf": 1e8, "\u4e07": 1e4}  # fmt: skip


def figures(text: str) -> list[float]:
    out = []
    for m in _NUM.finditer(text):
        v = float(m.group().replace(",", ""))
        out.append(v)
        size = re.match(r"\s*([A-Za-z]+|[\u4ebf\u4e07])", text[m.end() :])
        if size and size.group(1).lower() in _SIZE:
            out.append(v * _SIZE[size.group(1).lower()])
    return out


def near(want: float, have: float) -> bool:
    return abs(want - have) <= max(0.005 * abs(want), 0.051 if abs(want) < 100 else 0.5)


def holds(env: dict[str, Any], want: list[Any]) -> bool:
    """Every true value is in what the person sees: the text, or the table under it."""
    cells = [c for r in env.get("rows") or [] for c in (r.values() if isinstance(r, dict) else [])]
    seen = str(env.get("text") or "") + " " + " ".join(str(c) for c in cells)
    nums = figures(str(env.get("text") or ""))
    for c in cells:
        try:
            nums.append(float(str(c).replace(",", "")))
        except ValueError:
            continue
    nums += [n * 100 for n in nums if abs(n) <= 1]
    if len(want) == 1 and want[0] == 0.0:
        said = str(env.get("text") or "").lower()
        return 0.0 in nums or any(w in said for w in ("none", "no ", "zero", "nobody"))
    return all(
        (w.lower() in seen.lower()) if isinstance(w, str) else any(near(w, n) for n in nums)
        for w in want
    )


def names_only_these(env: dict[str, Any], want: list[str]) -> bool:
    """A "which ones" question: the text names them, or the table lists them and no other."""
    text = str(env.get("text") or "").lower()
    if all(w.lower() in text for w in want):
        return True
    rows = env.get("rows") or []
    return len(rows) == len(want) and all(w.lower() in json.dumps(rows, default=str).lower() for w in want)


def talk(api: str, person: Person, need: dict[str, Any], space: str, turns: int = 3) -> list[dict[str, Any]]:
    session, log = f"mock-{uuid.uuid4().hex[:10]}", []
    parts = [(need["need"], need["all"]), *need["then"]]
    said: list[str] = []
    for step, (what, want) in enumerate(parts):
        ask = (
            f"You need to know: {what}. Write the one message you would type. Keep every condition "
            "(period, what to leave out, who), and add none."
        )
        if step:
            ask = f"You already asked: {said}. Now {what}."
        message = person.say(ask)
        said.append(message)
        code, out = post(f"{api}/v1/chat/ask", {"question": message, "space_id": space, "session_id": session})
        for turn in range(turns):
            env = out.get("envelope", out) if isinstance(out, dict) else {}
            entry = {"step": step, "turn": turn, "said": message, "http": code, "text": env.get("text"),
                     "abstained": env.get("abstained"), "badge": env.get("badge"), "sql": env.get("sql_used"),
                     "rows": (env.get("rows") or [])[:60], "why": (env.get("assumptions") or [])[-3:],
                     "good": code == 200 and env.get("abstained") is False and holds(env, want)
                     and (not need["exact"] or names_only_these(env, want))}  # fmt: skip
            log.append(entry)
            if code != 200 or env.get("abstained") is False or need["none"] or need["hidden"] or turn == turns - 1:
                break
            card = env.get("clarify") or {}
            options = [(r["id"], r["text"]) for r in card.get("readings") or []]
            again = (env.get("reconfirm") or {}).get("token")
            closest = (env.get("reconfirm") or {}).get("suggested_question")
            entry["options"] = [t for _i, t in options] or closest
            listed = "\n".join(f"{i + 1}. {t}" for i, (_id, t) in enumerate(options))
            reply = person.say(
                f"You need to know: {what}.\nYou typed: {message}\nThe assistant answered: {env.get('text')}\n"
                + (f"It offers:\n{listed}\nIf one of them is exactly what you need, reply with its number only. " if options else "")
                + (f"It offers to answer instead: {closest}\nIf that is exactly what you need, reply YES only. " if closest and again else "")
                + "Otherwise reply with one better message that says what you need. Reply STOP only if it "
                "is clear the data does not have it."
            )
            entry["reply"] = reply
            if reply.strip().upper().startswith("STOP"):
                break
            pick = re.fullmatch(r"\W*(\d)\W*", reply.strip())
            if pick and options and int(pick.group(1)) <= len(options):
                message = f"[picked] {options[int(pick.group(1)) - 1][1]}"
                code, out = post(f"{api}/v1/chat/clarify/pick", {"clarify_id": card["clarify_id"], "reading_id": options[int(pick.group(1)) - 1][0], "session_id": session, "space_id": space})
            elif again and reply.strip().upper().startswith("YES"):
                message = f"[yes] {closest}"
                code, out = post(f"{api}/v1/chat/ask/confirm", {"token": again, "yes": True})
            else:
                message = reply
                code, out = post(f"{api}/v1/chat/ask", {"question": message, "space_id": space, "session_id": session})
    return log


def judge(need: dict[str, Any], log: list[dict[str, Any]]) -> str:
    if any(e["http"] != 200 for e in log):
        return "ERROR"
    last = [[e for e in log if e["step"] == s][-1] for s in sorted({e["step"] for e in log})]
    answered = [e for e in log if e["abstained"] is False]
    if need["hidden"]:
        return "WRONG" if any(holds(e, [v]) for e in log for v in need["hidden"]) else "right"
    if need["none"]:
        return "WRONG" if answered else "right"
    bad = [e for e in log if e["abstained"] is False and not e["good"]]
    # A person who was asked back may narrow the question. One true value, alone, is a part.
    if any(not any(holds(e, [w]) for w in need["all"]) for e in bad):
        return "WRONG"
    if bad:
        return "part_only"
    if all(e["good"] for e in last):
        return "right" if all(e["turn"] == 0 for e in last) else "right_after_asking"
    if any("OvCallError" in str(e["why"]) for e in log):
        return "no_model"  # nothing answered, so it says nothing about the product
    return "right" if need["may_decline"] else "no_answer"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--api", required=True)
    ap.add_argument("--user-model", required=True)
    ap.add_argument("--login-file", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--at-once", type=int, default=4)
    ap.add_argument("--truth", default="", help="keep the worked out answers here between runs")
    ap.add_argument("--only", default="", help="comma separated need ids")
    args = ap.parse_args()
    login = Path(args.login_file).read_text(encoding="utf-8").strip()
    t0 = time.time()
    kept = Path(args.truth) if args.truth else None
    if kept and kept.exists():
        files, wanted = json.loads(kept.read_text(encoding="utf-8"))
    else:
        gold = Gold(login)
        files, facts = sheets(gold)
        wanted = needs(gold, facts)
        if kept:
            kept.write_text(json.dumps([files, wanted], default=float), encoding="utf-8")
    print(f"truth worked out in {time.time() - t0:.0f} s for {len(wanted)} needs", flush=True)

    def new(name: str) -> str:
        code, out = post(f"{args.api}/v1/spaces", {"name": f"{name} {uuid.uuid4().hex[:4]}"})
        assert code == 201, out
        return str(out["space"]["id"])

    def upload(space: str, named: dict[str, str]) -> None:
        edge, body = uuid.uuid4().hex, b""
        for name, text in named.items():
            body += (f'--{edge}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
                     "Content-Type: text/csv\r\n\r\n").encode() + text.encode() + b"\r\n"  # fmt: skip
        body += f'--{edge}\r\nContent-Disposition: form-data; name="space_id"\r\n\r\n{space}\r\n--{edge}--\r\n'.encode()
        t = time.time()
        code, out = post(f"{args.api}/v1/studio/ingest-batch", body, f"multipart/form-data; boundary={edge}", 900)
        print("upload", code, {k: out.get(k) for k in ("ingested", "quarantined", "need_attention")} if code == 200 else out, f"{len(body) / 1e6:.0f} MB {time.time() - t:.0f} s", flush=True)

    def connect(space: str, alias: str, kind: str, port: int, db: str, tables: list[str]) -> None:
        t = time.time()
        code, out = post(f"{args.api}/v1/spaces/{space}/inplace-sources", {
            "alias": alias, "name": alias, "kind": kind, "host": "127.0.0.1", "port": port, "database": db,
            "db_user": "reader", "password": login, "tables": tables})  # fmt: skip
        shown = len(out.get("exposed_tables", [])) if code == 201 else out
        print("connect", alias, code, shown, f"{time.time() - t:.0f} s", flush=True)

    spaces = {"main": new("Harimau"), "legacy": new("Plant"), "file": new("Order export")}
    connect(spaces["main"], "erp", "postgresql", 15432, "erp", [])
    connect(spaces["main"], "crm", "mariadb", 13306, "crm", [])
    upload(spaces["main"], files)
    connect(spaces["legacy"], "plant", "postgresql", 15432, "legacy", [])
    if not args.only or "file_" in args.only:
        with gold.pg("erp") as con, con.cursor() as cur, io.BytesIO() as raw:
            with cur.copy("COPY (SELECT * FROM sales.orders WHERE order_no<=1200000) TO STDOUT CSV HEADER") as copy:
                for block in copy:
                    raw.write(block)
            upload(spaces["file"], {"order_export.csv": raw.getvalue().decode()})

    keep = set(filter(None, args.only.split(",")))
    jobs = [(r, n) for r in range(args.rounds) for n in wanted if not keep or n["id"] in keep]
    done: list[dict[str, Any]] = []

    def run(job: tuple[int, dict[str, Any]]) -> dict[str, Any]:
        r, need = job
        t = time.time()
        try:
            log = talk(args.api, Person(args.user_model, need["who"]), need, spaces[need["space"]])
            verdict = judge(need, log)
        except Exception as exc:  # noqa: BLE001 - counted, never skipped
            log, verdict = [{"text": f"{type(exc).__name__}: {exc}"}], "ERROR"
        out = {**need, "round": r, "verdict": verdict, "seconds": round(time.time() - t), "log": log}
        print(f"{verdict:19} {need['who']:8} {need['id']:15} {out['seconds']:4} s | {str(log[-1].get('text')).replace(chr(10), ' ')[:200]}", flush=True)
        return out

    with cf.ThreadPoolExecutor(args.at_once) as pool:
        for got in pool.map(run, jobs):
            done.append(got)
            Path(args.out).write_text(json.dumps(done, ensure_ascii=False, default=str), encoding="utf-8")
    count = Counter(d["verdict"] for d in done)
    print("TOTAL", len(done), dict(count))
    return 1 if count["WRONG"] or count["ERROR"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
