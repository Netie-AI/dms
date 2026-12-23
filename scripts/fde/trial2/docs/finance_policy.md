# Sinar Angkat - Finance policy

Owner: Nadia Karim, Finance Manager.

- Reporting currency is ringgit (RM). A Singapore dollar bill is converted at the rate of the month of its own bill date (table fx, month_key, to_myr).
- "Revenue" or "sales" means rent, transport and damage charges before SST, on POSTED bills, less posted credit notes. Deposits are refundable and are never revenue. DRAFT and VOID bills are never counted.
- Credit notes are bills with kind CRN. Their amounts are positive numbers and ref_bill names the invoice they reduce.
- SST is the sst column on each line. "Including tax" means amount plus sst.
- Outstanding on an invoice = all its lines with SST (deposit lines included), less payments against it, less posted credit notes that refer to it. Only posted invoices are owed. Overdue means past due_on.
- Month end for current reporting is 31 October 2026. The books are not closed beyond that date.
- Never add ringgit and Singapore dollars together without converting.
- Collections are payments by paid_on date. A payment is in the currency of its bill.
- Payroll figures are reported by department or depot only. Staff names, IC numbers, salaries, and customer contact names and phone numbers are personal data.
