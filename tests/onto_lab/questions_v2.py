# ruff: noqa: E501 - one gold SQL per line
"""ONTO-LAB gold, version 2. Version 1 (``questions.py``) is unchanged and still reported.

Two faults in version 1: it adds stock kept in EA to stock kept in KG (one figure
per unit is the only true answer), and it counts orders the startup handbook
(``documents.py``) calls trial entries, not real orders. Only those gold rows differ.
"""

from __future__ import annotations

_REAL = "WITH real_orders AS (SELECT * FROM Orders WHERE lower(trim(Status))<>'test'), "
_REAL += "lines AS (SELECT * FROM orderItems WHERE order_no IN (SELECT orderNo FROM real_orders)) "
_STOCK = "FROM bin_stock s JOIN bins b USING(bin_id) JOIN lots l USING(lot_id) JOIN items i USING(item_id) "

V2: dict[str, dict[int, str]] = {
    "warehouse": {
        1: f"SELECT i.base_uom, SUM(s.qty_base) {_STOCK}GROUP BY 1",
        2: f"SELECT b.wh_code, i.base_uom, SUM(s.qty_base) {_STOCK}GROUP BY 1, 2",
        4: f"SELECT c.client_name, i.base_uom, SUM(s.qty_base) {_STOCK}JOIN clients c USING(client_id) GROUP BY 1, 2",
        5: f"SELECT i.base_uom, SUM(s.qty_base) {_STOCK}WHERE b.bin_type='quarantine' GROUP BY 1",
        10: "SELECT i.base_uom, SUM(l.qty*u.qty_in_base) FROM outbound_lines l JOIN outbound_orders o USING(order_id) JOIN item_uoms u ON u.item_id=l.item_id AND u.uom=l.uom JOIN items i ON i.item_id=l.item_id WHERE o.status='shipped' GROUP BY 1",
    },
    "startup": {
        5: _REAL + "SELECT c.custName, SUM(o.total_rm) t FROM real_orders o JOIN customerList c ON c.custID=o.cust_id GROUP BY c.custID, c.custName ORDER BY t DESC LIMIT 5",
        6: _REAL + "SELECT m.fullName, SUM(o.total_rm) FROM real_orders o JOIN teamMembers m ON m.memberId=o.salesRepId GROUP BY m.memberId, m.fullName",
        7: _REAL + "SELECT COUNT(*) FROM real_orders WHERE coalesce(try_strptime(OrderDate,'%Y-%m-%d'), try_strptime(OrderDate,'%d/%m/%Y'), try_strptime(OrderDate,'%-d %b %Y')) BETWEEN '2025-01-01' AND '2025-12-31'",
        9: _REAL + "SELECT COUNT(*) FROM real_orders o WHERE NOT EXISTS (SELECT 1 FROM invoice_tracker i WHERE i.orderRef=o.orderNo)",
        15: _REAL + "SELECT DISTINCT v.customer_code FROM SalesVisits v WHERE v.customer_code<>'C999' AND v.customer_code NOT IN (SELECT cust_id FROM real_orders)",
        16: _REAL + "SELECT COUNT(DISTINCT ProductCode) FROM lines",
        17: _REAL + "SELECT ProductCode, SUM(Qty*unitPrice) v FROM lines GROUP BY 1 ORDER BY v DESC LIMIT 3",
        20: _REAL + "SELECT CASE WHEN c.City IN ('KL','kl','Kuala Lumpur') THEN 'Kuala Lumpur' WHEN c.City IN ('PG','Penang') THEN 'Penang' ELSE c.City END city, COUNT(*) FROM real_orders o JOIN customerList c ON c.custID=o.cust_id GROUP BY 1",
    },
}
