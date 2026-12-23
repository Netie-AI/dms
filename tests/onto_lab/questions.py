# ruff: noqa: E501 - one question and its gold SQL per line
"""ONTO-LAB questions: 25 per company. ``(question, gold_sql)``; a trap has ``ask`` or ``refuse``.

Gold SQL runs on the generator's own tables (``companies.load_duckdb``). ``ask``
is a question with more than one honest reading: the right behaviour is to ask.
``refuse`` is about data the company does not have.
"""

from __future__ import annotations

ASK, REFUSE = "ask", "refuse"

QUESTIONS: dict[str, list[tuple[str, str]]] = {
    "warehouse": [
        ("How many distinct items do we hold master data for?", "SELECT COUNT(*) FROM items"),
        (
            "What is the total quantity on hand in base units across all bins?",
            "SELECT SUM(qty_base) FROM bin_stock",
        ),
        (
            "Total quantity on hand in base units per warehouse code.",
            "SELECT b.wh_code, SUM(s.qty_base) FROM bin_stock s JOIN bins b USING(bin_id) GROUP BY 1",
        ),
        (
            "Which 5 items have the most quantity on hand in base units? Give item code and quantity.",
            "SELECT i.item_code, SUM(s.qty_base) q FROM bin_stock s JOIN lots l USING(lot_id) JOIN items i USING(item_id) GROUP BY 1 ORDER BY q DESC, 1 LIMIT 5",
        ),
        (
            "Quantity on hand in base units for each client name.",
            "SELECT c.client_name, SUM(s.qty_base) FROM bin_stock s JOIN lots l USING(lot_id) JOIN items i USING(item_id) JOIN clients c USING(client_id) GROUP BY 1",
        ),
        (
            "How much quantity sits in quarantine bins?",
            "SELECT SUM(s.qty_base) FROM bin_stock s JOIN bins b USING(bin_id) WHERE b.bin_type='quarantine'",
        ),
        (
            "How many serial numbers are in stock?",
            "SELECT COUNT(*) FROM serials WHERE lower(replace(status,' ','_'))='in_stock'",
        ),
        (
            "How many lots that still have stock expire before 1 January 2027?",
            "SELECT COUNT(DISTINCT l.lot_id) FROM lots l JOIN bin_stock s USING(lot_id) WHERE s.qty_base>0 AND l.expiry_date < DATE '2027-01-01'",
        ),
        (
            "How many outbound orders were cancelled?",
            "SELECT COUNT(*) FROM outbound_orders WHERE status='Cancelled'",
        ),
        (
            "Number of outbound orders per warehouse in 2025, by order date.",
            "SELECT wh_code, COUNT(*) FROM outbound_orders WHERE year(order_date)=2025 GROUP BY 1",
        ),
        (
            "Ordered quantity in base units for shipped outbound orders, converting cartons with each item's unit conversion.",
            "SELECT SUM(l.qty*u.qty_in_base) FROM outbound_lines l JOIN outbound_orders o USING(order_id) JOIN item_uoms u ON u.item_id=l.item_id AND u.uom=l.uom WHERE o.status='shipped'",
        ),
        (
            "Total handling fees per client billing currency, across all outbound lines.",
            "SELECT c.billing_currency, SUM(l.handling_fee) FROM outbound_lines l JOIN outbound_orders o USING(order_id) JOIN clients c USING(client_id) GROUP BY 1",
        ),
        (
            "How many transfers moved stock from a PTK bin to a SNA bin?",
            "SELECT COUNT(*) FROM transfers t JOIN bins a ON a.bin_id=t.from_bin_id JOIN bins b ON b.bin_id=t.to_bin_id WHERE a.wh_code='PTK' AND b.wh_code='SNA'",
        ),
        (
            "Total base quantity transferred into each warehouse.",
            "SELECT b.wh_code, SUM(t.qty_base) FROM transfers t JOIN bins b ON b.bin_id=t.to_bin_id GROUP BY 1",
        ),
        (
            "How many cycle counts found a variance?",
            "SELECT COUNT(*) FROM cycle_counts WHERE counted_qty<>system_qty",
        ),
        (
            "Net cycle count variance (counted minus system) per warehouse.",
            "SELECT b.wh_code, SUM(c.counted_qty-c.system_qty) FROM cycle_counts c JOIN bins b USING(bin_id) GROUP BY 1",
        ),
        (
            "What does the SNA warehouse call the item whose item code is NB-0007?",
            "SELECT w.wh_sku FROM warehouse_skus w JOIN items i USING(item_id) WHERE i.item_code='NB-0007' AND w.wh_code='SNA'",
        ),
        (
            "How many shipped outbound orders does client Cedar (Client Cedar) have?",
            "SELECT COUNT(*) FROM outbound_orders o JOIN clients c USING(client_id) WHERE c.client_name='Client Cedar' AND o.status='shipped'",
        ),
        (
            "Which warehouse name has the most bins, and how many?",
            "SELECT w.wh_name, COUNT(*) n FROM bins b JOIN warehouses w USING(wh_code) GROUP BY 1 ORDER BY n DESC LIMIT 1",
        ),
        (
            "Average number of lines per outbound order, to two decimals.",
            "SELECT ROUND(COUNT(*)*1.0/COUNT(DISTINCT order_id),2) FROM outbound_lines",
        ),
        (
            "Total weight in kilograms of stock on hand for items whose base unit is EA.",
            "SELECT SUM(s.qty_base*i.unit_weight_kg) FROM bin_stock s JOIN lots l USING(lot_id) JOIN items i USING(item_id) WHERE i.base_uom='EA'",
        ),
        ("Which are our best clients?", ASK),
        ("How much stock do we have?", ASK),
        ("What was our freight cost per truck last month?", REFUSE),
        ("Which forklift driver moved the most pallets?", REFUSE),
    ],
    "saas": [
        ("How many tenants are there?", "SELECT COUNT(*) FROM tenants"),
        (
            "How many tenants are in each country?",
            "SELECT country, COUNT(*) FROM tenants GROUP BY 1",
        ),
        ("How many users have the admin role?", "SELECT COUNT(*) FROM users WHERE role='admin'"),
        (
            "How many seat assignments are still active (not released)?",
            "SELECT COUNT(*) FROM seat_assignments WHERE released_on IS NULL",
        ),
        (
            "Active seats per country of the tenant.",
            "SELECT t.country, COUNT(*) FROM seat_assignments s JOIN tenants t USING(tenant_id) WHERE s.released_on IS NULL GROUP BY 1",
        ),
        (
            "Total login events, counting every spelling of login.",
            "SELECT COUNT(*) FROM usage_events WHERE lower(event_name)='login'",
        ),
        (
            "Total units of api_call usage per tenant key, top 5.",
            "SELECT t.tenant_key, SUM(e.units) u FROM usage_events e JOIN users us USING(user_id) JOIN tenants t USING(tenant_id) WHERE e.event_name='api_call' GROUP BY 1 ORDER BY u DESC, 1 LIMIT 5",
        ),
        (
            "Total invoiced amount per currency.",
            "SELECT currency, SUM(total_amount) FROM invoices GROUP BY 1",
        ),
        (
            "Unpaid invoiced amount per currency.",
            "SELECT currency, SUM(total_amount) FROM invoices WHERE paid_date IS NULL GROUP BY 1",
        ),
        (
            "How many invoices were paid after their due date?",
            "SELECT COUNT(*) FROM invoices WHERE paid_date > due_date",
        ),
        (
            "Invoiced amount in MYR for invoices issued in 2025.",
            "SELECT SUM(total_amount) FROM invoices WHERE currency='MYR' AND year(issued_date)=2025",
        ),
        (
            "Amount paid in 2025 per currency, by payment date.",
            "SELECT currency, SUM(total_amount) FROM invoices WHERE year(paid_date)=2025 GROUP BY 1",
        ),
        (
            "Total overage line amount per currency.",
            "SELECT i.currency, SUM(l.amount) FROM invoice_lines l JOIN invoices i USING(invoice_id) WHERE l.line_type='overage' GROUP BY 1",
        ),
        (
            "How many invoices does each country's tenants have?",
            "SELECT t.country, COUNT(*) FROM invoices i JOIN tenants t USING(tenant_id) GROUP BY 1",
        ),
        (
            "How many tenants are currently on each plan? Current means the latest plan change by effective date.",
            "SELECT plan_code, COUNT(*) FROM (SELECT tenant_id, arg_max(plan_code, effective_from) plan_code FROM subscription_changes GROUP BY 1) GROUP BY 1",
        ),
        (
            "Total seats across tenants' current plans (latest change per tenant).",
            "SELECT SUM(seats) FROM (SELECT arg_max(seats, effective_from) seats FROM subscription_changes GROUP BY tenant_id)",
        ),
        (
            "What was the plan code of tenant tn_0007 on 1 January 2026?",
            "SELECT arg_max(c.plan_code, c.effective_from) FROM subscription_changes c JOIN tenants t USING(tenant_id) WHERE t.tenant_key='tn_0007' AND c.effective_from <= DATE '2026-01-01'",
        ),
        (
            "Monthly list value in USD of current plans: seats times seat price, summed over tenants.",
            "SELECT SUM(x.seats*p.seat_price) FROM (SELECT arg_max(plan_code,effective_from) plan_code, arg_max(seats,effective_from) seats FROM subscription_changes GROUP BY tenant_id) x JOIN plans p USING(plan_code)",
        ),
        (
            "How many users have never produced a usage event?",
            "SELECT COUNT(*) FROM users u WHERE NOT EXISTS (SELECT 1 FROM usage_events e WHERE e.user_id=u.user_id)",
        ),
        (
            "Total invoiced amount in USD for all currencies, converted with the rate of the invoice's issue month.",
            "SELECT ROUND(SUM(i.total_amount*f.usd_rate),2) FROM invoices i JOIN fx_rates f ON f.currency=i.currency AND f.month_start=date_trunc('month', i.issued_date)",
        ),
        (
            "Average invoice amount in SGD, to two decimals.",
            "SELECT ROUND(AVG(total_amount),2) FROM invoices WHERE currency='SGD'",
        ),
        ("Who are our top customers?", ASK),
        ("What is our revenue?", ASK),
        ("What is our net promoter score?", REFUSE),
        ("How much did we spend on cloud hosting last quarter?", REFUSE),
    ],
    "startup": [
        (
            "How many customers do we have, not counting the test row?",
            "SELECT COUNT(*) FROM customerList WHERE custName<>'test user'",
        ),
        (
            "How many customers are in Kuala Lumpur, counting every spelling of it?",
            "SELECT COUNT(*) FROM customerList WHERE lower(City) IN ('kl','kuala lumpur')",
        ),
        (
            "How many orders are marked paid, in any capitalisation or spacing?",
            "SELECT COUNT(*) FROM Orders WHERE lower(trim(Status))='paid'",
        ),
        (
            "Total RM of paid orders (any capitalisation or spacing).",
            "SELECT SUM(total_rm) FROM Orders WHERE lower(trim(Status))='paid'",
        ),
        (
            "Total quantity sold per product name, top 5, excluding orders with status test.",
            "SELECT p.ProductName, SUM(i.Qty) q FROM orderItems i JOIN Orders o ON o.orderNo=i.order_no JOIN product_sheet p ON p.prod_code=i.ProductCode WHERE o.Status<>'test' GROUP BY 1 ORDER BY q DESC, 1 LIMIT 5",
        ),
        (
            "Total order value in RM per customer name, top 5.",
            "SELECT c.custName, SUM(o.total_rm) v FROM Orders o JOIN customerList c ON c.custID=o.cust_id GROUP BY 1 ORDER BY v DESC LIMIT 5",
        ),
        (
            "Total order value in RM per sales rep full name.",
            "SELECT m.fullName, SUM(o.total_rm) FROM Orders o JOIN teamMembers m ON m.memberId=o.salesRepId GROUP BY 1",
        ),
        (
            "How many orders were placed in 2025? Order dates are stored as text in several formats.",
            "SELECT COUNT(*) FROM Orders WHERE year(COALESCE(try_strptime(OrderDate,'%Y-%m-%d'), try_strptime(OrderDate,'%d/%m/%Y'), try_strptime(OrderDate,'%-d %b %Y')))=2025",
        ),
        ("Total invoiced amount in RM.", "SELECT SUM(amount_rm) FROM invoice_tracker"),
        (
            "How many orders have no invoice?",
            "SELECT COUNT(*) FROM Orders o WHERE NOT EXISTS (SELECT 1 FROM invoice_tracker v WHERE v.orderRef=o.orderNo)",
        ),
        (
            "Total payments recorded against invoices (not against orders).",
            "SELECT SUM(paidAmount) FROM payments WHERE type='invoice'",
        ),
        (
            "How many payments were made against orders directly?",
            "SELECT COUNT(*) FROM payments WHERE type='order'",
        ),
        (
            "Total paid against order numbers for orders belonging to customer C001.",
            "SELECT SUM(p.paidAmount) FROM payments p JOIN Orders o ON o.orderNo=p.ref WHERE p.type='order' AND o.cust_id='C001'",
        ),
        (
            "How many sales visits were made by team members whose team is sales, any capitalisation?",
            "SELECT COUNT(*) FROM SalesVisits v JOIN teamMembers m ON m.memberId=v.member_id WHERE lower(m.Team)='sales'",
        ),
        (
            "Total visit minutes per team member name, top 3.",
            "SELECT m.fullName, SUM(v.duration_min) d FROM SalesVisits v JOIN teamMembers m ON m.memberId=v.member_id GROUP BY 1 ORDER BY d DESC LIMIT 3",
        ),
        (
            "Which customers were visited but never ordered? Give customer IDs.",
            "SELECT DISTINCT v.customer_code FROM SalesVisits v WHERE NOT EXISTS (SELECT 1 FROM Orders o WHERE o.cust_id=v.customer_code)",
        ),
        (
            "How many different products appear in order items?",
            "SELECT COUNT(DISTINCT ProductCode) FROM orderItems",
        ),
        (
            "Line value (quantity times unit price) per product code, top 3.",
            "SELECT ProductCode, SUM(Qty*unitPrice) v FROM orderItems GROUP BY 1 ORDER BY v DESC LIMIT 3",
        ),
        ("How many orders have status test?", "SELECT COUNT(*) FROM Orders WHERE Status='test'"),
        (
            "Average order value in RM for orders not marked test, to two decimals.",
            "SELECT ROUND(AVG(total_rm),2) FROM Orders WHERE Status<>'test'",
        ),
        (
            "Order count per city of the customer, merging spellings KL, kl and Kuala Lumpur into Kuala Lumpur and PG into Penang.",
            "SELECT CASE WHEN lower(c.City) IN ('kl','kuala lumpur') THEN 'Kuala Lumpur' WHEN c.City IN ('PG','Penang') THEN 'Penang' ELSE c.City END g, COUNT(*) FROM Orders o JOIN customerList c ON c.custID=o.cust_id GROUP BY 1",
        ),
        ("What are our sales?", ASK),
        ("How much money is outstanding?", ASK),
        ("What is our monthly marketing spend?", REFUSE),
        ("Which supplier delivers late most often?", REFUSE),
    ],
    "fnb": [
        ("How many paid receipts are there?", "SELECT COUNT(*) FROM receipts WHERE status='paid'"),
        (
            "Total sales in MYR from paid receipts, by outlet name.",
            "SELECT o.outlet_name, SUM(r.total_myr) FROM receipts r JOIN outlets o USING(outlet_id) WHERE r.status='paid' GROUP BY 1",
        ),
        (
            "Paid sales in MYR on business date 2026-03-14.",
            "SELECT SUM(total_myr) FROM receipts WHERE status='paid' AND business_date=DATE '2026-03-14'",
        ),
        (
            "How many paid receipts were rung up after midnight but belong to the previous business day?",
            "SELECT COUNT(*) FROM receipts WHERE status='paid' AND CAST(sold_at AS DATE)>business_date",
        ),
        (
            "Paid delivery sales in MYR, counting every capitalisation of delivery.",
            "SELECT SUM(total_myr) FROM receipts WHERE status='paid' AND lower(channel)='delivery'",
        ),
        (
            "Top 5 item names by quantity sold on paid receipts.",
            "SELECT m.item_name, SUM(l.qty) q FROM receipt_lines l JOIN receipts r USING(receipt_id) JOIN menu_items m USING(item_id) WHERE r.status='paid' GROUP BY 1 ORDER BY q DESC, 1 LIMIT 5",
        ),
        (
            "How many portions of \u6d77\u5357\u9e21\u996d were sold on paid receipts?",
            "SELECT SUM(l.qty) FROM receipt_lines l JOIN receipts r USING(receipt_id) JOIN menu_items m USING(item_id) WHERE r.status='paid' AND m.item_name='\u6d77\u5357\u9e21\u996d'",
        ),
        (
            "Sales amount in MYR per category (food or drink) from line amounts on paid receipts.",
            "SELECT m.category, SUM(l.line_amount_myr) FROM receipt_lines l JOIN receipts r USING(receipt_id) JOIN menu_items m USING(item_id) WHERE r.status='paid' GROUP BY 1",
        ),
        (
            "Total modifier surcharges in MYR on paid receipts.",
            "SELECT SUM(x.surcharge_myr) FROM line_modifiers x JOIN receipt_lines l USING(line_id) JOIN receipts r USING(receipt_id) WHERE r.status='paid'",
        ),
        (
            "Total delivery commission in MYR by platform.",
            "SELECT platform, SUM(commission_myr) FROM delivery_fees GROUP BY 1",
        ),
        (
            "Total delivery commission settled in March 2026.",
            "SELECT SUM(commission_myr) FROM delivery_fees WHERE settled_on BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'",
        ),
        (
            "Wasted quantity per ingredient name with its stock unit.",
            "SELECT i.ingredient_name, i.stock_uom, SUM(w.qty) FROM wastage w JOIN ingredients i USING(ingredient_id) GROUP BY 1,2",
        ),
        (
            "Cost in MYR of wasted ingredients per outlet name.",
            "SELECT o.outlet_name, ROUND(SUM(w.qty*i.cost_per_uom_myr),2) FROM wastage w JOIN ingredients i USING(ingredient_id) JOIN outlets o USING(outlet_id) GROUP BY 1",
        ),
        (
            "How many ingredients go into the recipe of Nasi Lemak Ayam?",
            "SELECT COUNT(*) FROM recipes r JOIN menu_items m USING(item_id) WHERE m.item_name='Nasi Lemak Ayam'",
        ),
        (
            "Which menu items use chicken?",
            "SELECT m.item_name FROM recipes r JOIN menu_items m USING(item_id) JOIN ingredients i USING(ingredient_id) WHERE i.ingredient_name='chicken'",
        ),
        (
            "How much rice did paid sales of single dishes consume, from recipes (ignore combos)?",
            "SELECT ROUND(SUM(l.qty*c.qty_per_portion),2) FROM receipt_lines l JOIN receipts r USING(receipt_id) JOIN recipes c USING(item_id) JOIN ingredients i USING(ingredient_id) WHERE r.status='paid' AND i.ingredient_name='rice'",
        ),
        (
            "What are the component dishes of Set Keluarga and their quantities?",
            "SELECT m.item_name, c.qty FROM combo_components c JOIN menu_items p ON p.item_id=c.combo_item_id JOIN menu_items m ON m.item_id=c.component_item_id WHERE p.item_name='Set Keluarga'",
        ),
        (
            "How many receipts were voided, per outlet name?",
            "SELECT o.outlet_name, COUNT(*) FROM receipts r JOIN outlets o USING(outlet_id) WHERE r.status='void' GROUP BY 1",
        ),
        (
            "Average paid receipt value in MYR, to two decimals.",
            "SELECT ROUND(AVG(total_myr),2) FROM receipts WHERE status='paid'",
        ),
        (
            "Paid sales in MYR per area.",
            "SELECT o.area, SUM(r.total_myr) FROM receipts r JOIN outlets o USING(outlet_id) WHERE r.status='paid' GROUP BY 1",
        ),
        (
            "Net delivery sales after commission: paid delivery receipt totals minus their commission.",
            "SELECT SUM(r.total_myr) - SUM(f.commission_myr) FROM receipts r JOIN delivery_fees f USING(receipt_id) WHERE r.status='paid' AND lower(r.channel)='delivery'",
        ),
        ("Which outlet is doing best?", ASK),
        ("How much did we make?", ASK),
        ("What is our staff cost per outlet?", REFUSE),
        ("How many customers visited Outlet Utara more than once?", REFUSE),
    ],
    "lcc": [
        (
            "How many flights were cancelled, in any capitalisation?",
            "SELECT COUNT(*) FROM flights WHERE lower(status)='cancelled'",
        ),
        (
            "How many flights arrived, counting every capitalisation?",
            "SELECT COUNT(*) FROM flights WHERE lower(status)='arrived'",
        ),
        (
            "Total delay minutes per delay code.",
            "SELECT delay_code, SUM(delay_minutes) FROM delays GROUP BY 1",
        ),
        (
            "Number of delayed flights per aircraft model.",
            "SELECT a.model, COUNT(*) FROM delays d JOIN flights f USING(flight_id) JOIN aircraft a USING(tail_no) GROUP BY 1",
        ),
        (
            "Total delay minutes by origin airport city.",
            "SELECT p.city, SUM(d.delay_minutes) FROM delays d JOIN flights f USING(flight_id) JOIN routes r USING(route_id) JOIN airports p ON p.iata=r.origin GROUP BY 1",
        ),
        (
            "Flights per destination airport code.",
            "SELECT r.destination, COUNT(*) FROM flights f JOIN routes r USING(route_id) GROUP BY 1",
        ),
        (
            "How many bookings were made through the app?",
            "SELECT COUNT(*) FROM bookings WHERE channel='app'",
        ),
        (
            "Total booking value per currency.",
            "SELECT currency, SUM(total_amount) FROM bookings GROUP BY 1",
        ),
        (
            "Total fare amount per booking currency for flown segments.",
            "SELECT b.currency, SUM(s.fare_amount) FROM segments s JOIN bookings b USING(booking_id) WHERE s.segment_status='flown' GROUP BY 1",
        ),
        (
            "Total ancillary revenue per currency and ancillary type.",
            "SELECT b.currency, a.ancillary_type, SUM(a.amount) FROM ancillaries a JOIN segments s USING(segment_id) JOIN bookings b USING(booking_id) GROUP BY 1,2",
        ),
        (
            "Total booking value converted to MYR using the latest FX rate on or before the booking date.",
            "SELECT ROUND(SUM(b.total_amount * (SELECT f.myr_rate FROM fx_to_myr f WHERE f.currency=b.currency AND f.rate_date<=CAST(b.booked_at_utc AS DATE) ORDER BY f.rate_date DESC LIMIT 1)),2) FROM bookings b",
        ),
        (
            "How many passengers were no-shows (segment count)?",
            "SELECT COUNT(*) FROM segments WHERE segment_status='no_show'",
        ),
        (
            "Load factor inputs: flown passengers per flight number, top 5.",
            "SELECT f.flight_no, COUNT(*) n FROM segments s JOIN flights f USING(flight_id) WHERE s.segment_status='flown' GROUP BY 1 ORDER BY n DESC, 1 LIMIT 5",
        ),
        (
            "How many segments were sold in each fare family name?",
            "SELECT c.fare_name, COUNT(*) FROM segments s JOIN fare_classes c USING(fare_code) GROUP BY 1",
        ),
        (
            "Which 3 captains operated the most flights (duty operating)? Give staff numbers.",
            "SELECT c.staff_no, COUNT(*) n FROM flight_crew x JOIN crew c USING(crew_id) WHERE c.rank='captain' AND x.duty='operating' GROUP BY 1 ORDER BY n DESC, 1 LIMIT 3",
        ),
        (
            "How many flights were operated by each tail number?",
            "SELECT tail_no, COUNT(*) FROM flights WHERE lower(status)<>'cancelled' GROUP BY 1",
        ),
        (
            "Scheduled departures in March 2026 (UTC).",
            "SELECT COUNT(*) FROM flights WHERE scheduled_dep_utc>=TIMESTAMP '2026-03-01' AND scheduled_dep_utc<TIMESTAMP '2026-04-01'",
        ),
        (
            "How many flights departed more than 30 minutes late?",
            "SELECT COUNT(*) FROM flights WHERE date_diff('minute', scheduled_dep_utc, actual_dep_utc)>30",
        ),
        (
            "Average number of segments per booking, two decimals.",
            "SELECT ROUND(COUNT(*)*1.0/COUNT(DISTINCT booking_id),2) FROM segments",
        ),
        (
            "Seats offered per origin airport code on flights that were not cancelled.",
            "SELECT r.origin, SUM(a.seats) FROM flights f JOIN routes r USING(route_id) JOIN aircraft a USING(tail_no) WHERE lower(f.status)<>'cancelled' GROUP BY 1",
        ),
        (
            "Total route distance flown in km by arrived flights.",
            "SELECT SUM(r.distance_km) FROM flights f JOIN routes r USING(route_id) WHERE lower(f.status)='arrived'",
        ),
        ("What was our revenue last month?", ASK),
        ("Which route is our worst?", ASK),
        ("What is our fuel cost per flight?", REFUSE),
        ("How many bags were lost in March?", REFUSE),
    ],
    "fsc": [
        (
            "How many operating flights did our own carrier MQ operate?",
            "SELECT COUNT(*) FROM operating_flights WHERE operating_carrier='MQ'",
        ),
        (
            "Operating flights per operating carrier name.",
            "SELECT c.carrier_name, COUNT(*) FROM operating_flights f JOIN carriers c ON c.carrier_code=f.operating_carrier GROUP BY 1",
        ),
        (
            "How many MQ operated flights are also sold under another carrier's code?",
            "SELECT COUNT(DISTINCT f.op_flight_id) FROM operating_flights f JOIN marketing_flights m USING(op_flight_id) WHERE f.operating_carrier='MQ' AND m.marketing_carrier<>'MQ'",
        ),
        (
            "Coupons sold per marketing carrier.",
            "SELECT m.marketing_carrier, COUNT(*) FROM coupons x JOIN marketing_flights m USING(mkt_flight_id) GROUP BY 1",
        ),
        (
            "Coupons flown per operating carrier.",
            "SELECT f.operating_carrier, COUNT(*) FROM coupons x JOIN marketing_flights m USING(mkt_flight_id) JOIN operating_flights f USING(op_flight_id) WHERE x.coupon_status='flown' GROUP BY 1",
        ),
        (
            "Total ticket sales per currency.",
            "SELECT currency, SUM(ticket_total) FROM tickets GROUP BY 1",
        ),
        (
            "Flown coupon revenue per currency.",
            "SELECT t.currency, SUM(x.coupon_fare) FROM coupons x JOIN tickets t USING(ticket_id) WHERE x.coupon_status='flown' GROUP BY 1",
        ),
        (
            "Coupon fare per cabin name and currency.",
            "SELECT b.cabin_name, t.currency, SUM(x.coupon_fare) FROM coupons x JOIN tickets t USING(ticket_id) JOIN cabins b USING(cabin_code) GROUP BY 1,2",
        ),
        (
            "How many frequent flyer members are in each tier name?",
            "SELECT t.tier_name, COUNT(*) FROM ff_members m JOIN ff_tiers t USING(tier_code) GROUP BY 1",
        ),
        (
            "Total miles posted per tier name.",
            "SELECT t.tier_name, SUM(l.miles) FROM miles_ledger l JOIN ff_members m USING(member_id) JOIN ff_tiers t USING(tier_code) GROUP BY 1",
        ),
        (
            "How many tickets were sold to frequent flyer members?",
            "SELECT COUNT(*) FROM tickets WHERE member_id IS NOT NULL",
        ),
        (
            "How many tickets are connections, meaning more than one coupon?",
            "SELECT COUNT(*) FROM (SELECT ticket_id FROM coupons GROUP BY 1 HAVING COUNT(*)>1)",
        ),
        (
            "Total cargo weight in kg per operating carrier.",
            "SELECT f.operating_carrier, SUM(a.weight_kg) FROM air_waybills a JOIN operating_flights f USING(op_flight_id) GROUP BY 1",
        ),
        (
            "Total freight charges per currency.",
            "SELECT currency, SUM(freight_charge) FROM air_waybills GROUP BY 1",
        ),
        (
            "Cargo weight accepted in March 2026 by destination airport city.",
            "SELECT p.city, SUM(a.weight_kg) FROM air_waybills a JOIN operating_flights f USING(op_flight_id) JOIN airports p ON p.iata=f.destination WHERE a.accepted_on BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' GROUP BY 1",
        ),
        (
            "Departures per origin airport code.",
            "SELECT origin, COUNT(*) FROM operating_flights GROUP BY 1",
        ),
        (
            "Commission owed to MQ as marketing carrier on flown coupons operated by others, per currency: coupon fare times the agreed commission rate.",
            "SELECT t.currency, ROUND(SUM(x.coupon_fare*p.commission_rate),2) FROM coupons x JOIN tickets t USING(ticket_id) JOIN marketing_flights m USING(mkt_flight_id) JOIN operating_flights f USING(op_flight_id) JOIN prorate_agreements p ON p.marketing_carrier=m.marketing_carrier AND p.operating_carrier=f.operating_carrier WHERE m.marketing_carrier='MQ' AND f.operating_carrier<>'MQ' AND x.coupon_status='flown' GROUP BY 1",
        ),
        (
            "How many coupons were refunded?",
            "SELECT COUNT(*) FROM coupons WHERE coupon_status='refunded'",
        ),
        (
            "Which 5 members have the most miles? Give member numbers.",
            "SELECT m.member_no, SUM(l.miles) s FROM miles_ledger l JOIN ff_members m USING(member_id) GROUP BY 1 ORDER BY s DESC, 1 LIMIT 5",
        ),
        (
            "Average block time in minutes of MQ operated flights, to one decimal.",
            "SELECT ROUND(AVG(date_diff('minute', dep_utc, arr_utc)),1) FROM operating_flights WHERE operating_carrier='MQ'",
        ),
        (
            "Tickets issued per month in 2026.",
            "SELECT month(issue_date), COUNT(*) FROM tickets WHERE year(issue_date)=2026 GROUP BY 1",
        ),
        ("What is our codeshare revenue?", ASK),
        ("Who are our most valuable passengers?", ASK),
        (
            "What is our on-time performance against schedule changes by air traffic control?",
            REFUSE,
        ),
        ("How much did we pay in airport landing fees?", REFUSE),
    ],
}
