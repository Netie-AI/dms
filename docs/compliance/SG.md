# Singapore compliance checklist

For an FDE and the customer's steward when the tenant sets `compliance_region` to `SG`. This is a reading list. It is not legal advice, and it is not a code branch per industry. Finance, government, and health customers read the source that applies to them. DMS runs the same four controls for every SG tenant: tag PII columns, mask PII in answers, log consent and purpose, and default data residency to Singapore.

`DMS_COMPLIANCE_REGION` defaults off. Only the digit `1` turns the setting on. Off, these routes are absent and answers are unchanged. On, `PUT /v1/compliance/settings` stores the region. The four controls run only when the stored value is `SG`. Any other two-letter region is stored and logged, and does not tag, mask, or set a residency.

## Set on the tenant

- [ ] Flag `DMS_COMPLIANCE_REGION` is the digit `1` on that deployment, and nowhere else by default.
- [ ] Steward saves `compliance_region=SG` with an explicit consent boolean and a purpose sentence. Both are appended to the consent log (who, when, purpose, consent, region, residency). The log is not rewritten.
- [ ] Data residency is Singapore unless the steward typed a different residency on that save. The default is the string `Singapore`. It is not a cloud-region code and not an industry rule.
- [ ] PII columns are tagged with the existing column classifier (`dms_core.pii.classify_column`). A column the classifier does not mark is not tagged. Tags are names and kinds, not sample values kept as a second copy.
- [ ] Answers are masked on every path that returns one: `POST /v1/chat/ask`, clarify pick, ask confirm, drillthrough, export, grant-askback, and the space-bench product ask. The existing scanner runs first. A tagged column is masked in the result rows even when the cell text is not a scanner hit. DMS does not put the raw value back.

## Sources the steward reads

Personal data (every SG tenant):

- [Personal Data Protection Act 2012](https://sso.agc.gov.sg/Act/PDPA2012) (Singapore Statutes Online).
- [PDPC: the legislation](https://www.pdpc.gov.sg/overview-of-pdpa/the-legislation/personal-data-protection-act).
- [PDPC advisory guidelines index](https://www.pdpc.gov.sg/organisations/regulations-decisions/regulatory-guidance?type=Advisory+Guidelines).
- [Advisory Guidelines on Key Concepts in the PDPA](https://www.pdpc.gov.sg/organisations/regulations-decisions/regulatory-guidance/advisory-guidelines-on-key-concepts-in-the-personal-data-protection-act) (consent, purpose limitation, notification, protection, retention, transfer, accountability).
- [Key Concepts PDF, revised 29 April 2026](https://www.pdpc.gov.sg/-/media/files/pdpc/pdf-files/advisory-guidelines/ag-on-key-concepts/advisory-guidelines-on-key-concepts-in-the-pdpa-17-may-2022.pdf).

The consent log and the purpose sentence are how the tenant records the Consent Obligation and the Purpose Limitation Obligation. Masking and column tags are the Protection Obligation as a product control, not a finding that the tenant has met the Act. Transfer and residency are the steward's call; the default is Singapore so a save does not silently pick another country.

Finance, only if this tenant is a financial institution. Not a DMS rule:

- [MAS Technology Risk Management Guidelines](https://www.mas.gov.sg/regulation/guidelines/technology-risk-management-guidelines) (page).
- [TRM Guidelines, 18 January 2021 (PDF)](https://www.mas.gov.sg/-/media/MAS/Regulations-and-Financial-Stability/Regulatory-and-Supervisory-Framework/Risk-Management/TRM-Guidelines-18-January-2021.pdf).

Government, only if this tenant is a public agency. Not a DMS rule:

- [Instruction Manual for ICT&SS Management (IM8)](https://www.developer.tech.gov.sg/guidelines/standards-and-best-practices) on the Singapore Government Developer Portal.
- [IM8 control catalog](https://info.standards.tech.gov.sg/control-catalog/).
- [GovTech IM8 reform controls](https://github.com/GovTechSG/tech-standards).

Health, only if this tenant provides a licensable healthcare service. Not a DMS rule. Patient data is still personal data under the PDPA.

- [Healthcare Services Act 2020](https://sso.agc.gov.sg/Act/HSA2020) (Singapore Statutes Online).
- [About the HCSA](https://www.hcsa.gov.sg/about-us/1-about-us/).

## What this pack does not do

- It does not encode MAS, IM8, or HCSA controls as `if finance` / `if government` / `if health` branches.
- It does not replace a data protection officer, a legal review, or a sector notice.
- It does not send personal data to a region picker inside the model. Residency is a tenant field. Routing stays in OpenVault.
