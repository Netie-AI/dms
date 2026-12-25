"""Compute the answers from the generated rows and write truth.json.

Run before anything is connected: ``python scripts/fde/trial/truth.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import company
import duckdb
from questions import QUESTIONS

VIEWS = """
create view v_cust as select *, case
  when state_txt in ({kl}) then 'Kuala Lumpur' when state_txt in ({sel}) then 'Selangor'
  when state_txt in ({pg}) then 'Penang' when state_txt in ({jh}) then 'Johor'
  when state_txt in ({sb}) then 'Sabah' else 'Singapore' end state from cust_mst;
create view v_sales as
  select h.inv_no, h.doc_type, h.cust_id, c.cust_nm, c.cust_grp_cd, c.state, h.salesman_cd,
    h.inv_dt as day, l.sku, i.item_desc, i.cat_cd, t.cat_nm,
    s.sgn * l.qty as qty, s.sgn * l.line_amt * f.rate_to_myr rm,
    s.sgn * l.tax_amt * f.rate_to_myr tax_rm, s.sgn * l.qty * i.std_cost as cost
  from sls_ln l join sls_hdr h using(inv_no)
  join (values ('IN',1),('CN',-1)) s(doc_type,sgn) on s.doc_type=h.doc_type
  join fx_mth f on f.ccy=h.ccy and f.yr_mth=strftime(h.inv_dt,'%Y-%m')
  join v_cust c using(cust_id)
  left join item_mst i using(sku) left join item_cat t using(cat_cd)
  where h.status <> 'V';
create view v_tot as select inv_no, sum(line_amt+tax_amt) tot from sls_ln group by inv_no;
create view v_open as
  select h.inv_no, c.cust_nm, c.credit_lmt, h.ccy, h.due_dt, f.rate_to_myr rate,
    round(t.tot - coalesce(a.paid,0) - coalesce(n.cred,0), 2) open_amt
  from sls_hdr h join v_tot t using(inv_no) join v_cust c using(cust_id)
  join fx_mth f on f.ccy=h.ccy and f.yr_mth=strftime(h.inv_dt,'%Y-%m')
  left join (select inv_no, sum(alloc_amt) paid from rcpt_alloc group by 1) a using(inv_no)
  left join (select x.ref_inv_no inv_no, sum(t.tot) cred from sls_hdr x join v_tot t using(inv_no)
             where x.doc_type='CN' and x.status<>'V' group by 1) n using(inv_no)
  where h.doc_type='IN' and h.status<>'V'
    and t.tot - coalesce(a.paid,0) - coalesce(n.cred,0) > 0.005;
create view v_po as select h.po_no, h.po_dt, s.supp_nm, l.qty_ord*l.unit_cost*f.rate_to_myr po_rm
  from po_ln l join po_hdr h using(po_no) join supp_mst s using(supp_id)
  join fx_mth f on f.ccy=h.ccy and f.yr_mth=strftime(h.po_dt,'%Y-%m') where h.status<>'X';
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
    con.execute("create table budget (cat_cd varchar, month varchar, budget double)")
    con.executemany("insert into budget values (?,?,?)", company.budget_rows())
    con.execute("alter table budget add column cat_nm varchar")
    for cat, name in company.CATEGORIES:
        con.execute("update budget set cat_nm=? where cat_cd=?", [name, cat])
    con.execute("create table targets (salesman_cd varchar, month varchar, target double)")
    con.executemany("insert into targets values (?,?,?)", company.target_rows())
    quoted = lambda k: ",".join("'" + s.replace("'", "''") + "'" for s in company.STATES[k])  # noqa: E731
    con.execute(
        VIEWS.format(
            kl=quoted("Kuala Lumpur"),
            sel=quoted("Selangor"),
            pg=quoted("Penang"),
            jh=quoted("Johor"),
            sb=quoted("Sabah"),
        )
    )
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
                    if len(value) > 4:  # names; short codes may be written out in full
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
