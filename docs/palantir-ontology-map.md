# Palantir Ontology and AIP, mapped to DMS

Short map for an FDE landing a customer. Palantir Foundry builds an operational ontology on connected data, then lets people confirm the model and run governed actions. DMS does the same job as a harness: the model proposes, the customer's people confirm, and only the confirmed ontology is context for SQL. DMS does not copy Foundry's product, and it does not write the SQL or the answer.

Sources, read 2026-12-02:

- [Ontology overview](https://www.palantir.com/docs/foundry/ontology/overview)
- [Object types](https://www.palantir.com/docs/foundry/object-link-types/object-types-overview)
- [Link types](https://www.palantir.com/docs/foundry/object-link-types/link-types-overview)
- [Action types](https://www.palantir.com/docs/foundry/action-types/overview)
- [AIP Logic overview](https://www.palantir.com/docs/foundry/logic/overview)
- [AIP Logic, getting started](https://www.palantir.com/docs/foundry/logic/getting-started)
- [AIP](https://www.palantir.com/docs/foundry/aip/overview)

## What Foundry calls it

The Ontology overview describes an operational layer on datasets and models: semantic elements (objects, properties, links) and kinetic elements (actions, functions, dynamic security). Object types are the schema of a real-world entity. A link type is the schema of a relationship between two object types, including a link from a type to itself. An action type is one transaction that changes objects, properties, and links, with parameters and checks, and it is what a person submits. AIP Logic is the no-code place a builder composes an LLM function over ontology inputs. Logic can propose ontology edits; those edits are applied only when a person runs an action, or when an automation is set to apply them. Logic's own docs say the model is limited to what that user is allowed to read.

## What DMS does with the same idea

| Foundry | DMS | Who decides |
|---|---|---|
| Object type, backed by a dataset | Ontology item `kind=object`, from the connected table the model proposes | Customer confirms or edits in Studio |
| Link type between two object types | Ontology item `kind=link` | Customer confirms or edits. An unconfirmed join does not ground SQL |
| Property and measure on a type | Ontology item `kind=measure` | Customer confirms the name, grain, and expression |
| Ontology Manager edit, versioned | Edit writes a new ontology version. The previous proposal is kept as revoked. Confirm stores who, when, `version_id`, and `confirm_version` | The customer's steward, not the model |
| Action type | Existing governed actions (`docs/decisions/0008-governed-actions.md`). The model cannot apply a write | A person confirms before apply |
| AIP Logic function over ontology objects | The model proposes objects, links, and measures from granted sources, then writes SQL from the confirmed set | DMS puts the confirmed items in the `<ontology>` context. The model writes the SQL |

`DMS_ONTO_CUSTOMER_CONFIRM` defaults off. Only the digit `1` turns it on. Off, Studio has no confirm panel and the SQL prompt is unchanged. On, `GET /v1/ontology/customer` lists proposals, `POST .../edit` versions an edit, and `POST .../confirm` records the person. Confirmed items are the block `confirmed ontology; write the SQL from these definitions and the granted schema` inside `<ontology>`. That block is context. It is not a SQL template and it is not an answer.

The Singapore checklist is [compliance/SG.md](compliance/SG.md). It is a reading list for the engagement. The product does not branch on industry.
