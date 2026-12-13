# Nodus AI — System Architecture

## 1. Style

**Modular monolith.** One FastAPI deployable with strictly separated domain modules
(`backend/app/modules/<domain>`), each owning its models, schemas, service and router. Modules talk to each
other through service functions, never through each other's tables directly from routers. Heavy compute
lives in pure-Python packages (`ai_engine`, `genai`, `agents`) that take plain data in and return plain data
out, so they can be lifted into workers or separate services without rewrites.

## 2. High-level architecture

```mermaid
flowchart LR
  U[Browser: React + Vite SPA] -->|HTTPS / JSON| N[Nginx]
  N --> API[FastAPI app /api/v1]
  API --> PG[(PostgreSQL 16 + pgvector)]
  API --> R[(Redis: cache, rate limit, broker)]
  API --> S3[(S3-compatible object storage)]
  API --> LLM[[LLM provider adapter]]
  W[Celery workers + beat] --> PG
  W --> R
  W --> AIE[ai_engine models]
  W --> S3
  API --> AIE
  API --> AG[agents: LangGraph workflows]
  AG --> API_SVC[Domain services]
  ML[(MLflow tracking, optional)] -.-> W
  M[Prometheus / Grafana] -.scrape.-> API
```

## 3. Component architecture

```mermaid
flowchart TB
  subgraph backend/app
    core[core: config, security, logging, errors, rate limit]
    db[db: engine, session, base, tenancy]
    subgraph modules
      identity[identity: auth, users, roles, permissions, audit]
      org[organization: orgs, locations, settings, subscriptions]
      catalog[catalog: medicines, manufacturers, categories, tax]
      inventory[inventory: batches, stock, movements, transfers]
      sales[sales: POS, invoices, payments, returns]
      purchasing[purchasing: suppliers, POs, goods receipts]
      analytics[analytics: dashboard, reports, exports]
      ai[ai: forecasts, risk, recommendations, anomalies]
      assistant[assistant: chat, tools, conversations]
      agentsmod[agents: workflows, approvals]
      notifications[notifications]
    end
  end
  identity --> core
  inventory --> catalog
  sales --> inventory
  purchasing --> inventory
  analytics --> sales & inventory & purchasing
  ai --> ai_engine[(ai_engine package)]
  assistant --> genai[(genai package)]
  agentsmod --> agents_pkg[(agents package)]
  agents_pkg --> ai & purchasing
```

Dependency rule: arrows only point "down". `inventory` never imports `sales`; `sales` calls
`inventory.service.allocate_fefo()` and `inventory.service.post_movement()`.

## 4. Request / data flow (POS checkout)

```mermaid
sequenceDiagram
  participant UI as POS UI
  participant API as /api/v1/sales
  participant Auth as auth deps
  participant Sales as sales.service
  participant Inv as inventory.service
  participant DB as PostgreSQL
  UI->>API: POST /sales (Idempotency-Key)
  API->>Auth: verify JWT, permission sales:create, branch scope
  API->>Sales: create_sale(ctx, payload)
  Sales->>DB: lookup idempotency key (org, key)
  Sales->>Inv: allocate_fefo(medicine, qty, location)
  Inv->>DB: SELECT inventory_items ... FOR UPDATE (saleable batches, expiry asc)
  Inv-->>Sales: allocations [(batch, qty)]
  Sales->>Sales: GST + discount calc (Decimal, deterministic)
  Sales->>Inv: post_movement(SALE, -qty) per batch
  Sales->>DB: insert sale, items, sale_batches, payments, audit_log
  DB-->>API: COMMIT (single transaction)
  API-->>UI: 201 invoice
```

## 5. AI/ML pipeline

```mermaid
flowchart LR
  A[sales + stock_movements + inventory snapshots] --> B[daily demand panel builder]
  B --> C[stockout / censoring detection]
  C --> D[feature engineering: lags, rolling stats, calendar, holidays, price]
  D --> E{time-based split: train / validation / test}
  E --> F1[seasonal naive]
  E --> F2[moving average]
  E --> F3[Holt-Winters]
  E --> F4[LightGBM global model]
  F1 & F2 & F3 & F4 --> G[evaluate MAE, RMSE, WAPE, MASE, bias]
  G --> H[select champion per series]
  H --> I[ml_model_registry row + metrics]
  I --> J[demand_forecasts with P10/P50/P90]
  J --> K[stockout risk: P(stock < lead-time demand)]
  J --> L[reorder optimiser: safety stock, ROP, EOQ, MOQ, budget via OR-Tools CP-SAT]
  J --> M[expiry risk per batch]
  L --> N[inventory_recommendations]
```

## 6. Agent orchestration

```mermaid
stateDiagram-v2
  [*] --> detect_low_stock
  detect_low_stock --> forecast_demand: candidates found
  detect_low_stock --> done: nothing to do
  forecast_demand --> optimise_order
  optimise_order --> select_supplier
  select_supplier --> draft_purchase_order
  draft_purchase_order --> awaiting_approval: human_approvals row created
  awaiting_approval --> approved: authorised user approves (API)
  awaiting_approval --> rejected
  approved --> [*]
  rejected --> [*]
  done --> [*]
```

Agents never compute quantities themselves: every node calls a deterministic service. Each node execution is
written to `agent_execution_logs`; the workflow has `max_steps`, per-node timeouts, and an idempotency key
(`org + workflow_type + date`) so a retry cannot create a duplicate PO.

## 7. Deployment architecture

```mermaid
flowchart TB
  subgraph Edge
    LB[Load balancer / TLS] --> NG[Nginx: static SPA + reverse proxy]
  end
  NG --> API1[api replica 1]
  NG --> API2[api replica N]
  API1 & API2 --> PGB[PgBouncer] --> PGP[(PostgreSQL primary)]
  PGP --> PGR[(read replica, reports)]
  API1 & API2 --> RD[(Redis)]
  WK[worker pool] --> PGB
  WK --> RD
  BT[celery beat, 1 replica] --> RD
  API1 & API2 & WK --> OBJ[(S3 / MinIO)]
  PROM[Prometheus] --> API1 & API2
  GRAF[Grafana] --> PROM
  BK[pg_dump / WAL-G backups] --> OBJ
```

## 8. Cross-cutting decisions

| Concern | Decision |
|---|---|
| Tenancy | Every tenant table has `organization_id`; repositories filter by the auth context's org. PostgreSQL RLS policies (migration `0002_rls_audit`) use `current_setting('app.current_org')` as defence in depth. |
| AuthZ | Permission strings (`inventory:adjust`) checked server-side by `require_permission()`; branch-scoped roles restrict `location_id`. |
| Money | `Numeric(14,2)` / Python `Decimal`, ROUND_HALF_UP; never floats. |
| Time | UTC `timestamptz` in DB; presentation in org timezone (default Asia/Kolkata). |
| IDs | UUIDv4 primary keys; human document numbers (`INV/BLR01/2026-27/000123`) separate. |
| Idempotency | `Idempotency-Key` header on sale and goods-receipt creation; stored in `idempotency_keys`. |
| Errors | `AppError` hierarchy → RFC 7807-style JSON (`type`, `title`, `detail`, `code`). |
| Logging | JSON logs with `request_id`, `org_id`, `user_id`; no PII or secrets. |
| Config | `pydantic-settings`, `.env` per environment; secrets via env / secret manager only. |
