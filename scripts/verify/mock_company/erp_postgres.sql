-- Invented company "Harimau Supplies": the ERP, in PostgreSQL. About 14 million rows.
SELECT setseed(0.42);
CREATE SCHEMA sales; CREATE SCHEMA stock; CREATE SCHEMA purchase;
CREATE TABLE sales.branches(branch_code text PRIMARY KEY, branch_name text, state text);
INSERT INTO sales.branches VALUES ('KUL','Kuala Lumpur','WP Kuala Lumpur'),('PEN','Penang','Pulau Pinang'),
 ('JHB','Johor Bahru','Johor'),('IPH','Ipoh','Perak'),('KCH','Kuching','Sarawak'),('BKI','Kota Kinabalu','Sabah');
CREATE TABLE sales.salespeople(sp_code text PRIMARY KEY, sp_name text, branch_code text REFERENCES sales.branches, hired_on date, left_on date);
INSERT INTO sales.salespeople SELECT 'SP'||lpad(i::text,3,'0'),
 (ARRAY['Aina','Farid','Mei Ling','Suresh','Kavitha','Hafiz','Siew','Ravi','Nurul','Jason'])[1+i%10]||' '||(ARRAY['Rahman','Tan','Lim','Kumar','Ismail','Wong'])[1+(i/10)%6],
 (ARRAY['KUL','PEN','JHB','IPH','KCH','BKI'])[1+i%6], date '2018-01-01'+(i*41)%2500, CASE WHEN i%9=0 THEN date '2025-03-31'+(i*7)%400 END
 FROM generate_series(1,60) i;
CREATE TABLE sales.customers(cust_code text PRIMARY KEY, cust_name text, city text, segment text, credit_limit numeric(12,2), created_on date, status text);
INSERT INTO sales.customers SELECT 'C'||lpad(i::text,6,'0'),
 (ARRAY['Maju','Bintang','Cahaya','Sinar','Teguh','Wira','Jaya','Indah','Emas','Perdana','Mutiara','Seri'])[1+(random()*11)::int]||' '||
 (ARRAY['Hardware','Trading','Engineering','Builders','Supplies','Industries','Enterprise','Marine'])[1+(random()*7)::int]||' '||i||' Sdn Bhd',
 (ARRAY['Kuala Lumpur','George Town','Johor Bahru','Ipoh','Kuching','Kota Kinabalu','Melaka','Klang'])[1+(random()*7)::int],
 (ARRAY['Contractor','Retailer','Government','Factory'])[1+(random()*3)::int], (1+(random()*19)::int)*5000, date '2019-01-01'+(random()*2900)::int,
 CASE WHEN random()<0.06 THEN 'inactive' ELSE 'active' END FROM generate_series(1,40000) i;
CREATE TABLE stock.items(item_code text PRIMARY KEY, item_name text, category text, unit text, unit_cost numeric(10,2), list_price numeric(10,2), discontinued boolean);
INSERT INTO stock.items SELECT 'IT-'||lpad(i::text,5,'0'), c||' '||i, c, u, round(k::numeric,2), round((k*1.45)::numeric,2), random()<0.05
 FROM (SELECT i,(ARRAY['Cable','Pump','Valve','Bearing','Helmet','Paint','Pipe','Motor'])[1+i%8] c,(ARRAY['roll','pcs','pcs','pcs','pcs','litre','metre','pcs'])[1+i%8] u, 3+random()*180 k FROM generate_series(1,4000) i) s;
CREATE TABLE stock.warehouses(wh_code text PRIMARY KEY, wh_name text, branch_code text);
INSERT INTO stock.warehouses VALUES ('W1','Shah Alam DC','KUL'),('W2','Prai','PEN'),('W3','Senai','JHB'),('W4','Kuching Port','KCH');
CREATE TABLE stock.on_hand(item_code text, wh_code text, qty int, reorder_level int, counted_on date, PRIMARY KEY(item_code,wh_code));
INSERT INTO stock.on_hand SELECT item_code,wh_code,(random()*400)::int,(20+random()*80)::int,date '2026-12-01'+(random()*20)::int FROM stock.items CROSS JOIN stock.warehouses;
CREATE TABLE sales.orders(order_no bigint PRIMARY KEY, cust_code text REFERENCES sales.customers, sp_code text, channel text, wh_code text, status text, ordered_at timestamp, shipped_at timestamp, delivered_at timestamp);
INSERT INTO sales.orders SELECT i, 'C'||lpad((1+floor(power(random(),1.7)*39000))::int::text,6,'0'), 'SP'||lpad((1+(random()*59)::int)::text,3,'0'),
 (ARRAY['counter','counter','phone','web','web','web','marketplace'])[1+(random()*6)::int], 'W'||(1+(random()*3)::int), st, t,
 CASE WHEN st IN ('shipped','delivered') THEN t+random()*5*interval '1 day' END, CASE WHEN st='delivered' THEN t+(5+random()*9)*interval '1 day' END
 FROM (SELECT i, timestamp '2023-01-01'+power(random(),0.8)*(timestamp '2026-12-23'-timestamp '2023-01-01') t,
 CASE WHEN r<0.05 THEN 'cancelled' WHEN r<0.08 THEN 'open' WHEN r<0.12 THEN 'shipped' ELSE 'delivered' END st FROM (SELECT i, random() r FROM generate_series(1,2500000) i) a) b;
UPDATE sales.orders SET delivered_at=NULL, status='shipped' WHERE delivered_at >= '2026-12-23';
UPDATE sales.orders SET shipped_at=NULL, status='open' WHERE shipped_at >= '2026-12-23';
CREATE TABLE sales.order_lines(order_no bigint, line_no int, item_code text, qty int, unit_price numeric(10,2), discount numeric(4,2));
INSERT INTO sales.order_lines SELECT o, l, it.item_code, 1+(random()*11)::int, it.list_price, (ARRAY[0,0,0,0.05,0.10])[1+(random()*4)::int]
 FROM (SELECT order_no o, generate_series(1,1+(order_no%5)::int) l, 'IT-'||lpad((1+floor(random()*4000)::int)::text,5,'0') c FROM sales.orders) x JOIN stock.items it ON it.item_code=x.c;
ALTER TABLE sales.order_lines ADD PRIMARY KEY(order_no,line_no);
CREATE TABLE sales.invoices(inv_no text PRIMARY KEY, order_no bigint, inv_date date, due_date date, amount numeric(14,2));
INSERT INTO sales.invoices SELECT 'INV'||o.order_no, o.order_no, o.shipped_at::date, o.shipped_at::date+30, a.v
 FROM sales.orders o JOIN (SELECT order_no, round(sum(qty*unit_price*(1-discount)),2) v FROM sales.order_lines GROUP BY 1) a USING(order_no) WHERE o.shipped_at IS NOT NULL;
CREATE TABLE sales.payments(pay_no bigserial PRIMARY KEY, inv_no text, paid_on date, amount numeric(14,2), method text);
INSERT INTO sales.payments(inv_no,paid_on,amount,method) SELECT inv_no, inv_date+(random()*70)::int, CASE WHEN random()<0.04 THEN round(amount/2,2) ELSE amount END,
 (ARRAY['bank transfer','cheque','card','cash'])[1+(random()*3)::int] FROM sales.invoices WHERE random()<0.965;
DELETE FROM sales.payments WHERE paid_on > date '2026-12-23';
CREATE TABLE purchase.suppliers(supplier_code text PRIMARY KEY, supplier_name text, country text);
INSERT INTO purchase.suppliers SELECT 'S'||lpad(i::text,3,'0'),(ARRAY['Shenzhen','Nagoya','Bangkok','Penang','Jurong'])[1+i%5]||' Components '||i,(ARRAY['China','Japan','Thailand','Malaysia','Singapore'])[1+i%5] FROM generate_series(1,120) i;
CREATE TABLE purchase.purchase_orders(po_no int PRIMARY KEY, supplier_code text REFERENCES purchase.suppliers, item_code text, qty int, unit_cost numeric(10,2), currency text, ordered_on date, promised_on date, received_on date);
INSERT INTO purchase.purchase_orders SELECT i,'S'||lpad((1+(random()*119)::int)::text,3,'0'),'IT-'||lpad((1+(random()*3999)::int)::text,5,'0'),(10+random()*500)::int,round((3+random()*180)::numeric,2),
 (ARRAY['MYR','USD','CNY','MYR'])[1+(random()*3)::int], d, d+30, CASE WHEN d<date '2026-11-20' THEN d+(18+random()*30)::int END FROM (SELECT i, date '2024-01-01'+(random()*1085)::int d FROM generate_series(1,80000) i) s;
-- The company lives on 23 December 2026: nothing has arrived on a later day.
UPDATE purchase.purchase_orders SET received_on=NULL WHERE received_on>DATE '2026-12-23';
CREATE INDEX ON sales.orders(ordered_at); CREATE INDEX ON sales.orders(cust_code); CREATE INDEX ON sales.invoices(order_no); CREATE INDEX ON sales.payments(inv_no); CREATE INDEX ON sales.order_lines(item_code);
ANALYZE;
