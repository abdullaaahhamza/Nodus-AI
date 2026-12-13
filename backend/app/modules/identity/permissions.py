"""Permission catalogue and the 13 system roles. This file is the single source of truth for RBAC;
`docs/04-rbac-matrix.md` is generated from it by `scripts/gen_rbac_doc.py`."""

from __future__ import annotations

PERMISSIONS: dict[str, str] = {
    # organisation & identity
    "org:read": "View organisation profile and settings",
    "org:manage": "Edit organisation profile and settings",
    "location:read": "View branches and warehouses",
    "location:manage": "Create and edit branches and warehouses",
    "user:read": "View users",
    "user:manage": "Invite, suspend and edit users and role assignments",
    "role:manage": "Create and edit custom roles",
    "audit:read": "View audit logs",
    "subscription:manage": "Manage subscription and billing",
    # catalogue
    "medicine:read": "View medicine catalogue",
    "medicine:manage": "Create, edit and import medicines",
    "tax:manage": "Manage GST rate configuration",
    # inventory
    "inventory:read": "View stock, batches and movements",
    "inventory:receive": "Record stock-in",
    "inventory:issue": "Record stock-out (non-sale)",
    "inventory:adjust": "Request stock adjustments",
    "inventory:adjust_approve": "Approve stock adjustments above threshold",
    "inventory:transfer": "Transfer stock between locations",
    "inventory:reconcile": "Perform physical stock reconciliation",
    "batch:recall": "Recall or quarantine batches",
    # sales
    "sales:read": "View sales and invoices",
    "sales:create": "Create sales (POS)",
    "sales:refund": "Process returns and refunds",
    "sales:cancel": "Cancel invoices",
    "customer:read": "View customer records",
    "customer:manage": "Create and edit customer records",
    # purchasing
    "supplier:read": "View suppliers",
    "supplier:manage": "Create and edit suppliers",
    "purchase:read": "View purchase orders and receipts",
    "purchase:create": "Create purchase orders",
    "purchase:approve": "Approve purchase orders",
    "purchase:receive": "Record goods receipts",
    # analytics & AI
    "report:read": "View dashboards and reports",
    "report:export": "Export reports",
    "finance:read": "View financial figures (valuation, margins)",
    "ai:read": "View forecasts, predictions and recommendations",
    "ai:run": "Trigger model training and forecast runs",
    "assistant:use": "Use the Nodus Intelligence Assistant",
    "agent:run": "Start agent workflows",
    "agent:approve": "Approve agent-generated drafts",
    "anomaly:review": "Review inventory anomalies",
    "notification:read": "View own notifications",
}

_ALL = set(PERMISSIONS)
_READ = {p for p in _ALL if p.endswith(":read")}

SYSTEM_ROLES: dict[str, tuple[str, str, set[str]]] = {
    # code: (name, description, permissions)
    "org_owner": ("Organization Owner", "Full control of the organisation", _ALL),
    "pharmacy_admin": (
        "Pharmacy Administrator",
        "Administers users, locations and configuration",
        _ALL - {"subscription:manage"},
    ),
    "branch_manager": (
        "Branch Manager",
        "Runs a branch: stock, sales, purchasing approvals",
        _READ
        | {
            "inventory:receive",
            "inventory:issue",
            "inventory:adjust",
            "inventory:adjust_approve",
            "inventory:transfer",
            "inventory:reconcile",
            "sales:create",
            "sales:refund",
            "sales:cancel",
            "customer:manage",
            "purchase:create",
            "purchase:approve",
            "purchase:receive",
            "report:export",
            "ai:run",
            "assistant:use",
            "agent:run",
            "agent:approve",
            "anomaly:review",
        }
        - {"audit:read"},
    ),
    "chief_pharmacist": (
        "Chief Pharmacist",
        "Clinical and regulatory oversight, batch recalls",
        _READ
        | {
            "medicine:manage",
            "batch:recall",
            "inventory:adjust",
            "inventory:adjust_approve",
            "inventory:receive",
            "sales:create",
            "sales:refund",
            "customer:manage",
            "assistant:use",
            "anomaly:review",
        }
        - {"finance:read", "audit:read"},
    ),
    "pharmacist": (
        "Pharmacist",
        "Dispenses and bills medicines",
        {
            "medicine:read",
            "inventory:read",
            "sales:read",
            "sales:create",
            "customer:read",
            "customer:manage",
            "location:read",
            "assistant:use",
            "notification:read",
        },
    ),
    "inventory_manager": (
        "Inventory Manager",
        "Owns stock accuracy",
        {
            "medicine:read",
            "medicine:manage",
            "inventory:read",
            "inventory:receive",
            "inventory:issue",
            "inventory:adjust",
            "inventory:transfer",
            "inventory:reconcile",
            "location:read",
            "report:read",
            "ai:read",
            "ai:run",
            "assistant:use",
            "anomaly:review",
            "supplier:read",
            "purchase:read",
            "notification:read",
        },
    ),
    "purchase_manager": (
        "Purchase Manager",
        "Owns procurement and supplier relationships",
        {
            "medicine:read",
            "inventory:read",
            "supplier:read",
            "supplier:manage",
            "purchase:read",
            "purchase:create",
            "purchase:approve",
            "purchase:receive",
            "location:read",
            "report:read",
            "report:export",
            "ai:read",
            "ai:run",
            "assistant:use",
            "agent:run",
            "agent:approve",
            "finance:read",
            "notification:read",
        },
    ),
    "warehouse_manager": (
        "Warehouse Manager",
        "Runs warehouse receipts and transfers",
        {
            "medicine:read",
            "inventory:read",
            "inventory:receive",
            "inventory:issue",
            "inventory:transfer",
            "inventory:reconcile",
            "inventory:adjust",
            "purchase:read",
            "purchase:receive",
            "supplier:read",
            "location:read",
            "report:read",
            "notification:read",
        },
    ),
    "pharmacy_staff": (
        "Pharmacy Staff",
        "Counter staff: billing and stock lookup",
        {
            "medicine:read",
            "inventory:read",
            "sales:create",
            "sales:read",
            "customer:read",
            "location:read",
            "notification:read",
        },
    ),
    "finance_user": (
        "Finance / Accounts",
        "Financial reporting and reconciliation",
        {
            "sales:read",
            "purchase:read",
            "supplier:read",
            "report:read",
            "report:export",
            "finance:read",
            "inventory:read",
            "location:read",
            "notification:read",
        },
    ),
    "auditor": ("Auditor", "Read-only access including the audit trail", _READ),
    "read_only_analyst": (
        "Read-Only Analyst",
        "Read-only analytics",
        _READ - {"audit:read", "user:read", "customer:read"},
    ),
}

# The Super Administrator is a platform role (users.is_platform_admin) and is intentionally *not* granted
# implicit access to tenant business data. See docs/01-SRS.md, conflict C2.
PLATFORM_PERMISSIONS = {"platform:manage_orgs", "platform:manage_plans"}
