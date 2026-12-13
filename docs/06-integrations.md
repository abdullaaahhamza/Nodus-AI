# Nodus AI — External integrations

Each external dependency sits behind an adapter. When an integration is not configured, the fallback is
**labelled as simulated** wherever it surfaces. Nothing fakes success from a real provider.

| Integration | Adapter / location | Configured by | Fallback when unconfigured | Status |
|---|---|---|---|---|
| LLM (assistant) | `genai/providers.py` → `ClaudeProvider` | `ANTHROPIC_API_KEY`, `LLM_MODEL` (default `claude-opus-5-5`) | `RuleBasedProvider`: keyword router over the same audited tools. The API returns `provider: "rule_based"` and `generated_by_llm: false`; the UI shows "Rule-based mode". | Built |
| Email | `backend/app/integrations/email.py` | `EMAIL_PROVIDER=smtp`, `SMTP_*` | `console`: logs the message and keeps the last 50 in memory. Delivery status is `simulated`. | Built |
| PostgreSQL | SQLAlchemy | `DATABASE_URL` | None. SQLite is used only by the tests. | Built |
| Redis (rate limiting, Celery broker) | `app/core/ratelimit.py`, `app/workers/celery_app.py` | `REDIS_URL` | The rate limiter falls back to in-process memory and logs a warning. Celery requires Redis. | Built |
| Knowledge retrieval | `genai/retrieval.py` (TF-IDF) | — | — (lexical retrieval is the implementation). A pgvector embedding adapter is planned. | Built (lexical) |
| SMS / WhatsApp | — | — | — | Planned |
| Payment gateway (subscriptions) | — | — | Plan changes are manual. | Planned |
| E-invoicing (IRP) / e-way bill | — | — | Invoices are PDF only, with no IRN or QR code. | Planned |
| Malware scanning (ClamAV) | — | — | Only CSV/XLSX and UTF-8 text uploads are accepted. | Planned |
| Drug databases / licensed medicine master data | — | — | Tenants enter or import their own catalogue. No third-party drug data is bundled. | Not planned without a licence |

## Claude usage details

* Manual tool-use loop on the Messages API (`client.beta.messages.create`), at most 6 tool rounds, effort `medium`,
  prompt-cached system prompt, and server-side refusal fallback (`fallbacks: "default"`, beta
  `server-side-fallback-2026-07-01`).
* Only tools the user holds permission for are offered. Arguments are validated with Pydantic, and each call is
  re-checked against the user's permissions and audited in `ai_tool_executions`.
* The model never receives an organisation id it could change: tools are closures bound to the server-side
  auth context.
* Data sent to Anthropic consists of the user's question, the conversation's prior turns and tool results (tenant
  business data such as stock, sales and supplier names). Customer personal data is not exposed by any tool.
  Tenants must be told this before enabling the key (DPDP processor disclosure).
