# Nodus AI — Compliance-related configuration

**Nodus AI makes no claim of regulatory or tax compliance.** The software provides configurable controls.
Whether a pharmacy is compliant depends on its licences, its processes and professional review of the
configuration below. Nothing here is legal or tax advice.

## What the software enforces (when configured)

| Topic | Control in Nodus | What still needs a professional |
|---|---|---|
| GST | Each medicine carries a GST rate restricted to the standard slabs (0, 5, 12, 18, 28%). MRP is treated as GST-inclusive. Tax is split into CGST+SGST for intra-state and IGST when the customer GSTIN's state differs from the branch's. Invoices are rounded to the rupee, and the invoice series restarts each financial year (April–March). | Verify each product's HSN code and rate, and any rate changes. The `tax_rates` table has a `review_status` that stays `unverified` until reviewed. No rates are seeded. |
| GSTIN | Format and checksum validation for organisation, branch, supplier and customer GSTINs. | Validation does not confirm the registration is active (no GSTN API integration). |
| E-invoicing / e-way bill | Not implemented. | Required above the statutory turnover threshold. |
| Schedule H / H1 / X | Medicines carry a schedule; H, H1 and X are prescription-only and POS requires a prescription reference (H1 and X also require the doctor's name). Each sale stores them. | Register-keeping formats, retention periods, Schedule X special requirements and state rules have not been reviewed. |
| Expired / recalled stock | The system refuses to sell batches past expiry (organisation timezone) or with status `recalled`, `quarantined` or `expired`. A daily sweep marks expired batches. | Disposal and return-to-supplier documentation. |
| Drug licence | Branches store a licence number and validity date. | No validation against licensing authorities; no automatic blocking on licence expiry. |
| Data protection (DPDP Act 2023) | Customer data is minimised (name, optional phone, GSTIN, marketing-consent flag; no diagnosis fields). Tenant isolation, an audit log, and password and MFA controls. | Privacy notice, consent text, retention schedule, data-subject request handling, and processor agreements (including the LLM provider, if enabled). |
| Clinical safety | No tool returns substitution or equivalence data; medicine lookup matches only names and SKUs the tenant entered. The LLM's system prompt forbids substitution or equivalence advice and tells it to refer clinical questions to a pharmacist. That is an instruction to a model, not a guarantee. No clinical decision support is provided. | Review of assistant transcripts during pilot. |

## Synthetic data

The demo tenant (`scripts/seed_demo.py`) is generated, not real. It is flagged `is_demo=true`, and models trained
on it carry `trained_on_demo_data=true`, which the UI displays. Accuracy figures from demo data are not
commercial claims.
