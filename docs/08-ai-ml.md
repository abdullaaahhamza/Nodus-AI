# Nodus AI — AI, ML and agents

All quantities, prices and taxes come from deterministic code: formulas, solvers and trained models with stored
metrics. Language models only explain results that tools return. Every model run writes a registry row
(`ml_model_registry`) with metrics, parameters, training window, a data summary, and whether it was trained on
demo data.

## 1. Demand forecasting (`ai_engine/forecasting`, `ai_engine/features`)

* **Unit of forecast:** daily demand per (location, medicine). Horizons are 7, 14, 30, 60 and 90 days, each with
  P10/P50/P90.
* **Censored demand:** sales are not demand. A day whose closing saleable stock was zero is flagged as
  *censored*. Censored days are excluded from scoring, and for training they are imputed with the trailing 28-day
  median of uncensored days (never lowered below the observed sales). This is a conservative lower bound on
  lost demand. The forecast table records censored days per
  series.
* **Candidates:**
  * seasonal naive (weekly);
  * 28-day moving average;
  * Holt-Winters (statsmodels, additive weekly);
  * a global LightGBM quantile model (direct multi-horizon). It uses lag/rolling features, calendar features, fixed national holidays
    (26 Jan, 15 Aug, 2 Oct) plus the organisation's own holiday list for movable festivals, and series-level
    metadata.
* **Selection:** time-based splits only. Candidates are compared on a validation window (last 56–29 days), and the
  champion is the one with the lowest WAPE. It is then scored once on an untouched test window (last 28 days),
  and those test metrics are what the registry reports. Finally the champion is refit on all data to produce the
  forecasts. Series with too little history (< 112 days) fall back to the moving average and report no test
  metrics.
* **Metrics:** MAE, RMSE, WAPE, MASE (against seasonal naive), bias, and P10–P90 interval coverage.
* **Evidence:** `tests/test_ai_engine.py` uses synthetic seasonal series with injected stockouts. There the champion
  beats seasonal naive on the holdout (WAPE lower, MASE < 1, |bias| < 0.25), and the quantiles are ordered. These
  are **synthetic-data results**. Real accuracy has to be measured on each tenant's history.
* **Known limitations:**
  * Aggregate horizon intervals assume independent daily errors, so they are likely too narrow.
  * Expired stock still on hand is counted as available when censoring is detected.
  * Training is synchronous in the API request; the nightly job is the intended path.

## 2. Stockout risk (`ai_engine/stockout`)

The probability that demand during the supplier lead time exceeds saleable stock plus stock on order, using a
normal approximation from the forecast's mean and spread (P90 − P10). Risk levels are high ≥ 0.5, medium ≥ 0.2,
otherwise low. It also reports estimated days of cover. A supervised classifier
(`make_training_windows` / `train_classifier`) exists but is not used in production paths yet.

## 3. Expiry risk (`ai_engine/expiry`)

The model simulates FEFO consumption of each location's batches against forecast demand. Its outputs per batch are:

* expected unsold quantity at expiry;
* the probability that the batch is not fully sold;
* value at risk at cost.

The recommended actions are rule-based (transfer, promote, return to supplier).

## 4. Reorder optimisation (`ai_engine/optimization`)

* Per item:
  * safety stock = z·σ_LT, combining demand and lead-time variance;
  * reorder point = expected lead-time demand + safety stock;
  * EOQ;
  * the order is rounded up to MOQ and pack multiples, and capped by what can sell before expiry.
* Criticality weights Schedule H/H1 items higher.
* With a budget, a CP-SAT model chooses quantities in pack multiples. It maximises the criticality-weighted
  stockout-days avoided, subject to total spend ≤ budget.
* Every recommendation stores its rationale and the constraints applied.
* **Limitation:** shelf life is a fixed 540 days rather than being taken from each medicine's batches.

## 5. Anomaly detection (`ai_engine/anomaly_detection`)

Manual stock movements (adjustments, write-offs, issues) are scored by an IsolationForest on value, hour of
day (IST), robust z-score of quantity within the medicine (median/MAD), and the user's count of negative
adjustments. This is combined with explicit rules, for example a very large robust z or entries outside 07:00–23:00. Each flag carries
an explanation and its evidence. Reviewers mark flags *confirmed*, *false positive* or *dismissed*. Flags are
outliers to review, not accusations.

## 6. Assistant (`genai/`, `backend/app/modules/assistant`)

```mermaid
sequenceDiagram
    participant U as User
    participant API as /assistant/chat
    participant P as Provider (Claude or rule-based)
    participant X as Executor
    participant S as Domain services
    U->>API: question
    API->>P: history + question + tools the user may use
    loop up to 6 rounds
        P->>X: tool_use(name, args)
        X->>X: validate args (Pydantic) · check permission · audit
        X->>S: same service the REST API uses (location-scoped)
        S-->>X: rows
        X-->>P: tool_result (summary + data)
    end
    P-->>API: answer grounded in tool results
    API-->>U: answer · provider · tool calls · citations
```

* **Tools (read-only):**
  * `get_stockout_risk`
  * `get_expiring_batches`
  * `get_reorder_recommendations`
  * `compare_sales`
  * `get_supplier_performance`
  * `get_inventory_anomalies`
  * `get_stock_level`
  * `get_demand_forecast`
  * `search_knowledge_base`
* **Permissions:** tools the user lacks permission for are not offered. A forced call is denied and logged.
  Location scoping is inherited from the services.
* **Knowledge base:** UTF-8 .txt/.md uploads are chunked by paragraph with overlap, ranked by TF-IDF, and returned
  with document and part citations. Retrieved text is passed as tool-result data, not as instructions.
* **Without an API key** a keyword router picks one tool and returns its summary, labelled as rule-based.

## 7. Procurement agent (`agents/procurement.py`, LangGraph)

```mermaid
stateDiagram-v2
    [*] --> check_forecast
    check_forecast --> refresh_forecast: missing or older than N days
    check_forecast --> plan: fresh
    refresh_forecast --> plan
    refresh_forecast --> no_action: still no forecast
    plan --> select
    select --> group_by_supplier: items to order
    select --> no_action: nothing to order
    group_by_supplier --> draft_purchase_orders
    draft_purchase_orders --> request_human_approval
    request_human_approval --> [*]: awaiting_approval
    no_action --> [*]
```

* The graph depends only on injected *ports*. The ports offer drafting a PO and requesting approval; **there is no
  port to approve, submit or send**, and a test asserts this.
* Every node is logged to `agent_execution_logs` (input and output summaries, duration, errors).
* `max_steps` stops runaway graphs. The idempotency key is unique per organisation, so repeating a key returns
  the original run.
* A failed run rolls back its partial drafts but keeps the workflow record and logs.
* A human decides each approval through the purchasing service, using their own `purchase:approve` permission.
  The workflow becomes `completed` when at least one draft is approved, or `rejected` when all are declined.
