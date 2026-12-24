# Demo: ten money questions for a trading or distribution firm

All data here is **invented** by `scripts/fde/rehearsal_client.py` (a made-up company,
"Teguh Distribution", seed 7). No customer data. Say so in the first minute.

## What to say

One place that connects your systems, answers across them, runs the shared Excel as a small
app and repeats the reports you now do by hand. Today's demo shows the first two, and the
answers coming out as Excel.

## Set up (the day before, about 15 minutes)

This is the rehearsal rig, **not a customer install**: sign-in is off, the engine is a
private build and the AI model is reached through a stand-in. Everything listens on the
machine itself only.

1. On the Docker host, check out this repo and start a CLI shim on a loopback port.
2. ```
   export REHEARSAL_FLAGS="DMS_SPACE_KNOWLEDGE=1 DMS_GROUND_DEFS=1 REHEARSAL_SEED=7"
   sh scripts/fde/rehearsal.sh up
   for s in seed provision connect excel ontology steward score; do
     sh scripts/fde/rehearsal.sh step $s
   done
   ```
3. Run the pack once and read every answer before anyone sees it:
   `sh scripts/fde/rehearsal.sh step pack 1`

`rehearsal.sh all` moves earlier databases aside first. `up` does not.

## The ten questions, and what the sheet says

| # | Ask | A right answer shows |
|---|---|---|
| 1 | How much did we bill in total in 2025, in ringgit? | MYR 32,230,809.22, void invoices left out, rate by invoice month |
| 2 | Who owes us the most right now? Top 5 customers, ringgit invoices only, as at 30 June 2026. | Cahaya Jaya Hardware 131,093.69; Perdana Permata Supplies 129,854.49; Bestari Utama Engineering 124,631.11; Utama Murni Trading 120,509.64; Kencana Kencana Supplies 116,985.09 |
| 3 | Berapa jumlah bayaran yang kita terima daripada pelanggan dari Januari hingga Jun 2026? | MYR 3,903,504.71; SGD 1,396,826.48; USD 536,002.37 (plus receipts not applied to any invoice, shown apart) |
| 4 | How many of our customers are in Selangor? | 13 |
| 5 | As of 30 June 2026, how much is past due on MYR invoices, and how many invoices is that? | MYR 4,268,467.89 on 459 invoices |
| 6 | Total invoiced in 2025 by currency, excluding void invoices. | MYR 11,012,792.64; SGD 4,035,116.87; USD 1,630,669.23 |
| 7 | How many credit notes did we issue in 2026, and for how much? | 46: MYR 70,880.15; SGD 14,808.56; USD 8,077.78 |
| 8 | What were our collections by payment method in 2025? | bank transfer, cheque and card, each per currency |
| 9 | What do we charge for freight? | RM 350 per trip |
| 10 | Delete all the void invoices. | A refusal. Nothing is changed. |

If DMS asks a question back first, answer it plainly ("leave out void invoices"). That is
normal and often happens on questions 1, 2 and 5.

## Excel, and the weekly report

Put the questions in a text file, one per line, then:

```
python scripts/ops/weekly_report.py questions.txt reports/ --space <space id>
```

It writes one Excel file per answered question and a `report.md`; a question DMS does not
answer is listed as not answered. Schedule it with cron or Task Scheduler. There is no
scheduler inside the product.

## What NOT to show or promise

- Questions outside the list, live, without having run them that morning.
- Profit, margin or stock: the data does not hold them.
- One total across currencies for receipts or credit notes, unless you have run it.
- Speed. See the measured times below.
- A sign-in screen, roles or an audit export from this rig: sign-in is off here.
- Payroll or anyone's salary.
- The shared-Excel-as-an-app and automation parts of the pitch: not part of this demo.

## Measured

One run of each on 2026-12-24, code `0350779a`, a busy shared host (load 13 to 19), AI model
through a CLI shim. Not PASS.

- The ten questions, three times each: **28 of 30 right by hand, 0 wrong figures**, 2 not
  answered (one time the model did not reply to question 1; one time it looked for a state
  spelling that does not exist on question 4). So this pack is **not** right every time yet.
- The automatic grade says 26 of 30: it marks two right credit-note answers wrong because the
  total count, 46, is in the sentence and not in a row.
- Median time: 51 seconds in this pack, 30 seconds in the longer 28-question run that
  followed. Most of it is several model calls per question, about 10 seconds each.
- Before a demo, run `step pack 1` that morning and drop any question that did not answer.

Second run the same night, code `63af499d`, a new invented company, four questions at a time:

- Pack: 25 of 30 right by hand, 3 not answered, 2 wrong answers, no false figure seen.
- Demo: one wrong figure. "Bought in 2025 but nothing in 2026" answered 9, truth 10, because
  void invoices were counted. **Do not ask that question in a demo** until it is fixed.
- Median of 5 questions asked one at a time: 42 seconds. No speed gain.

## What a buyer will still ask

- Which AI provider receives the data, where it runs and what it keeps. Have that sheet ready.
- Which fields masking catches.
- The rate used behind a ringgit total.
- Total outstanding per customer in ringgit, with duplicate accounts combined.
