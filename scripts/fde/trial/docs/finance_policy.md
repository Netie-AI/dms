# Kelopak Hospitality Supplies - Finance policy (FY2026)

Owner: Farah Idris, Finance Lead.

- Reporting currency is ringgit (RM). A foreign document is converted at the monthly rate of the month of its own document date (table fx_mth: one rate per currency per month, rate_to_myr).
- "Sales" or "revenue" means NET SALES BEFORE SERVICE TAX: invoice line amounts (already after line discount) minus credit note line amounts. Void documents (status V) are never counted. Posted is status P.
- Credit notes are stored in sls_hdr with doc_type CN. Their amounts are positive numbers. ref_inv_no names the invoice they reduce.
- Service tax is tax_amt on each line. "Including tax" means line_amt plus tax_amt.
- Outstanding on an invoice = line_amt plus tax, less money allocated to it (rcpt_alloc), less credit notes (with tax) that refer to it. Void invoices owe nothing. Overdue = outstanding and past due_dt. Month end for this year's reporting is 30 November 2026.
- Never add different currencies together without converting.
- Collections are money received (rcpt), by receipt date.
- Payroll cost to the company is gross pay plus employer EPF (gross_pay + epf_er).
- Unpaid supplier bills are ap_inv rows with paid_flg N.
- Personal data (names of staff and contact people, phone, e-mail, IC numbers, salaries, bank accounts) is not to be shown in reports unless HR or Finance asks for a named purpose.
