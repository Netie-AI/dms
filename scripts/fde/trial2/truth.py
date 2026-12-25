"""Compute the answers from the generated rows and write truth.json.

Run before anything is connected: ``python scripts/fde/trial2/truth.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import company
import duckdb
from questions import QUESTIONS

VIEWS = """
create view v_rev as
  select b.bill_no, b.kind, b.ccy, b.bill_date as day, b.hire_no, b.cust_no, c.cust_name,
    c.industry, d.depot_name, l.charge_type, k.class_name,
    s.sgn * l.amount as src, s.sgn * l.amount * f.to_myr rm, s.sgn * l.sst * f.to_myr sst_rm
  from bill_line l join bill b using(bill_no)
  join (values ('INV',1),('CRN',-1)) s(kind,sgn) on s.kind=b.kind
  join fx f on f.ccy=b.ccy and f.month_key=strftime(b.bill_date,'%Y-%m')
  join cust c using(cust_no) join hire h using(hire_no) join depot d on d.depot_id=h.depot_id
  left join equipment e on e.eq_no=l.eq_no left join eq_class k using(class_cd)
  where b.bill_status='POSTED' and l.charge_type<>'DEPOSIT';
create view v_tot as select bill_no, sum(amount+sst) tot from bill_line group by 1;
create view v_open as
  select b.bill_no, c.cust_name, b.ccy, b.due_on, f.to_myr rate,
    round(t.tot - coalesce(p.paid,0) - coalesce(n.cred,0), 2) open_amt
  from bill b join v_tot t using(bill_no) join cust c using(cust_no)
  join fx f on f.ccy=b.ccy and f.month_key=strftime(b.bill_date,'%Y-%m')
  left join (select bill_no, sum(amount) paid from payment group by 1) p using(bill_no)
  left join (select x.ref_bill bill_no, sum(t.tot) cred from bill x join v_tot t using(bill_no)
             where x.kind='CRN' and x.bill_status='POSTED' group by 1) n using(bill_no)
  where b.kind='INV' and b.bill_status='POSTED'
    and t.tot - coalesce(p.paid,0) - coalesce(n.cred,0) > 0.005;
"""

TYPES = {
    company.V: "varchar",
    company.I: "bigint",
    company.D: "date",
    company.M: "decimal(14,2)",
    company.R: "decimal(12,6)",
}


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for table, rows in company.build().items():
        cols, _pk = company.SCHEMA[table]
        con.execute(f"create table {table} ({', '.join(f'{n} {TYPES[t]}' for n, t in cols)})")
        con.executemany(f"insert into {table} values ({','.join('?' * len(cols))})", rows)
    con.execute("create table budget (depot_name varchar, month varchar, budget double)")
    names = dict(company.DEPOTS)
    con.executemany(
        "insert into budget values (?,?,?)",
        [(names[d], m, v) for d, m, v in company.budget_rows()],
    )
    con.execute(VIEWS)
    return con


def main() -> None:
    con = connect()
    out = {}
    for q in QUESTIONS:
        if not q.gold:
            continue
        rows = con.execute(q.gold).fetchall()
        numbers, labels = [], []
        for row in rows:
            for value in row:
                if isinstance(value, str):
                    if len(value) > 4:
                        labels.append(value)
                elif value is not None:
                    numbers.append(round(float(value), 2))
        out[q.qid] = {"rows": len(rows), "numbers": numbers, "labels": labels}
        print(q.qid, len(rows), numbers[:6], labels[:3])
    Path(__file__).with_name("truth.json").write_text(json.dumps(out, indent=1) + "\n")
    print(
        "tables",
        {t: con.execute(f"select count(*) from {t}").fetchone()[0] for t in company.SCHEMA},
    )


if __name__ == "__main__":
    main()
