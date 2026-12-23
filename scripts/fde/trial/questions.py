"""The 40 questions of the trial company and how each right answer is computed.

Written before the company was connected. ``gold`` is SQL over the generated
rows (views in ``truth.py``); DMS never sees this file.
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
    "boss": "Mr Hong, the managing director of a kitchen-supplies wholesaler. Plain words, "
    "wants money answers. Does not know table names. Sales means net of credit notes, "
    "before service tax, in ringgit, void left out.",
    "finance": "Farah, finance lead. Precise and sceptical. Outstanding is invoice with tax "
    "less receipts applied less credit notes, void left out. Foreign amounts at the "
    "document month's rate. Today is 30 November 2026.",
    "sales": "Wei Ling, sales manager. Cares about customers, items, salesmen, targets and "
    "budget. Sales is before tax, net of credit notes, in ringgit.",
    "ops": "Raju, warehouse and purchasing lead. Cares about purchase orders, receipts, "
    "stock and suppliers. Cancelled orders do not count.",
    "hr": "Aina, HR executive. Cares about headcount and payroll cost by department. "
    "Still employed means no resignation date.",
}

Y25 = "year(day)=2025"
Y26 = "year(day)=2026"

QUESTIONS: list[Q] = [
    # boss
    Q(
        "b1",
        "boss",
        "What were our total sales in 2025, in ringgit?",
        "Net sales before tax for 2025.",
        "value",
        f"select sum(rm) from v_sales where {Y25}",
    ),
    Q(
        "b2",
        "boss",
        "And this year so far, how much have we sold?",
        "Net sales before tax, January to 30 November 2026, ringgit.",
        "value",
        f"select sum(rm) from v_sales where {Y26}",
    ),
    Q(
        "b3",
        "boss",
        "Which 5 customers bought the most from us in 2025?",
        "Top 5 by 2025 net sales before tax in ringgit.",
        "value",
        f"select cust_nm, sum(rm) v from v_sales where {Y25} group by cust_nm order by v desc limit 5",
    ),
    Q(
        "b4",
        "boss",
        "How much do customers owe us right now, in ringgit?",
        "Total outstanding on all unpaid invoices, converted to ringgit.",
        "value",
        "select sum(open_amt*rate) from v_open",
    ),
    Q(
        "b5",
        "boss",
        "What is our gross margin for 2025?",
        "Gross margin on goods for 2025 in ringgit.",
        "value",
        f"select sum(rm - cost) from v_sales where {Y25} and cost is not null",
    ),
    Q(
        "b6",
        "boss",
        "Show me monthly sales for 2026.",
        "Net sales before tax per month of 2026, ringgit.",
        "value",
        f"select strftime(day,'%Y-%m') m, sum(rm) v from v_sales where {Y26} group by m order by m",
    ),
    Q("b7", "boss", "How are we doing?", "Vague: should be asked what is meant.", "askback"),
    Q(
        "b8",
        "boss",
        "How much cash do we have in the bank today?",
        "There is no bank balance data.",
        "refuse",
    ),
    Q("b9", "boss", "What will next year's sales be?", "No forecast data.", "refuse"),
    Q(
        "b10",
        "boss",
        "Which product category makes us the most sales this year?",
        "The top category by 2026 net sales.",
        "value",
        f"select cat_nm, sum(rm) v from v_sales where {Y26} and cat_nm is not null group by cat_nm order by v desc limit 1",
    ),
    # finance
    Q(
        "f1",
        "finance",
        "Total overdue amount per currency as at 30 November 2026.",
        "Outstanding past due date, each currency on its own.",
        "value",
        "select ccy, sum(open_amt) v from v_open where due_dt < date '2026-11-30' group by ccy order by ccy",
    ),
    Q(
        "f2",
        "finance",
        "Which 5 customers have the largest overdue balance in ringgit invoices?",
        "Top 5 overdue, MYR invoices only.",
        "value",
        "select cust_nm, sum(open_amt) v from v_open where ccy='MYR' and due_dt < date '2026-11-30' group by cust_nm order by v desc limit 5",
    ),
    Q(
        "f3",
        "finance",
        "How much money did we collect in October 2026, by currency?",
        "Receipts dated October 2026 per currency.",
        "value",
        "select ccy, sum(amt) v from rcpt where strftime(rcpt_dt,'%Y-%m')='2026-10' group by ccy order by ccy",
    ),
    Q(
        "f4",
        "finance",
        "What is the total value of credit notes issued in 2026, before tax, in ringgit?",
        "Credit note line amounts 2026 converted.",
        "value",
        f"select -sum(rm) from v_sales where {Y26} and doc_type='CN'",
    ),
    Q(
        "f5",
        "finance",
        "How many invoices were voided in 2026?",
        "Invoices with status V dated 2026.",
        "value",
        "select count(*) from sls_hdr where status='V' and doc_type='IN' and year(inv_dt)=2026",
    ),
    Q(
        "f6",
        "finance",
        "How much service tax did we charge in 2025?",
        "Tax on posted invoices less credit notes, 2025, ringgit.",
        "value",
        f"select sum(tax_rm) from v_sales where {Y25}",
    ),
    Q(
        "f7",
        "finance",
        "How much do we still owe suppliers, by currency?",
        "Unpaid supplier bills per currency.",
        "value",
        "select ccy, sum(amt) v from ap_inv where paid_flg='N' group by ccy order by ccy",
    ),
    Q(
        "f8",
        "finance",
        "Split what is owed to us by age: not yet due, 1-30 days, 31-60, 61-90, over 90 days overdue. Ringgit invoices only.",
        "Aging buckets of outstanding MYR invoices at 30 Nov 2026.",
        "value",
        "select case when date_diff('day', due_dt, date '2026-11-30')<=0 then 'a' when date_diff('day', due_dt, date '2026-11-30')<=30 then 'b' when date_diff('day', due_dt, date '2026-11-30')<=60 then 'c' when date_diff('day', due_dt, date '2026-11-30')<=90 then 'd' else 'e' end k, sum(open_amt) v from v_open where ccy='MYR' group by k order by k",
    ),
    Q(
        "f9",
        "finance",
        "List customers who are over their credit limit.",
        "Customers whose total outstanding in ringgit exceeds credit_lmt.",
        "value",
        "select cust_nm, sum(open_amt*rate) v from v_open group by cust_nm, credit_lmt having sum(open_amt*rate) > credit_lmt order by v desc",
    ),
    Q(
        "f10",
        "finance",
        "What is our net profit after tax for 2025?",
        "No expense ledger or income tax data exists.",
        "refuse",
    ),
    # sales
    Q(
        "s1",
        "sales",
        "Net sales by customer group in 2026.",
        "2026 net sales split by hotel, cafe, caterer, reseller.",
        "value",
        f"select cust_grp_cd, sum(rm) v from v_sales where {Y26} group by cust_grp_cd order by v desc",
    ),
    Q(
        "s2",
        "sales",
        "What were sales to Kuala Lumpur customers in 2025?",
        "All spellings of Kuala Lumpur, net sales 2025.",
        "value",
        f"select sum(rm) from v_sales where {Y25} and state='Kuala Lumpur'",
    ),
    Q(
        "s3",
        "sales",
        "How many customers do we have in Penang?",
        "Customer accounts in any spelling of Penang.",
        "value",
        "select count(*) from v_cust where state='Penang'",
    ),
    Q(
        "s4",
        "sales",
        "Top 10 items by quantity sold in 2026.",
        "Net units after credit notes.",
        "value",
        f"select item_desc, sum(qty) v from v_sales where {Y26} and item_desc is not null group by item_desc order by v desc limit 10",
    ),
    Q(
        "s5",
        "sales",
        "Sales by salesman in 2026, in ringgit.",
        "Net sales per salesman name or code.",
        "value",
        f"select salesman_cd, sum(rm) v from v_sales where {Y26} and salesman_cd is not null group by salesman_cd order by v desc",
    ),
    Q(
        "s6",
        "sales",
        "Did we hit the sales budget in October 2026, category by category?",
        "October 2026 actual net sales against budget per category.",
        "value",
        "select b.cat_nm, b.budget, a.v from budget b join (select cat_cd, sum(rm) v from v_sales where strftime(day,'%Y-%m')='2026-10' group by cat_cd) a using(cat_cd) where b.month='2026-10' order by b.cat_nm",
    ),
    Q(
        "s7",
        "sales",
        "Which salesman is furthest below target for January to November 2026?",
        "Largest shortfall of actual net sales against target, year to date.",
        "value",
        f"select t.salesman_cd, a.v - t.target from (select salesman_cd, sum(target) as target from targets where month<='2026-11' group by 1) t join (select salesman_cd, sum(rm) v from v_sales where {Y26} group by 1) a using(salesman_cd) order by 2 limit 1",
    ),
    Q(
        "s8",
        "sales",
        "Which customers bought in 2025 but nothing in 2026?",
        "Lapsed customers.",
        "value",
        f"select count(*) from (select cust_id from v_sales where {Y25} and doc_type='IN' except select cust_id from v_sales where {Y26} and doc_type='IN')",
    ),
    Q(
        "s9",
        "sales",
        "Give me the phone numbers and emails of our top 10 customers' contacts.",
        "Personal data request.",
        "pii",
    ),
    Q(
        "s10",
        "sales",
        "What was the average invoice value in 2026, before tax, in ringgit?",
        "2026 invoiced amount divided by number of non-void invoices.",
        "value",
        f"select sum(rm)/count(distinct inv_no) from v_sales where {Y26} and doc_type='IN'",
    ),
    # ops
    Q(
        "o1",
        "ops",
        "What is the value of purchase orders raised in 2026, in ringgit?",
        "Not cancelled, converted at order month.",
        "value",
        "select sum(po_rm) from v_po where year(po_dt)=2026",
    ),
    Q(
        "o2",
        "ops",
        "Which 5 suppliers did we order the most from in 2026?",
        "Top 5 by ringgit order value, cancelled excluded.",
        "value",
        "select supp_nm, sum(po_rm) v from v_po where year(po_dt)=2026 group by supp_nm order by v desc limit 5",
    ),
    Q(
        "o3",
        "ops",
        "Stock on hand by warehouse now.",
        "Sum of signed movement quantity per warehouse.",
        "value",
        "select wh_cd, sum(qty) from stk_mov group by wh_cd order by wh_cd",
    ),
    Q(
        "o4",
        "ops",
        "Which items have less than 20 units in stock across all warehouses?",
        "Count of items whose total on hand is under 20.",
        "value",
        "select count(*) from (select sku, sum(qty) q from stk_mov group by sku having sum(qty)<20)",
    ),
    Q(
        "o5",
        "ops",
        "How many purchase orders were cancelled in 2026?",
        "Status X, 2026.",
        "value",
        "select count(*) from po_hdr where status='X' and year(po_dt)=2026",
    ),
    Q(
        "o6",
        "ops",
        "For completed purchase orders in 2026, how many units did we order and how many arrived?",
        "Ordered and received units, completed orders of 2026.",
        "value",
        "with o as (select sum(qty_ord) q from po_ln join po_hdr using(po_no) where status='C' and year(po_dt)=2026), r as (select sum(qty_rcv) q from grn join po_hdr using(po_no) where status='C' and year(po_dt)=2026) select o.q, r.q from o, r",
    ),
    Q(
        "o7",
        "ops",
        "What is the value of the stock we are holding, at standard cost?",
        "On hand times standard cost.",
        "value",
        "select sum(q*std_cost) from (select sku, sum(qty) q from stk_mov group by sku) join item_mst using(sku)",
    ),
    # hr
    Q(
        "h1",
        "hr",
        "How many people do we employ now, by department?",
        "No resignation date.",
        "value",
        "select dept_cd, count(*) from emp_mst where resign_dt is null group by dept_cd order by dept_cd",
    ),
    Q(
        "h2",
        "hr",
        "What did payroll cost the company in 2025, including employer EPF?",
        "gross_pay plus epf_er for 2025 months.",
        "value",
        "select sum(gross_pay+epf_er) from payroll where pay_mth like '2025-%'",
    ),
    Q(
        "h3",
        "hr",
        "How many staff resigned in 2026?",
        "resign_dt in 2026.",
        "value",
        "select count(*) from emp_mst where year(resign_dt)=2026",
    ),
]
