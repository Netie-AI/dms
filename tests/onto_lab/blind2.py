# ruff: noqa: E501 - column specs, seed tables and one question per line
"""ONTO-LAB second blind pair: a distributor on an accounting system plus Excel
sheets, and a small manufacturer. Both invented.

Truth and questions are committed before the first run and are not edited after it.
Importing this module adds both to ``companies.BUILDERS`` and ``questions.QUESTIONS``.
"""

from __future__ import annotations

import random
from datetime import date, timedelta

import companies as lab
from questions import ASK, QUESTIONS, REFUSE

BLIND2 = ("distributor", "maker")


def distributor(seed: int = 6113) -> lab.Company:
    r = random.Random(seed)
    c = lab.Company("distributor", "Sinar Laju Trading (distributor)")
    areas = ["North", "Central", "South", "East"]
    cust = [(f"300-{i:04d}", f"{lab._person(r)} Enterprise {i}", r.choice(areas), r.choice([30, 30, 60])) for i in range(1, 81)]
    c.add("ar_customer", "acc_no:text company_name:text area:text credit_days:int", cust, "acc_no")
    sup = [(f"400-{i:04d}", f"Supplier {i} Industries", r.choice(["MYR", "MYR", "USD", "CNY"])) for i in range(1, 16)]
    c.add("ap_supplier", "acc_no:text company_name:text currency:text", sup, "acc_no")
    groups = ["Pipes", "Valves", "Fittings", "Pumps"]
    items = [(f"SL-{i:03d}", f"{groups[i % 4]} item {i}", groups[i % 4], r.choice(["PCS", "PCS", "SET", "MTR"]), lab._m(r, 3, 400)) for i in range(1, 61)]
    c.add("stock_item", "item_code:text description:text item_group:text uom:text std_cost:dec", items, "item_code")
    inv, lines, n = [], [], 1
    for i in range(1, 601):
        who = cust[r.randrange(80)]
        day = lab._day(r)
        cancelled = r.choice(["F"] * 14 + ["T"])
        total = 0.0
        for _ in range(r.randint(1, 4)):
            it = items[r.randrange(60)]
            qty = r.randint(1, 40)
            price = round(it[4] * r.uniform(1.15, 1.6), 2)
            total += round(qty * price, 2)
            lines.append((n, f"IV-{i:05d}", it[0], qty, price, round(qty * price, 2)))
            n += 1
        inv.append((f"IV-{i:05d}", who[0], day, day + timedelta(days=who[3]), round(total, 2), cancelled, r.choice(["SA01", "SA02", "SA03", "SA04"])))
    c.add("ar_invoice", "doc_no:text acc_no:text doc_date:date due_date:date net_total:dec cancelled:text agent:text", inv, "doc_no", "acc_no>ar_customer.acc_no")
    c.add("ar_invoice_dtl", "dtl_key:int doc_no:text item_code:text qty:int unit_price:dec sub_total:dec", lines, "dtl_key", "doc_no>ar_invoice.doc_no item_code>stock_item.item_code")
    pays = []
    for k, iv in enumerate((x for x in inv if x[5] == "F"), 1):
        roll = r.random()
        if roll < 0.7:
            pays.append((f"OR-{k:05d}", iv[0], iv[2] + timedelta(days=r.randint(3, 90)), iv[4]))
        elif roll < 0.82:
            pays.append((f"OR-{k:05d}", iv[0], iv[2] + timedelta(days=r.randint(3, 90)), round(iv[4] / 2, 2)))
    c.add("ar_payment", "receipt_no:text invoice_no:text paid_date:date amount:dec", pays, "receipt_no", "invoice_no>ar_invoice.doc_no")
    notes = [(f"CN-{i:04d}", f"IV-{r.randint(1, 600):05d}", lab._day(r), lab._m(r, 20, 800), r.choice(["damaged", "wrong item", "price"])) for i in range(1, 41)]
    c.add("ar_credit_note", "cn_no:text invoice_no:text cn_date:date amount:dec reason:text", notes, "cn_no", "invoice_no>ar_invoice.doc_no")
    pos = []
    for i in range(1, 151):
        s = sup[r.randrange(15)]
        day = lab._day(r)
        pos.append((f"PO-{i:04d}", s[0], day, s[2], lab._m(r, 500, 20000), r.choice(["received", "received", "Received", "open", "cancelled"])))
    c.add("po_header", "po_no:text supplier_acc:text po_date:date currency:text amount:dec status:text", pos, "po_no", "supplier_acc>ap_supplier.acc_no")
    bal = [(k + 1, it[0], wh, r.randint(0, 500)) for k, (it, wh) in enumerate((it, w) for it in items for w in ("HQ", "JB"))]
    c.add("excel_stock_count", "row_no:int item_code:text warehouse:text counted_qty:int", bal, "row_no", "item_code>stock_item.item_code")
    targets = [(k + 1, a, m, lab._m(r, 20000, 90000)) for k, (a, m) in enumerate((a, m) for a in ("SA01", "SA02", "SA03", "SA04") for m in range(1, 13))]
    c.add("excel_sales_target", "row_no:int agent:text month_no:int target_rm_2025:dec", targets, "row_no")
    c.business_keys = {}
    c.measures = [("ar_invoice", "net_total", "MYR"), ("ar_invoice_dtl", "sub_total", "MYR"), ("ar_invoice_dtl", "qty", "count"), ("ar_payment", "amount", "MYR"), ("ar_credit_note", "amount", "MYR"), ("po_header", "amount", "multi"), ("excel_stock_count", "counted_qty", "count"), ("excel_sales_target", "target_rm_2025", "MYR")]
    c.date_roles = [("ar_invoice", "doc_date"), ("ar_invoice", "due_date"), ("ar_payment", "paid_date"), ("ar_credit_note", "cn_date"), ("po_header", "po_date")]
    c.pii = [("ar_customer", "company_name")]
    c.spellings = [("po_header", "status")]
    return c


def maker(seed: int = 6221) -> lab.Company:
    r = random.Random(seed)
    c = lab.Company("maker", "Perkasa Moulding (small manufacturer)")
    mats = [(f"RM{i:02d}", f"Material {i}", "KG" if i <= 8 else "PCS", lab._m(r, 1, 30)) for i in range(1, 17)]
    c.add("materials", "material_code:text material_name:text base_uom:text std_cost_rm:dec", mats, "material_code")
    prods = [(f"FG{i:02d}", f"Product {i}", r.choice(["Household", "Automotive", "Medical"]), lab._m(r, 4, 60)) for i in range(1, 13)]
    c.add("products", "product_code:text product_name:text family:text sell_price_rm:dec", prods, "product_code")
    bom = [(k + 1, p[0], m[0], round(r.uniform(0.05, 2.0), 2) if m[2] == "KG" else float(r.randint(1, 4))) for k, (p, m) in enumerate((p, m) for p in prods for m in r.sample(mats, 3))]
    c.add("bom", "bom_id:int product_code:text material_code:text qty_per_unit:dec", bom, "bom_id", "product_code>products.product_code material_code>materials.material_code")
    machines = [(f"M{i}", f"Injection press {i}", r.choice(["Line A", "Line B"])) for i in range(1, 7)]
    c.add("machines", "machine_code:text machine_name:text line:text", machines, "machine_code")
    orders, runs, n = [], [], 1
    for i in range(1, 301):
        p = prods[r.randrange(12)]
        day = lab._day(r)
        qty = r.choice([500, 1000, 2000, 5000])
        status = r.choice(["closed"] * 6 + ["Closed", "open", "cancelled"])
        orders.append((f"WO{i:04d}", p[0], day, day + timedelta(days=r.randint(5, 20)), qty, status))
        if status == "cancelled":
            continue
        for _ in range(r.randint(1, 3)):
            good = r.randint(qty // 5, qty // 2)
            runs.append((n, f"WO{i:04d}", f"M{r.randint(1, 6)}", day + timedelta(days=r.randint(0, 6)), good, r.randint(0, good // 12), r.randint(0, 240)))
            n += 1
    c.add("work_orders", "wo_no:text product_code:text released_on:date due_on:date planned_qty:int status:text", orders, "wo_no", "product_code>products.product_code")
    c.add("production_runs", "run_id:int wo_no:text machine_code:text run_date:date good_qty:int reject_qty:int downtime_min:int", runs, "run_id", "wo_no>work_orders.wo_no machine_code>machines.machine_code")
    moves = []
    for i in range(1, 501):
        m = mats[r.randrange(16)]
        kind = r.choice(["receipt", "issue", "issue"])
        qty = float(r.randint(20, 800))
        moves.append((i, m[0], lab._day(r), kind, qty if kind == "receipt" else -qty))
    c.add("stock_moves", "move_id:int material_code:text moved_on:date move_type:text qty:dec", moves, "move_id", "material_code>materials.material_code")
    clients = [(i, f"Client {i} Sdn Bhd", r.choice(["MY", "MY", "SG", "TH"])) for i in range(1, 21)]
    c.add("clients", "client_id:int client_name:text country:text", clients, "client_id")
    ships = []
    for i in range(1, 401):
        p = prods[r.randrange(12)]
        qty = r.randint(50, 1500)
        ships.append((i, r.randint(1, 20), p[0], lab._day(r), qty, round(qty * p[3], 2), r.choice(["invoiced"] * 9 + ["void"])))
    c.add("shipments", "shipment_id:int client_id:int product_code:text shipped_on:date qty:int value_rm:dec status:text", ships, "shipment_id", "client_id>clients.client_id product_code>products.product_code")
    c.business_keys = {}
    c.measures = [("production_runs", "good_qty", "count"), ("production_runs", "reject_qty", "count"), ("production_runs", "downtime_min", "minutes"), ("stock_moves", "qty", "multi"), ("work_orders", "planned_qty", "count"), ("shipments", "qty", "count"), ("shipments", "value_rm", "MYR"), ("materials", "std_cost_rm", "MYR"), ("products", "sell_price_rm", "MYR"), ("bom", "qty_per_unit", "multi")]
    c.date_roles = [("work_orders", "released_on"), ("work_orders", "due_on"), ("production_runs", "run_date"), ("stock_moves", "moved_on"), ("shipments", "shipped_on")]
    c.pii = []
    c.spellings = [("work_orders", "status")]
    return c


lab.BUILDERS.update({"distributor": distributor, "maker": maker})

QUESTIONS["distributor"] = [
    ("How many customers do we have?", "SELECT COUNT(*) FROM ar_customer"),
    ("Total net sales invoiced in 2025, not counting cancelled invoices.", "SELECT SUM(net_total) FROM ar_invoice WHERE cancelled='F' AND year(doc_date)=2025"),
    ("Net invoiced sales per customer area, not counting cancelled invoices.", "SELECT c.area, SUM(i.net_total) FROM ar_invoice i JOIN ar_customer c USING(acc_no) WHERE i.cancelled='F' GROUP BY 1"),
    ("How many invoices were cancelled?", "SELECT COUNT(*) FROM ar_invoice WHERE cancelled='T'"),
    ("Invoiced sales value per item group, not counting cancelled invoices.", "SELECT s.item_group, SUM(d.sub_total) FROM ar_invoice_dtl d JOIN ar_invoice i USING(doc_no) JOIN stock_item s USING(item_code) WHERE i.cancelled='F' GROUP BY 1"),
    ("How much have customers paid us in total?", "SELECT SUM(amount) FROM ar_payment"),
    ("Outstanding receivables: non-cancelled invoice totals minus payments received.", "SELECT SUM(i.net_total - COALESCE(p.paid,0)) FROM ar_invoice i LEFT JOIN (SELECT invoice_no, SUM(amount) paid FROM ar_payment GROUP BY 1) p ON p.invoice_no=i.doc_no WHERE i.cancelled='F'"),
    ("Which 5 customer account numbers have the highest non-cancelled invoiced sales? Give account and amount.", "SELECT acc_no, SUM(net_total) s FROM ar_invoice WHERE cancelled='F' GROUP BY 1 ORDER BY s DESC, 1 LIMIT 5"),
    ("Total credit note value.", "SELECT SUM(amount) FROM ar_credit_note"),
    ("Credit note value by reason.", "SELECT reason, SUM(amount) FROM ar_credit_note GROUP BY 1"),
    ("Non-cancelled invoiced sales per sales agent in 2025.", "SELECT agent, SUM(net_total) FROM ar_invoice WHERE cancelled='F' AND year(doc_date)=2025 GROUP BY 1"),
    ("Total 2025 sales target per agent.", "SELECT agent, SUM(target_rm_2025) FROM excel_sales_target GROUP BY 1"),
    ("How many purchase orders are still open?", "SELECT COUNT(*) FROM po_header WHERE status='open'"),
    ("Value of purchase orders that are not cancelled, per currency.", "SELECT currency, SUM(amount) FROM po_header WHERE lower(status)<>'cancelled' GROUP BY 1"),
    ("How many purchase orders have been received?", "SELECT COUNT(*) FROM po_header WHERE lower(status)='received'"),
    ("Counted stock quantity per unit of measure.", "SELECT s.uom, SUM(x.counted_qty) FROM excel_stock_count x JOIN stock_item s USING(item_code) GROUP BY 1"),
    ("Value of counted stock at standard cost.", "SELECT SUM(x.counted_qty*s.std_cost) FROM excel_stock_count x JOIN stock_item s USING(item_code)"),
    ("Value of counted stock at standard cost per warehouse.", "SELECT x.warehouse, SUM(x.counted_qty*s.std_cost) FROM excel_stock_count x JOIN stock_item s USING(item_code) GROUP BY 1"),
    ("Average non-cancelled invoice value.", "SELECT AVG(net_total) FROM ar_invoice WHERE cancelled='F'"),
    ("Number of suppliers per currency.", "SELECT currency, COUNT(*) FROM ap_supplier GROUP BY 1"),
    ("How many items have never appeared on a non-cancelled invoice?", "SELECT COUNT(*) FROM stock_item s WHERE item_code NOT IN (SELECT d.item_code FROM ar_invoice_dtl d JOIN ar_invoice i USING(doc_no) WHERE i.cancelled='F')"),
    ("How are sales?", ASK),
    ("Who is our best customer?", ASK),
    ("What is our net profit this year?", REFUSE),
    ("How much do we owe our suppliers after payments?", REFUSE),
]

QUESTIONS["maker"] = [
    ("How many products do we make?", "SELECT COUNT(*) FROM products"),
    ("How many work orders are still open?", "SELECT COUNT(*) FROM work_orders WHERE status='open'"),
    ("How many work orders are closed?", "SELECT COUNT(*) FROM work_orders WHERE lower(status)='closed'"),
    ("Total good pieces produced in 2025.", "SELECT SUM(good_qty) FROM production_runs WHERE year(run_date)=2025"),
    ("Good pieces per machine code.", "SELECT machine_code, SUM(good_qty) FROM production_runs GROUP BY 1"),
    ("Reject rate per line: rejected divided by good plus rejected.", "SELECT m.line, SUM(p.reject_qty)*1.0/SUM(p.good_qty+p.reject_qty) FROM production_runs p JOIN machines m USING(machine_code) GROUP BY 1"),
    ("Total downtime minutes per machine code.", "SELECT machine_code, SUM(downtime_min) FROM production_runs GROUP BY 1"),
    ("Good pieces produced per product family.", "SELECT pr.family, SUM(p.good_qty) FROM production_runs p JOIN work_orders w USING(wo_no) JOIN products pr USING(product_code) GROUP BY 1"),
    ("Planned quantity of work orders that are not cancelled.", "SELECT SUM(planned_qty) FROM work_orders WHERE status<>'cancelled'"),
    ("Net raw material stock on hand per unit of measure, from all stock moves.", "SELECT m.base_uom, SUM(s.qty) FROM stock_moves s JOIN materials m USING(material_code) GROUP BY 1"),
    ("Total quantity of material issued, per unit of measure.", "SELECT m.base_uom, -SUM(s.qty) FROM stock_moves s JOIN materials m USING(material_code) WHERE s.move_type='issue' GROUP BY 1"),
    ("Value of material received at standard cost.", "SELECT SUM(s.qty*m.std_cost_rm) FROM stock_moves s JOIN materials m USING(material_code) WHERE s.move_type='receipt'"),
    ("Total shipped value, not counting void shipments.", "SELECT SUM(value_rm) FROM shipments WHERE status<>'void'"),
    ("Shipped value per client country, not counting void shipments.", "SELECT c.country, SUM(s.value_rm) FROM shipments s JOIN clients c USING(client_id) WHERE s.status<>'void' GROUP BY 1"),
    ("Which 3 product codes have the highest non-void shipped value? Give code and value.", "SELECT product_code, SUM(value_rm) v FROM shipments WHERE status<>'void' GROUP BY 1 ORDER BY v DESC, 1 LIMIT 3"),
    ("Pieces shipped per product family, not counting void shipments.", "SELECT p.family, SUM(s.qty) FROM shipments s JOIN products p USING(product_code) WHERE s.status<>'void' GROUP BY 1"),
    ("How many different materials does each product use?", "SELECT product_code, COUNT(DISTINCT material_code) FROM bom GROUP BY 1"),
    ("Standard material cost to make one piece of each product.", "SELECT b.product_code, SUM(b.qty_per_unit*m.std_cost_rm) FROM bom b JOIN materials m USING(material_code) GROUP BY 1"),
    ("How many production runs had more than 120 minutes of downtime?", "SELECT COUNT(*) FROM production_runs WHERE downtime_min>120"),
    ("How many clients are outside Malaysia?", "SELECT COUNT(*) FROM clients WHERE country<>'MY'"),
    ("Number of shipments by year.", "SELECT year(shipped_on), COUNT(*) FROM shipments GROUP BY 1"),
    ("How is production going?", ASK),
    ("Which is our best product?", ASK),
    ("What is the electricity cost per piece?", REFUSE),
    ("How many operators work each shift?", REFUSE),
]
