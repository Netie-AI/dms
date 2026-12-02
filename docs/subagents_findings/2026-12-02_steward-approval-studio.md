# Finding: steward approval screen in Studio

Keywords: steward, approve, revoke, DMS_READY_GUIDE, DMS_READY_JOINS, DMS_SPACE_KNOWLEDGE, ontology diff, ReadyGuide, ONBOARD-WIZARD-01, PLAYBOOK 4.1

Main idea: Approve and revoke already exist on `/v1/ontology/data/items/{id}` and version approve. Studio never called them. The screen lives on Ontology (existing nav) when `ready_guide` is on. Knowledge notes probe `/v1/studio/knowledge` and hide on 404, so `DMS_SPACE_KNOWLEDGE` needs no new features key. Ready join confirm does not return actor or time; ontology item approve does (`approved_by`, `ts`). No new route. LeftNav untouched.

Not PASS.
