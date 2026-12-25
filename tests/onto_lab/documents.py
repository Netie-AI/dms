# ruff: noqa: E501 - prose handbooks
"""ONTO-LAB: each invented company's handbook, and what a steward should take from it.

The handbook is all the Sonnet steward sees of the business besides the drafted
items and the table and column names. ``DEFINITIONS`` is (table, words an
approved item about that table must carry). ``SYNONYMS`` is (word, table). Both
are what the handbook states, written here by its author. No handbook defines a
term that a lab question expects to be asked back.
"""

from __future__ import annotations

HANDBOOK: dict[str, str] = {
    "warehouse": """Northbay Fulfilment handbook. We store and ship goods for client companies from two hubs, PTK (Port Klang) and SNA (Senai).
A SKU is what we call an item. A shipment order is an outbound order. A tote position or location is a bin.
Stock on hand is bin stock, always counted in the item's base unit. Order lines may be in EA or CTN; a carton converts with the item's own qty_in_base.
Each hub writes the same item with its own SKU code; warehouse_skus maps them to one item.
Serial status is typed by hand: in_stock and IN STOCK mean the same thing, in stock. A cancelled order has status Cancelled.
Handling fees are in the client's billing currency.""",
    "saas": """Quillstack handbook. We sell seats of a B2B tool. A tenant is a customer account; the team also says workspace.
An active seat is a seat assignment with no released date. The current plan of a tenant is its latest subscription change by effective date.
Unpaid invoice: paid_date is empty. An invoice paid late has paid_date after due_date.
Login events are logged as login or Login; both count. Invoice amounts are in the invoice currency; fx_rates gives the monthly rate to USD.
Email and full name of users are personal data.""",
    "startup": """Pokok Labs notes. We keep everything in spreadsheets. A client is a customer. A sales rep is a team member.
The customer list has one row typed by us for testing, custID C999; never count it as a customer.
Order status is typed by hand: paid, PAID and 'Paid ' all mean paid; test means a trial entry, not a real order.
City: KL, kl and Kuala Lumpur are the same city; PG is Penang. Team sales is also typed Sales.
Payments point at an order number or an invoice number; the type column says which. Dates are typed as text in several formats. All money is in ringgit (MYR).
Customer name, email and phone, and staff names, are personal data.""",
    "fnb": """Dapur Lima Rasa handbook. Five outlets. A bill or ticket is a receipt. A dish is a menu item. A branch is an outlet.
We open late: a sale after midnight belongs to the previous business date (business_date), not the calendar date of sold_at.
A void receipt is not a sale; count only paid receipts in sales. Delivery is typed delivery or Delivery.
Set Keluarga is a combo made of component dishes. Wastage quantity is in the ingredient's stock unit; its cost is quantity times cost per unit.
Delivery platforms take a commission per receipt. Money is MYR.""",
    "lcc": """Zephyrjet handbook. A sector or leg is a flight. A PNR or reservation is a booking. Add-ons such as baggage, meal and seat are ancillaries.
Flight status is written arrived, ARRIVED or cancelled; arrived in any case means arrived. Times are stored in UTC.
A segment is one passenger on one flight; segment status flown means the passenger travelled, no_show means they did not.
Booking, fare and ancillary amounts are in the booking's currency; fx_to_myr gives rates to ringgit by date.
Passenger name, date of birth, passport and email, and crew names, are personal data.""",
    "fsc": """Meridian Straits Airways handbook. We are carrier MQ. A codeshare is a flight we operate that another carrier also sells, or the reverse.
The operating carrier flies the aircraft; the marketing carrier sells the flight number. A coupon is one flight on a ticket. FFP member means a frequent flyer member. AWB is an air waybill, our cargo document.
Flown revenue counts coupons with status flown; refunded coupons are refunds. Block time is arrival minus departure in minutes.
Commission on a codeshare coupon is coupon fare times the commission rate agreed between the marketing and operating carrier.
Member names, emails and passenger names are personal data.""",
    "clinic": """Seri Bayu Health handbook. A branch is a clinic. A doctor or clinician is a practitioner. A consultation record is a visit. An invoice is a bill.
A visit counts only when its status is completed (also typed Completed). Patient 301 is a system test patient and is never counted.
A void bill was raised in error and is never counted. Outstanding on a bill is billed_rm minus the payments received against it.
Panel payers are payer type panel. Payment method card is also typed Card. All money is ringgit.
Patient name, NRIC, phone and date of birth, and practitioner names, are personal data.""",
    "developer": """Tanah Hijau Developments handbook. An SPA is the signed sale and purchase agreement. A purchaser is a buyer. A negotiator is an agent.
Net SPA value is the SPA price minus the rebate. A booking is cancelled when its status is cancelled in any capitalisation.
Collections are receipts against progress billings; outstanding is billed minus received.
A defect is open until its status is closed (open, Open and in progress are not closed). Nationality MY and Malaysian both mean Malaysian.
Buyer name, IC number and email, and agent names, are personal data.""",
}

#: (table, words). An approved item about ``table`` must carry every word.
DEFINITIONS: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    "warehouse": [("bin_stock", ("base",)), ("item_uoms", ("qty_in_base",)), ("serials", ("in stock",)), ("outbound_orders", ("cancelled",)), ("outbound_lines", ("currency",))],
    "saas": [("seat_assignments", ("released",)), ("subscription_changes", ("latest",)), ("invoices", ("paid_date",)), ("usage_events", ("login",))],
    "startup": [("customerList", ("c999",)), ("Orders", ("paid",)), ("Orders", ("test",)), ("customerList", ("kuala lumpur",)), ("payments", ("type",))],
    "fnb": [("receipts", ("business",)), ("receipts", ("void",)), ("receipts", ("delivery",)), ("wastage", ("unit",))],
    "lcc": [("flights", ("arrived",)), ("segments", ("flown",)), ("bookings", ("currency",)), ("flights", ("utc",))],
    "fsc": [("coupons", ("flown",)), ("marketing_flights", ("market",)), ("operating_flights", ("arriv",)), ("prorate_agreements", ("commission",))],
    "clinic": [("visits", ("completed",)), ("patients", ("test",)), ("bills", ("void",)), ("bills", ("payment",)), ("payers", ("panel",))],
    "developer": [("spa", ("rebate",)), ("bookings", ("cancel",)), ("receipts", ("billing",)), ("defects", ("closed",)), ("buyers", ("malaysian",))],
}

SYNONYMS: dict[str, list[tuple[str, str]]] = {
    "warehouse": [("sku", "items"), ("shipment", "outbound_orders"), ("location", "bins")],
    "saas": [("workspace", "tenants"), ("account", "tenants")],
    "startup": [("client", "customerList"), ("sales rep", "teamMembers")],
    "fnb": [("bill", "receipts"), ("ticket", "receipts"), ("dish", "menu_items"), ("branch", "outlets")],
    "lcc": [("sector", "flights"), ("leg", "flights"), ("pnr", "bookings"), ("reservation", "bookings")],
    "fsc": [("ffp member", "ff_members"), ("awb", "air_waybills")],
    "clinic": [("branch", "clinics"), ("doctor", "practitioners"), ("clinician", "practitioners"), ("invoice", "bills")],
    "developer": [("purchaser", "buyers"), ("negotiator", "agents")],
}
