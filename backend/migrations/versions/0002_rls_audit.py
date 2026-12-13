"""PostgreSQL hardening: append-only audit log and tenant row-level security.

Revision ID: 0002_rls_audit
Revises: 0001_initial

* audit_logs: UPDATE/DELETE/TRUNCATE are rejected by trigger.
* Row-level security policies on every table with organization_id. The API sets
  `app.current_org` per request (see app.api.deps). RLS is ENABLEd but not FORCEd, so the table owner role (the
  one running migrations) bypasses it; run the API as a separate non-owner role to make the policies binding.
  Application-level organisation filtering remains the primary control. No-op on other dialects.
"""

from __future__ import annotations

from alembic import op

revision = "0002_rls_audit"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

TENANT_TABLES = [
    "agent_workflows", "ai_conversations", "ai_tool_executions", "customers", "demand_forecasts",
    "document_sequences", "expiry_predictions", "goods_receipts", "human_approvals", "idempotency_keys",
    "inventory_anomalies", "inventory_items", "inventory_recommendations", "knowledge_chunks", "knowledge_documents",
    "manufacturers", "medicine_batches", "medicine_categories", "medicines", "ml_model_registry", "notifications",
    "organization_subscriptions", "purchase_orders", "sales", "sales_returns", "stock_adjustments",
    "stock_locations", "stock_movements", "stock_transfers", "stockout_predictions", "supplier_medicines",
    "suppliers",
]
# organization_id is nullable here (platform/system rows); NULL rows stay visible.
SHARED_TABLES = ["audit_logs", "roles", "tax_rates", "users"]


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
        CREATE OR REPLACE FUNCTION nodus_audit_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs is append-only';
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER audit_logs_no_update BEFORE UPDATE OR DELETE ON audit_logs
        FOR EACH ROW EXECUTE FUNCTION nodus_audit_immutable();
    """)
    op.execute("""
        CREATE TRIGGER audit_logs_no_truncate BEFORE TRUNCATE ON audit_logs
        FOR EACH STATEMENT EXECUTE FUNCTION nodus_audit_immutable();
    """)
    current = "NULLIF(current_setting('app.current_org', true), '')::uuid"
    for t in TENANT_TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_isolation ON {t} USING (organization_id = {current}) "
                   f"WITH CHECK (organization_id = {current})")
    for t in SHARED_TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_isolation ON {t} USING (organization_id IS NULL OR organization_id = {current}) "
                   f"WITH CHECK (organization_id IS NULL OR organization_id = {current})")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for t in TENANT_TABLES + SHARED_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
        op.execute(f"ALTER TABLE {t} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_update ON audit_logs")
    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_truncate ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS nodus_audit_immutable()")
