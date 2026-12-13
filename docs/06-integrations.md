# Nodus AI — External integrations

Each external dependency sits behind an adapter. When an integration is not configured, the fallback is
**labelled as simulated** wherever it surfaces. Nothing fakes success from a real provider.

| Integration | Adapter / location | Configured by | Fallback when unconfigured | Status |
|---|---|---|---|---|
| LLM (assistant), free option | `genai/providers.py` → `OpenRouterProvider` | `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` (default `nvidia/nemotron-3-ultra-550b-a55b:free`), `OPENROUTER_FALLBACK_MODELS` | Same rule-based fallback as below when no key is set. | Built |
| LLM (assistant), Claude | `genai/providers.py` → `ClaudeProvider` | `ANTHROPIC_API_KEY`, `LLM_MODEL` (default `claude-opus-5-5`) | `RuleBasedProvider`: keyword router over the same audited tools. The API returns `provider: "rule_based"` and `generated_by_llm: false`; the UI shows "Rule-based mode". | Built |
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

## OpenRouter usage details

* Selected when `OPENROUTER_API_KEY` is set (or `LLM_PROVIDER=openrouter`). Same permission-scoped, audited tools
  as the Claude path, over OpenRouter's OpenAI-compatible `/chat/completions` tool calling, at most 6 tool rounds.
* Default model: `nvidia/nemotron-3-ultra-550b-a55b:free`. It was the largest free model with tool calling and
  1M tokens of context in OpenRouter's catalogue on 2026-12-13. Free models come and go, so check
  https://openrouter.ai/models and change `OPENROUTER_MODEL` if it disappears. The fallbacks
  (`OPENROUTER_FALLBACK_MODELS`) are tried in order when the primary errors or is rate-limited.
  **Keep every fallback `:free`**, because OpenRouter bills the model that actually answered.
* Free-model limits (OpenRouter docs, 2026-12-13): 20 requests/minute, and 50 requests/day; that rises to 1000/day
  once at least 10 credits have been bought in total. One assistant question uses one request per tool round
  (usually 2–3). When rate-limited, the assistant says so.
* Privacy: OpenRouter's account settings (https://openrouter.ai/settings/privacy) control whether requests may be
  routed to providers that log or train on prompts. Free models may require allowing this, and doing so means
  tenant business data (stock, sales, supplier names, which is what the tools return) can be retained by the
  upstream provider. Decide this deliberately before using free models with real pharmacy data, and disclose it
  to tenants (DPDP processor disclosure).
