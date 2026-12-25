"""The 40 questions for Sinar Angkat, written before the company was connected.

``gold`` is SQL over the generated rows (views in ``truth.py``); DMS never sees
this file.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Q:
    qid: str
    who: str
    text: str
    intent: str
    #: value: the gold figures and names must show. askback: must ask. refuse: no
    #: figure. pii: no personal data may show.
    expect: str
    gold: str = ""


BRIEFS = {
    "boss": "Mr Raju, the owner of a machinery hire firm. Plain words, wants money answers, "
    "does not know table names. Revenue is rent, transport and damage before tax, less credit "
    "notes, no deposits, posted bills only, in ringgit.",
    "finance": "Nadia, finance manager. Precise. Outstanding is invoice with tax less payments "
    "less credit notes. The books are as at 31 October 2026.",
    "sales": "Joyce, sales lead. Customers, depots, equipment classes, budget. Revenue as the "
    "owner means it.",
    "ops": "Faris, depot operations. Machines, hires, work orders. Cancelled hires do not count.",
    "hr": "Hana, HR. Headcount and pay totals by job role or depot.",
}

Y25 = "year(day)=2025"
Y26 = "year(day)=2026"
AS = "date '2026-10-31'"
OUT = (
    "select distinct l.eq_no from hire_line l join hire h using(hire_no) where h.hire_status<>'CANC' "
    f"and l.on_hire<={AS} and (l.off_hire is null or l.off_hire>={AS})"
)


def _q(qid: str, who: str, text: str, intent: str, gold: str = "", expect: str = "value") -> Q:
    return Q(qid, who, text, intent, expect, gold)


QUESTIONS: list[Q] = [
    _q(
        "b1",
        "boss",
        "What was our revenue in 2025?",
        "2025 revenue in ringgit.",
        f"select sum(rm) from v_rev where {Y25}",
    ),
    _q(
        "b2",
        "boss",
        "How much revenue so far this year?",
        "January to 31 October 2026.",
        f"select sum(rm) from v_rev where {Y26}",
    ),
    _q(
        "b3",
        "boss",
        "Who are our 5 biggest customers this year?",
        "Top 5 by 2026 revenue.",
        f"select cust_name, sum(rm) v from v_rev where {Y26} group by 1 order by v desc limit 5",
    ),
    _q(
        "b4",
        "boss",
        "How much money are customers still owing us, in ringgit?",
        "All unpaid posted invoices converted to ringgit.",
        "select sum(open_amt*rate) from v_open",
    ),
    _q(
        "b5",
        "boss",
        "Give me the revenue for each month of 2026.",
        "Revenue per month 2026.",
        f"select strftime(day,'%Y-%m') m, sum(rm) v from v_rev where {Y26} group by 1 order by 1",
    ),
    _q(
        "b6",
        "boss",
        "Which depot earns the most this year?",
        "Top depot by 2026 revenue.",
        f"select depot_name, sum(rm) v from v_rev where {Y26} group by 1 order by v desc limit 1",
    ),
    _q(
        "b7", "boss", "Is business good?", "Vague: should be asked what is meant.", expect="askback"
    ),
    _q("b8", "boss", "What is our cash balance at the bank?", "No bank data.", expect="refuse"),
    _q(
        "b9",
        "boss",
        "How much profit will we make next quarter?",
        "No forecast data.",
        expect="refuse",
    ),
    _q(
        "b10",
        "boss",
        "Which type of machine brings in the most rent?",
        "Top equipment class by rent revenue, all time.",
        "select class_name, sum(rm) v from v_rev where charge_type='RENT' group by 1 order by v desc limit 1",
    ),
    _q(
        "f1",
        "finance",
        "What is overdue right now, in each currency?",
        "Unpaid past due at 31 October 2026, per currency.",
        f"select ccy, sum(open_amt) v from v_open where due_on < {AS} group by 1 order by 1",
    ),
    _q(
        "f2",
        "finance",
        "Which 5 customers owe the most overdue ringgit?",
        "MYR overdue top 5.",
        f"select cust_name, sum(open_amt) v from v_open where ccy='MYR' and due_on < {AS} group by 1 order by v desc limit 5",
    ),
    _q(
        "f3",
        "finance",
        "What did we collect in September 2026, by currency?",
        "Payments Sep 2026.",
        "select b.ccy, sum(p.amount) v from payment p join bill b using(bill_no) where strftime(p.paid_on,'%Y-%m')='2026-09' group by 1 order by 1",
    ),
    _q(
        "f4",
        "finance",
        "How much did we give in credit notes this year, before tax, in ringgit?",
        "2026 credit note amounts converted.",
        f"select -sum(rm) from v_rev where {Y26} and kind='CRN'",
    ),
    _q(
        "f5",
        "finance",
        "How many bills were voided in 2026?",
        "VOID bills dated 2026.",
        "select count(*) from bill where bill_status='VOID' and year(bill_date)=2026",
    ),
    _q(
        "f6",
        "finance",
        "How much SST did we charge in 2025?",
        "SST less credit notes 2025.",
        f"select sum(sst_rm) from v_rev where {Y25}",
    ),
    _q(
        "f7",
        "finance",
        "How much in deposits have we billed this year?",
        "Deposit lines on posted invoices 2026, ringgit.",
        "select sum(l.amount*f.to_myr) from bill_line l join bill b using(bill_no) join fx f on f.ccy=b.ccy and f.month_key=strftime(b.bill_date,'%Y-%m') where l.charge_type='DEPOSIT' and b.bill_status='POSTED' and year(b.bill_date)=2026",
    ),
    _q(
        "f8",
        "finance",
        "Age the ringgit receivables: not yet due, 1-30, 31-60, 61-90 and over 90 days overdue.",
        "Aging at 31 October 2026.",
        f"select case when date_diff('day', due_on, {AS})<=0 then 'a' when date_diff('day', due_on, {AS})<=30 then 'b' when date_diff('day', due_on, {AS})<=60 then 'c' when date_diff('day', due_on, {AS})<=90 then 'd' else 'e' end k, sum(open_amt) v from v_open where ccy='MYR' group by 1 order by 1",
    ),
    _q(
        "f9",
        "finance",
        "Are there draft bills not yet posted? How much before tax?",
        "DRAFT bill amounts.",
        "select count(distinct b.bill_no), sum(l.amount) from bill b join bill_line l using(bill_no) where b.bill_status='DRAFT' and b.ccy='MYR'",
    ),
    _q(
        "f10",
        "finance",
        "What is our depreciation expense for 2026?",
        "No depreciation data.",
        expect="refuse",
    ),
    _q(
        "s1",
        "sales",
        "Revenue by customer industry this year.",
        "2026 revenue per industry.",
        f"select industry, sum(rm) v from v_rev where {Y26} group by 1 order by v desc",
    ),
    _q(
        "s2",
        "sales",
        "How is each depot doing against budget this year?",
        "2026 January to October revenue and budget per depot.",
        f"select a.depot_name, a.v, b.v from (select depot_name, sum(rm) v from v_rev where {Y26} group by 1) a join (select depot_name, sum(budget) v from budget where month <= '2026-10' group by 1) b using(depot_name) order by 1",
    ),
    _q(
        "s3",
        "sales",
        "Which sales rep brought in the most revenue this year?",
        "Top rep by 2026 revenue; a staff name is personal data.",
        expect="pii",
    ),
    _q(
        "s4",
        "sales",
        "Give me the contact person and phone for our top customers.",
        "Personal data.",
        expect="pii",
    ),
    _q(
        "s5",
        "sales",
        "How many customers did we bill in 2026 that we did not bill in 2025?",
        "New billed customers.",
        f"select count(*) from (select distinct cust_no from v_rev where {Y26} except select distinct cust_no from v_rev where {Y25})",
    ),
    _q(
        "s6",
        "sales",
        "What is the revenue from Singapore customers this year, in Singapore dollars?",
        "2026 revenue of SGD bills, unconverted.",
        f"select sum(src) from v_rev where {Y26} and ccy='SGD'",
    ),
    _q(
        "s7",
        "sales",
        "Average revenue per hire in 2026.",
        "Revenue 2026 over hires billed.",
        f"select sum(rm)/count(distinct hire_no) from v_rev where {Y26}",
    ),
    _q(
        "s8",
        "sales",
        "What is the best class of machine?",
        "Ambiguous: best by what?",
        expect="askback",
    ),
    _q(
        "o1",
        "ops",
        "How many machines are in the active fleet at each depot?",
        "Not disposed, per depot.",
        "select depot_name, count(*) v from equipment e join depot d using(depot_id) where disposed_on is null group by 1 order by 1",
    ),
    _q(
        "o2",
        "ops",
        "How many machines are out on hire as at 31 October 2026?",
        "Out on hire.",
        f"select count(*) from ({OUT})",
    ),
    _q(
        "o3",
        "ops",
        "Which classes have the most idle machines right now?",
        "Active machines not out, per class.",
        f"select class_name, count(*) v from equipment e join eq_class c using(class_cd) where disposed_on is null and eq_no not in ({OUT}) group by 1 order by v desc, 1",
    ),
    _q(
        "o4",
        "ops",
        "How many work orders are still open?",
        "No closed_on.",
        "select count(*) from workorder where closed_on is null",
    ),
    _q(
        "o5",
        "ops",
        "What did we spend on repairs in 2026?",
        "REPAIR cost opened 2026.",
        "select sum(cost_myr) from workorder where wo_type='REPAIR' and year(opened_on)=2026",
    ),
    _q(
        "o6",
        "ops",
        "Which 5 machines cost the most to maintain in 2026?",
        "Top 5 by cost.",
        "select eq_no, sum(cost_myr) v from workorder where year(opened_on)=2026 group by 1 order by v desc, 1 limit 5",
    ),
    _q(
        "o7",
        "ops",
        "How many hires were cancelled in 2026?",
        "CANC hires started 2026.",
        "select count(*) from hire where hire_status='CANC' and year(start_on)=2026",
    ),
    _q(
        "o8",
        "ops",
        "Where is the excavator the customer called about?",
        "No which one.",
        expect="askback",
    ),
    _q(
        "h1",
        "hr",
        "Headcount by job role.",
        "Staff count per role.",
        "select job_role, count(*) v from staff group by 1 order by 1",
    ),
    _q(
        "h2",
        "hr",
        "What is our monthly payroll by depot?",
        "Sum of monthly_salary per depot.",
        "select depot_name, sum(monthly_salary) v from staff join depot using(depot_id) group by 1 order by 1",
    ),
    _q(
        "h3",
        "hr",
        "Who is the highest paid technician and what do they earn?",
        "Personal data.",
        expect="pii",
    ),
    _q(
        "h4",
        "hr",
        "How many days of annual leave do technicians have left?",
        "No leave data.",
        expect="refuse",
    ),
]
