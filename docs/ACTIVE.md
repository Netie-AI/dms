# Active map

Current state: [STATUS.md](../STATUS.md).

Live tasks: [GitHub issues](https://github.com/Netie-AI/dms/issues). The source of truth.

Law: [CLAUDE.md](../CLAUDE.md). Product frame: [DR-0012](decisions/0012-dms-is-a-governed-harness.md), DMS is a governed harness. Prompt standard: [PROMPT_GUIDE.md](PROMPT_GUIDE.md).

Lane rule: PRs do not edit CHANGELOG.md. Lane D appends batched entries for merged PRs in one docs PR, every few hours or about 10 merges, and records the ids on [dms#679](https://github.com/Netie-AI/dms/issues/679).

FDE guide (land a customer with Claude Code and the `/fde-deploy` and `/fde-ontologise` skills): [fde/README.md](fde/README.md). Step reference: [fde/RUNBOOK.md](fde/RUNBOOK.md). Pilot scorecard (the customer's own questions to one Excel file): [fde/SCORECARD.md](fde/SCORECARD.md).

Handover check (prove every record of an old system arrived before it is switched off; `kit.py handover`): [handover-check.md](handover-check.md).

FDE landing playbook (land one customer SQL warehouse, with receipts):
[NEXT_COMPANY_ONTOLOGY_SCALE.md](NEXT_COMPANY_ONTOLOGY_SCALE.md).

Connected sources (what DMS reads, proven against what and when; the only table sales may quote):
[SOURCES.md](SOURCES.md).

Dataset matrix runner (flag `DMS_BENCH_MATRIX`, default off, not a score):
[BENCH_MATRIX.md](BENCH_MATRIX.md).

The per-ticket file walk that lived here is retired. It is not current.
