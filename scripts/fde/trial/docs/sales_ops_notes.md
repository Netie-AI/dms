# Sales operations notes

- cust_mst is the customer list. cust_grp_cd: HTL hotel, CAF cafe, CTR caterer, RTL reseller.
- state_txt is typed by hand, so one state appears several ways (KL, W.P. Kuala Lumpur, K.Lumpur are all Kuala Lumpur; Sel is Selangor; Pulau Pinang and P. Pinang are Penang; Johore is Johor; SG is Singapore).
- Every salesman has a code (emp_mst.salesman_cd) and it is written on the invoice (sls_hdr.salesman_cd). A few walk-in invoices have none.
- sls_hdr is the document header, sls_ln its lines. An invoice number joins them.
- SVC-DEL lines are delivery charges. They are real sales but not goods, so they have no item master row and no cost.
- Items are in item_mst, each in one category (item_cat). std_cost is our standard cost per unit in RM.
- Gross margin = net sales of goods minus quantity times std_cost, credit notes subtracting both. Delivery charges are left out of margin.
- Targets per salesman per month are kept in the salesman_targets_2026 workbook. The sales budget per category per month is in sales_budget_2026. Both are RM before tax. Category names in the budget workbook are typed loosely.
