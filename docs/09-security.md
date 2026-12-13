# Nodus AI — Security design and threat model

## Controls in place

| Area | Control |
|---|---|
| Passwords | Argon2id (argon2-cffi defaults). Minimum length 10 plus three character classes. Account lockout after 5 failures; login rate limit per IP and email. |
| Sessions | 15-minute JWT access tokens (HS256) carrying a server-side session id, so revoking the session revokes the token. Opaque 14-day refresh tokens, stored only as hashes and rotated on every use. Reusing a rotated token revokes the whole session (theft detection). |
| MFA | Optional TOTP (RFC 6238); setup secrets are single-use and time-limited. |
| One-time tokens | Password reset, email verification and invites are random, hashed at rest, single-use and expiring. Forgot-password replies are the same whether or not the account exists. |
| Authorisation | Every route requires an explicit permission; services re-check per location. The frontend's checks are cosmetic. |
| Tenancy | The organisation always comes from the authenticated session, never from request input. Every query filters on it. RLS policies are defence in depth on PostgreSQL (see 03-database). |
| Separation of duties | A different approver is required for large adjustments. Agents only draft. The assistant is read-only. |
| Input handling | Pydantic validation on all bodies; request size and type checks on uploads. CSV/XLSX export neutralises spreadsheet formulas (`=`, `+`, `-`, `@` prefixes). |
| Transport / headers | `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`; CSP on the nginx-served frontend. CORS restricted to configured origins. TLS terminates at the ingress (not in this repository). |
| Audit | Append-only `audit_logs` for mutations, logins and approvals; assistant tool calls in `ai_tool_executions`; agent steps in `agent_execution_logs`. |
| Secrets | Only from the environment. `.env` is git-ignored, and `.env.example` holds no values. The API refuses to start in staging or production with the development JWT secret. CI runs gitleaks. |
| Containers | Non-root user, slim base image, no secrets baked in; compose requires `POSTGRES_PASSWORD` to be set. |

## LLM-specific threats

| Threat | Mitigation |
|---|---|
| Prompt injection through uploaded documents or data fields | Retrieved text reaches the model only as tool-result data. Tools are read-only, so injected instructions cannot cause writes. Tool arguments are schema-validated, and tools are bound to the caller's auth context (no tenant id parameter exists). |
| Privilege escalation through tools | Only permitted tools are offered; every call is re-checked and audited; location scoping comes from the same services as the REST API. |
| Fabricated figures | The system prompt requires figures to come from tool results; tool summaries carry the numbers. The UI shows which tools produced each answer. This reduces the risk but does not eliminate it. |
| Unsafe clinical advice | No substitution data is exposed; the prompt forbids substitution and equivalence advice. Pilot transcript review is recommended. |
| Data egress to the LLM provider | Only enabled when `ANTHROPIC_API_KEY` is set. Tool outputs contain business data but no customer personal data. This must be disclosed to tenants. |
| Agent runaway or duplicate actions | Step limit, idempotency key, no approve/submit/send capability, failures rolled back. |

## Known gaps (to close before production)

1. The refresh token is kept in `sessionStorage` (exposed to XSS on the frontend origin). Move it to an httpOnly,
   SameSite=Strict cookie on the API origin.
2. The rate limiter's in-memory fallback is per process. Production must have Redis available.
3. RLS is not binding while the API uses the table-owner role (see 03-database).
4. No malware scanning of uploads (only text and spreadsheet formats are accepted today).
5. No automated dependency vulnerability scanning (add `pip-audit` and `npm audit` to CI) and no penetration test yet.
6. HTTPS, HSTS and key rotation for `JWT_SECRET` are deployment responsibilities and are not automated here.
