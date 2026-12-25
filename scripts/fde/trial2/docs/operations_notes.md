# Sinar Angkat - Depot operations notes

Owner: Operations Manager.

- A machine is "out on hire" on a date when a hire line for it has on_hire on or before that date and off_hire either empty or on or after it, and the hire is not cancelled (hire_status CANC).
- An empty off_hire means the machine is still on site.
- The active fleet is equipment with no disposed_on date.
- Utilisation for a period is days on hire divided by days in the period times machines in the active fleet.
- A work order with no closed_on is still open. SERVICE is planned maintenance; REPAIR is a breakdown.
- The revenue budget workbook is by depot and month, for 2026. Its depot spellings are informal: "B'worth" is Butterworth, "SHAH ALAM HQ" is Shah Alam.
- A hire belongs to the depot on the hire record, and its sales representative is the staff member in rep_id.
