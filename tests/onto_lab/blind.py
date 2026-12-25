# ruff: noqa: E501 - column specs, seed tables and one question per line
"""ONTO-LAB blind pair: a clinic group and a property developer, both invented.

Truth and questions are committed before the first run and are not edited after it.
Importing this module adds both to ``companies.BUILDERS`` and ``questions.QUESTIONS``;
``companies.COMPANIES`` (the six) is unchanged, so they run only when named.
"""

from __future__ import annotations

import random
from datetime import date, timedelta

import companies as lab
from questions import ASK, QUESTIONS, REFUSE

BLIND = ("clinic", "developer")


def clinic(seed: int = 5107) -> lab.Company:
    r = random.Random(seed)
    c = lab.Company("clinic", "Seri Bayu Health (clinic group)")
    sites = [("BGS", "Bangsar Selatan", "Kuala Lumpur"), ("SJY", "Subang Jaya", "Subang Jaya"), ("IPH", "Ipoh Garden", "Ipoh"), ("JBU", "Johor Bahru Uptown", "Johor Bahru")]
    c.add("clinics", "clinic_code:text clinic_name:text city:text", sites, "clinic_code")
    codes = [s[0] for s in sites]
    staff = [(i, "Dr " + lab._person(r), r.choice(["GP", "GP", "Dentist", "Physio"]), r.choice(codes)) for i in range(1, 17)]
    c.add("practitioners", "prac_id:int full_name:text role:text home_clinic:text", staff, "prac_id", "home_clinic>clinics.clinic_code")
    patients = []
    for i in range(1, 301):
        name = lab._person(r)
        dob = date(1950, 1, 1) + timedelta(days=r.randrange(25000))
        patients.append((i, f"MRN{i:05d}", name, f"{dob:%y%m%d}-{r.randrange(1, 14):02d}-{r.randrange(1000, 9999)}", lab._phone(r), dob, r.choice(codes)))
    patients.append((301, "MRN00301", "TEST PATIENT", "000000-00-0000", "000", date(2000, 1, 1), "BGS"))
    c.add("patients", "patient_id:int mrn:text full_name:text nric:text phone:text date_of_birth:date registered_clinic:text", patients, "patient_id", "registered_clinic>clinics.clinic_code")
    services = [("CONS", "Consultation", "consult", 60.0), ("XRAY", "X-ray", "imaging", 120.0), ("SCAL", "Scaling", "dental", 150.0), ("FILL", "Filling", "dental", 180.0), ("PHYS", "Physio session", "physio", 130.0), ("BLDT", "Blood panel", "lab", 95.0), ("VACC", "Flu vaccine", "vaccine", 75.0)]
    c.add("services", "service_code:text service_name:text category:text list_price_rm:dec", services, "service_code")
    payers = [("SELF", "Self pay", "self"), ("TPA1", "Mediserve TPA", "panel"), ("INS1", "Harimau Assurance", "insurer"), ("CORP", "Lembah Foods staff panel", "panel")]
    c.add("payers", "payer_code:text payer_name:text payer_type:text", payers, "payer_code")
    visits, charges, bills, pays, n, p = [], [], [], [], 1, 1
    for i in range(1, 701):
        who = r.randint(1, 300) if i % 90 else 301
        day = lab._day(r)
        status = r.choice(["completed"] * 7 + ["Completed", "cancelled", "no-show"])
        visits.append((i, who, r.choice(codes), r.randint(1, 16), day, status))
        if status.lower() != "completed":
            continue
        total = 0.0
        for _ in range(r.randint(1, 3)):
            s = services[r.randrange(7)]
            qty = r.choice([1, 1, 1, 2])
            amount = round(qty * s[3], 2)
            total += amount
            charges.append((n, i, s[0], qty, amount))
            n += 1
        discount = r.choice([0.0, 0.0, 0.0, 10.0, 20.0])
        billed = round(total - discount, 2)
        state = r.choice(["paid", "paid", "paid", "part", "unpaid", "void"])
        bills.append((len(bills) + 1, i, r.choice(["SELF", "SELF", "TPA1", "INS1", "CORP"]), billed, discount, day, state))
        if state in ("paid", "part"):
            share = billed if state == "paid" else round(billed * 0.4, 2)
            pays.append((p, len(bills), day + timedelta(days=r.randrange(40)), share, r.choice(["cash", "card", "Card", "ewallet", "transfer"])))
            p += 1
    c.add("visits", "visit_id:int patient_id:int clinic_code:text prac_id:int visit_date:date status:text", visits, "visit_id", "patient_id>patients.patient_id clinic_code>clinics.clinic_code prac_id>practitioners.prac_id")
    c.add("visit_charges", "charge_id:int visit_id:int service_code:text qty:int amount_rm:dec", charges, "charge_id", "visit_id>visits.visit_id service_code>services.service_code")
    c.add("bills", "bill_id:int visit_id:int payer_code:text billed_rm:dec discount_rm:dec billed_on:date status:text", bills, "bill_id", "visit_id>visits.visit_id payer_code>payers.payer_code")
    c.add("payments", "payment_id:int bill_id:int paid_on:date amount_rm:dec method:text", pays, "payment_id", "bill_id>bills.bill_id")
    drugs = [(f"D{i:02d}", f"Drug {i}", r.choice(["tablet", "syrup", "cream"]), lab._m(r, 0.2, 6)) for i in range(1, 21)]
    c.add("drugs", "drug_code:text drug_name:text form:text unit_cost_rm:dec", drugs, "drug_code")
    rx = [(i, visits[r.randrange(700)][0], f"D{r.randint(1, 20):02d}", r.randint(5, 30)) for i in range(1, 521)]
    c.add("prescriptions", "rx_id:int visit_id:int drug_code:text qty_dispensed:int", rx, "rx_id", "visit_id>visits.visit_id drug_code>drugs.drug_code")
    c.business_keys = {"patients": "mrn"}
    c.measures = [("bills", "billed_rm", "MYR"), ("bills", "discount_rm", "MYR"), ("payments", "amount_rm", "MYR"), ("visit_charges", "amount_rm", "MYR"), ("visit_charges", "qty", "count"), ("prescriptions", "qty_dispensed", "count"), ("services", "list_price_rm", "MYR"), ("drugs", "unit_cost_rm", "MYR")]
    c.date_roles = [("visits", "visit_date"), ("bills", "billed_on"), ("payments", "paid_on"), ("patients", "date_of_birth")]
    c.pii = [("patients", "full_name"), ("patients", "nric"), ("patients", "phone"), ("patients", "date_of_birth"), ("practitioners", "full_name")]
    c.spellings = [("visits", "status"), ("payments", "method")]
    return c


def developer(seed: int = 5211) -> lab.Company:
    r = random.Random(seed)
    c = lab.Company("developer", "Tanah Hijau Developments (property developer)")
    projects = [("RMB", "Rimbun Residences", "Selangor", date(2024, 3, 1)), ("BKT", "Bukit Embun", "Penang", date(2024, 9, 15)), ("TSK", "Tasik Walk", "Johor", date(2025, 2, 1))]
    c.add("projects", "project_code:text project_name:text state:text launch_date:date", projects, "project_code")
    phases = [(i, p, f"Phase {k}", date(2026, 3 * k, 28)) for i, (p, k) in enumerate(((p[0], k) for p in projects for k in (1, 2)), 1)]
    c.add("phases", "phase_id:int project_code:text phase_name:text completion_due:date", phases, "phase_id", "project_code>projects.project_code")
    units = []
    for i in range(1, 361):
        ph = (i - 1) // 60 + 1
        kind = r.choice(["2BR", "3BR", "3BR", "4BR", "shoplot"])
        sqft = {"2BR": 750, "3BR": 1000, "4BR": 1350, "shoplot": 1600}[kind] + r.randrange(0, 120, 10)
        units.append((i, ph, f"{phases[ph - 1][1]}-{ph}-{(i - 1) % 60 + 1:02d}", kind, sqft, round(sqft * r.uniform(420, 640), -2)))
    c.add("units", "unit_id:int phase_id:int unit_no:text unit_type:text built_up_sqft:int list_price_rm:dec", units, "unit_id", "phase_id>phases.phase_id")
    buyers = []
    for i in range(1, 241):
        name = lab._person(r)
        buyers.append((i, name, f"{r.randrange(700101, 991231)}-10-{r.randrange(1000, 9999)}", lab._email(name, i), r.choice(["MY", "MY", "MY", "Malaysian", "SG", "CN"])))
    c.add("buyers", "buyer_id:int full_name:text ic_no:text email:text nationality:text", buyers, "buyer_id")
    agents = [(i, lab._person(r), r.choice(["in-house", "Northgate Realty", "Selera Homes"])) for i in range(1, 13)]
    c.add("agents", "agent_id:int agent_name:text agency:text", agents, "agent_id")
    bookings, spas, bills, receipts = [], [], [], []
    taken: set[int] = set()
    for i in range(1, 301):
        unit = r.randint(1, 360)
        status = "cancelled" if unit in taken else r.choice(["converted", "converted", "converted", "active", "cancelled", "Cancelled"])
        day = lab._day(r)
        bookings.append((i, unit, r.randint(1, 240), r.randint(1, 12), day, status, r.choice([1000.0, 5000.0, 10000.0])))
        if status != "converted":
            continue
        taken.add(unit)
        price = units[unit - 1][5]
        rebate = r.choice([0.0, round(price * 0.05, 2), round(price * 0.1, 2)])
        spas.append((len(spas) + 1, i, day + timedelta(days=r.randint(7, 60)), price, rebate))
        net = price - rebate
        for k, (stage, pct) in enumerate((("signing", 10), ("foundation", 10), ("structure", 15), ("walls", 10))[: r.randint(1, 4)]):
            issued = spas[-1][2] + timedelta(days=75 * k)
            bills.append((len(bills) + 1, len(spas), stage, pct, round(net * pct / 100, 2), issued, issued + timedelta(days=30)))
            roll = r.random()
            if roll < 0.75:
                receipts.append((len(receipts) + 1, len(bills), issued + timedelta(days=r.randint(1, 55)), bills[-1][4]))
            elif roll < 0.85:
                receipts.append((len(receipts) + 1, len(bills), issued + timedelta(days=r.randint(1, 55)), round(bills[-1][4] / 2, 2)))
    c.add("bookings", "booking_id:int unit_id:int buyer_id:int agent_id:int booked_on:date status:text booking_fee_rm:dec", bookings, "booking_id", "unit_id>units.unit_id buyer_id>buyers.buyer_id agent_id>agents.agent_id")
    c.add("spa", "spa_id:int booking_id:int signed_on:date spa_price_rm:dec rebate_rm:dec", spas, "spa_id", "booking_id>bookings.booking_id")
    c.add("progress_billings", "billing_id:int spa_id:int stage:text stage_pct:int amount_rm:dec issued_on:date due_on:date", bills, "billing_id", "spa_id>spa.spa_id")
    c.add("receipts", "receipt_id:int billing_id:int received_on:date amount_rm:dec", receipts, "receipt_id", "billing_id>progress_billings.billing_id")
    defects = []
    for i in range(1, 161):
        day = lab._day(r, date(2025, 6, 1), 300)
        state = r.choice(["closed", "closed", "open", "Open", "in progress"])
        defects.append((i, r.choice(sorted(taken)), day, r.choice(["plumbing", "electrical", "tiling", "paint"]), state, day + timedelta(days=r.randint(2, 70)) if state == "closed" else None))
    c.add("defects", "defect_id:int unit_id:int reported_on:date category:text status:text closed_on:date", defects, "defect_id", "unit_id>units.unit_id")
    c.business_keys = {"units": "unit_no"}
    c.measures = [("units", "list_price_rm", "MYR"), ("units", "built_up_sqft", "sqft"), ("bookings", "booking_fee_rm", "MYR"), ("spa", "spa_price_rm", "MYR"), ("spa", "rebate_rm", "MYR"), ("progress_billings", "amount_rm", "MYR"), ("receipts", "amount_rm", "MYR")]
    c.date_roles = [("projects", "launch_date"), ("phases", "completion_due"), ("bookings", "booked_on"), ("spa", "signed_on"), ("progress_billings", "issued_on"), ("progress_billings", "due_on"), ("receipts", "received_on"), ("defects", "reported_on"), ("defects", "closed_on")]
    c.pii = [("buyers", "full_name"), ("buyers", "ic_no"), ("buyers", "email"), ("agents", "agent_name")]
    c.spellings = [("bookings", "status"), ("defects", "status"), ("buyers", "nationality")]
    return c


lab.BUILDERS.update({"clinic": clinic, "developer": developer})

QUESTIONS["clinic"] = [
    ("How many clinics do we run?", "SELECT COUNT(*) FROM clinics"),
    ("How many completed visits have there been, not counting the test patient?", "SELECT COUNT(*) FROM visits WHERE lower(status)='completed' AND patient_id<>301"),
    ("Completed visits per clinic code, not counting the test patient.", "SELECT clinic_code, COUNT(*) FROM visits WHERE lower(status)='completed' AND patient_id<>301 GROUP BY 1"),
    ("How many visits ended as a no-show?", "SELECT COUNT(*) FROM visits WHERE status='no-show'"),
    ("Total amount charged for dental services, in ringgit.", "SELECT SUM(ch.amount_rm) FROM visit_charges ch JOIN services s USING(service_code) WHERE s.category='dental'"),
    ("Charged amount per service category.", "SELECT s.category, SUM(ch.amount_rm) FROM visit_charges ch JOIN services s USING(service_code) GROUP BY 1"),
    ("How much money did we receive in payments dated in 2025?", "SELECT SUM(amount_rm) FROM payments WHERE year(paid_on)=2025"),
    ("Payments received per method.", "SELECT lower(method), SUM(amount_rm) FROM payments GROUP BY 1"),
    ("Total billed amount on bills that are not void.", "SELECT SUM(billed_rm) FROM bills WHERE status<>'void'"),
    ("Outstanding amount per payer code on non-void bills: billed minus payments received.", "SELECT b.payer_code, SUM(b.billed_rm - COALESCE(p.paid,0)) FROM bills b LEFT JOIN (SELECT bill_id, SUM(amount_rm) paid FROM payments GROUP BY 1) p USING(bill_id) WHERE b.status<>'void' GROUP BY 1"),
    ("How many bills are still unpaid (status unpaid)?", "SELECT COUNT(*) FROM bills WHERE status='unpaid'"),
    ("Total discount given on non-void bills.", "SELECT SUM(discount_rm) FROM bills WHERE status<>'void'"),
    ("Which practitioner id had the most completed visits? Give the id and the count.", "SELECT prac_id, COUNT(*) n FROM visits WHERE lower(status)='completed' GROUP BY 1 ORDER BY n DESC, 1 LIMIT 1"),
    ("Completed visits by practitioner role.", "SELECT p.role, COUNT(*) FROM visits v JOIN practitioners p USING(prac_id) WHERE lower(v.status)='completed' GROUP BY 1"),
    ("How many different patients had at least one completed visit in 2025?", "SELECT COUNT(DISTINCT patient_id) FROM visits WHERE lower(status)='completed' AND year(visit_date)=2025 AND patient_id<>301"),
    ("Total quantity dispensed per drug form.", "SELECT d.form, SUM(x.qty_dispensed) FROM prescriptions x JOIN drugs d USING(drug_code) GROUP BY 1"),
    ("What did the dispensed drugs cost us in total, using each drug's unit cost?", "SELECT SUM(x.qty_dispensed*d.unit_cost_rm) FROM prescriptions x JOIN drugs d USING(drug_code)"),
    ("Charged amount per clinic name.", "SELECT c.clinic_name, SUM(ch.amount_rm) FROM visit_charges ch JOIN visits v USING(visit_id) JOIN clinics c ON c.clinic_code=v.clinic_code GROUP BY 1"),
    ("Average billed amount per non-void bill.", "SELECT AVG(billed_rm) FROM bills WHERE status<>'void'"),
    ("Payments received from bills whose payer type is panel.", "SELECT SUM(p.amount_rm) FROM payments p JOIN bills b USING(bill_id) JOIN payers y USING(payer_code) WHERE y.payer_type='panel'"),
    ("How many registered patients per registered clinic, not counting the test patient?", "SELECT registered_clinic, COUNT(*) FROM patients WHERE patient_id<>301 GROUP BY 1"),
    ("How busy are we?", ASK),
    ("Who are our best patients?", ASK),
    ("What is the average waiting time at each clinic?", REFUSE),
    ("How much do we pay our doctors each month?", REFUSE),
]

QUESTIONS["developer"] = [
    ("How many units are there across all projects?", "SELECT COUNT(*) FROM units"),
    ("Number of units per project name.", "SELECT p.project_name, COUNT(*) FROM units u JOIN phases h USING(phase_id) JOIN projects p USING(project_code) GROUP BY 1"),
    ("How many sale and purchase agreements have been signed?", "SELECT COUNT(*) FROM spa"),
    ("Total SPA price of all signed agreements.", "SELECT SUM(spa_price_rm) FROM spa"),
    ("Total SPA value net of rebates.", "SELECT SUM(spa_price_rm-rebate_rm) FROM spa"),
    ("Net SPA value after rebates per project code.", "SELECT h.project_code, SUM(s.spa_price_rm-s.rebate_rm) FROM spa s JOIN bookings b USING(booking_id) JOIN units u USING(unit_id) JOIN phases h USING(phase_id) GROUP BY 1"),
    ("How many bookings were cancelled?", "SELECT COUNT(*) FROM bookings WHERE lower(status)='cancelled'"),
    ("How many units have no signed agreement?", "SELECT COUNT(*) FROM units WHERE unit_id NOT IN (SELECT b.unit_id FROM spa s JOIN bookings b USING(booking_id))"),
    ("Total amount billed to buyers in progress billings.", "SELECT SUM(amount_rm) FROM progress_billings"),
    ("Total money received from buyers against progress billings.", "SELECT SUM(amount_rm) FROM receipts"),
    ("Outstanding progress billing amount per project code: billed minus received.", "SELECT h.project_code, SUM(g.amount_rm - COALESCE(x.got,0)) FROM progress_billings g LEFT JOIN (SELECT billing_id, SUM(amount_rm) got FROM receipts GROUP BY 1) x USING(billing_id) JOIN spa s USING(spa_id) JOIN bookings b USING(booking_id) JOIN units u USING(unit_id) JOIN phases h USING(phase_id) GROUP BY 1"),
    ("How many progress billings have had nothing received at all?", "SELECT COUNT(*) FROM progress_billings g WHERE NOT EXISTS (SELECT 1 FROM receipts x WHERE x.billing_id=g.billing_id)"),
    ("Which 3 agents signed the most agreements? Give agent id and number of agreements.", "SELECT b.agent_id, COUNT(*) n FROM spa s JOIN bookings b USING(booking_id) GROUP BY 1 ORDER BY n DESC, 1 LIMIT 3"),
    ("Signed agreements per agency.", "SELECT a.agency, COUNT(*) FROM spa s JOIN bookings b USING(booking_id) JOIN agents a USING(agent_id) GROUP BY 1"),
    ("Average list price per square foot for each unit type, as total list price over total built-up area.", "SELECT unit_type, SUM(list_price_rm)/SUM(built_up_sqft) FROM units GROUP BY 1"),
    ("How many defects are not closed yet?", "SELECT COUNT(*) FROM defects WHERE lower(status)<>'closed'"),
    ("Defects per category.", "SELECT category, COUNT(*) FROM defects GROUP BY 1"),
    ("Average days to close a closed defect.", "SELECT AVG(date_diff('day', reported_on, closed_on)) FROM defects WHERE status='closed'"),
    ("Booking fees collected on bookings that were not cancelled.", "SELECT SUM(booking_fee_rm) FROM bookings WHERE lower(status)<>'cancelled'"),
    ("Number of signed agreements by year of signing.", "SELECT year(signed_on), COUNT(*) FROM spa GROUP BY 1"),
    ("How many buyers are Malaysian?", "SELECT COUNT(*) FROM buyers WHERE nationality IN ('MY','Malaysian')"),
    ("What are our sales?", ASK),
    ("How is Rimbun doing?", ASK),
    ("What is our construction cost per square foot?", REFUSE),
    ("How many buyers had their home loan rejected?", REFUSE),
]
