# Warehouse and purchasing SOP

- Purchase orders: po_hdr and po_ln. Status O open, C complete, X cancelled. A cancelled order is never counted in purchase value.
- po_ln.unit_cost is in the order's currency (po_hdr.ccy). Convert at the month of the order date.
- Goods received notes: grn, one row per item received, with the warehouse (wh_cd: PJ, PG, JB).
- Stock movements: stk_mov. mov_type IN (receipt), OUT (sale), ADJ (count adjustment). qty is already signed, so stock on hand is the plain sum of qty.
- Supplier bills: ap_inv. Suppliers: supp_mst.
