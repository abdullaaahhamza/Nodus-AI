# Nodus AI — Software Requirements Specification (v0.1)

Status: **Draft, living document.** Owner: Product/Architecture. Last updated 2026-12-13.

## 1. Purpose and scope

Nodus AI is a multi-tenant SaaS platform for Indian pharmacies, pharmacy chains, hospital pharmacies and
distributors. It combines pharmacy operations (catalogue, batch-level inventory, billing, procurement) with
predictive ML (forecasting, stockout and expiry risk, anomaly detection), mathematical optimisation (reorder
planning), a grounded GenAI assistant, and approval-gated agent workflows.

Out of scope for v1: e-prescription exchange with external networks, teleconsultation, clinical decision
support, insurance claims, ONDC/marketplace integration, and native mobile apps.

## 2. Analysis of the brief: gaps, conflicts, risks

| # | Item | Type | Resolution |
|---|------|------|-----------|
| G1 | No definition of how a "batch" is shared between locations after a transfer. | Gap | A batch (`medicine_batches`) is org-wide master data; quantity lives in `inventory_items` keyed by (batch, location). Transfers move quantity between locations, never duplicate the batch. |
| G2 | Branch vs warehouse stock both required, but sales only happen at branches. | Gap | A single `stock_locations` table with `kind ∈ {branch, warehouse}`. POS only accepts `branch` locations. |
| G3 | GST rates "based on configurable verified tax data" — no source of truth supplied. | Dependency | `tax_rates` table is versioned with `source`, `effective_from`, `review_status`. Seed rates are marked `unverified` and the UI shows that badge until a tax professional verifies them. |
| G4 | Prescription/Schedule H/H1/X rules differ by state and change over time. | Risk | Regulatory classification per medicine (`schedule` field); H/H1/X set `requires_prescription` and POS demands a prescription reference. A versioned `regulatory_rules` table is **planned, not built**. The system enforces only what is configured; it never claims compliance. |
| G5 | "Sales are not demand" — censored demand during stockouts. | Data-science risk | Forecasting pipeline flags stockout days (closing saleable stock = 0) and excludes/imputes them before fitting (see `ai_engine/forecasting`). |
| G6 | Real pharmacy data is unavailable at build time. | Dependency | A documented synthetic data generator (`scripts/seed_demo.py`) generates seasonal, censored, multi-branch sales; every demo record is tagged `is_demo = true` at org level. Model metrics on synthetic data are **not** commercial claims. |
| G7 | LLM provider unspecified. | Gap | Provider adapter in `genai/providers.py`. Anthropic Claude when `ANTHROPIC_API_KEY` is set; otherwise a deterministic, clearly-labelled keyword router that calls the same audited tools. |
| G8 | Brief asks for TFT, LSTM, Prophet, SARIMA, XGBoost, LightGBM, RF… for every SKU. | Cost/complexity risk | Model *tournament* per series family: seasonal-naive, moving average, Holt-Winters (statsmodels), global LightGBM. Deep models (LSTM/TFT) are optional plug-ins evaluated offline; promoted only if they beat the baseline on WAPE/MASE. |
| G9 | "Malware checks" for uploads. | Dependency | **Not built.** Uploads are limited to CSV/XLSX imports and UTF-8 .txt/.md knowledge documents with size caps and type checks. A `FileScanner` adapter (ClamAV) is planned before any binary upload is accepted. |
| G10 | WhatsApp/SMS/email providers unnamed. | Dependency | Email adapter with `console` (simulated) and `smtp` modes; in-app notifications. SMS/WhatsApp adapters are **planned, not built**. |
| G11 | Subscription billing provider unnamed. | Dependency | Plans, trials and feature gating are stored and enforced; plan changes are manual (no payment gateway). A `BillingProvider` adapter is **planned, not built**. |
| C1 | "Modular monolith" vs separate `ai_engine/`, `genai/`, `agents/` top-level folders. | Conflict | Kept as top-level Python packages imported by the backend (no DB access inside `ai_engine`; pure functions over DataFrames). They can be lifted into services later. |
| C2 | Super Administrator vs strict tenant isolation. | Conflict | Super admin is a platform flag with no access to tenant business endpoints. Platform-management endpoints and audited, time-boxed support access are **planned, not built**. |
| R1 | Concurrent billing on the same batch. | Risk | Row-level locks (`SELECT … FOR UPDATE`) on `inventory_items`, check constraints `quantity_on_hand >= 0`, idempotency keys on sale creation. |
| R2 | Prompt injection via uploaded documents. | Risk | Retrieved document text is passed as quoted data; tools are allow-listed per role; tool args validated with Pydantic; tools always receive the server-side auth context, never a model-supplied org id. |

## 3. Actors and roles

The 13 roles in the brief are implemented as **system roles** seeded per organisation with explicit
permission sets (`backend/app/modules/identity/permissions.py`). Role assignments carry an optional
`branch_id`; a null branch means organisation-wide scope. Custom roles can be created by org admins.

## 4. Functional requirements (traceable)

Requirement IDs map to the brief's modules. "Status" is maintained in `docs/05-implementation-status.md`.

- **FR-AUTH-1..9** Registration (organisation + owner), login, refresh-token rotation, logout/revocation,
  password reset via single-use token, email verification token, login history, account suspension, optional TOTP MFA.
- **FR-ORG-1..6** Organisations, branches, warehouses (stock locations), user invitation, role assignment with branch scope, settings.
- **FR-MED-1..7** Medicine master CRUD, search, CSV import with duplicate detection (normalised brand+strength+form+manufacturer and barcode), categories, manufacturers, regulatory schedule.
- **FR-INV-1..10** Stock-in, stock-out, adjustment (with approval above threshold), transfer, reservation, damaged/quarantine status, reconciliation, immutable stock movement ledger, FEFO allocation, valuation.
- **FR-BAT-1..6** Batch master, expiring/expired views with configurable thresholds, recall (blocks sale), expired-sale blocking, expiry loss.
- **FR-SAL-1..9** POS sale with FEFO batch allocation, GST calculation (inclusive/exclusive), discounts, multi-tender payments, idempotent checkout, invoice numbering per branch per financial year, returns with authorisation, cancellation, PDF invoice.
- **FR-PUR-1..7** Purchase order draft → submitted → approved → partially/fully received; goods receipt creates batches and stock; AI-generated POs are always drafts.
- **FR-SUP-1..4** Supplier master, GSTIN validation, computed performance (on-time rate, lead time, fill rate, return rate), comparison.
- **FR-DASH-1** Dashboard KPIs computed from records with branch/date filters.
- **FR-RPT-1..4** Sales, inventory, expiry, supplier reports with CSV/XLSX export.
- **FR-ML-1..7** Forecasting, stockout risk, reorder optimisation, expiry risk, anomaly detection, clustering, supplier score — each with versioned model registry rows and prediction logs.
- **FR-GAI-1..5** Assistant with permission-scoped tools, conversation history, tool execution logs, citations for document answers.
- **FR-AGT-1..4** Procurement workflow (detect → forecast → optimise → choose supplier → draft PO → human approval), execution logs, idempotency, max-step limits.
- **FR-LOC-1..5** INR, Asia/Kolkata, GSTIN/HSN, Indian phone validation, financial-year invoice series.

## 5. Non-functional requirements

| Area | Requirement | How verified |
|------|-------------|--------------|
| Security | Argon2id hashing; JWT access 15 min, rotating refresh 14 days; backend-enforced RBAC; tenant isolation | `tests/test_auth.py`, `tests/test_tenant_isolation.py` |
| Integrity | Stock never negative; ledger complete; expired/recalled stock never sold | `tests/test_inventory.py`, `tests/test_sales.py` |
| Performance (targets, **not yet measured**) | p95 < 300 ms for POS checkout at 50 concurrent cashiers/org; dashboard p95 < 800 ms on 5M movements | k6 scripts — pending (see status doc) |
| Availability | 99.5% monthly (target) | Requires production infra — pending |
| Observability | JSON logs with request id, `/health/live`, `/health/ready`, Prometheus metrics | `tests/test_health.py` |
| Privacy (DPDP Act 2023) | Customer data minimised (name, phone optional, consent flag); no diagnosis fields | Schema review |

## 6. Acceptance criteria

The brief's section 25 is adopted verbatim as the release gate. Each criterion is mapped to an automated
test or a manual verification step in `docs/05-implementation-status.md`. **Passing tests is not a claim of
production readiness**; staging verification, load testing, penetration testing and professional
regulatory/tax review are separate gates.
