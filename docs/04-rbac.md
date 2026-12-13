# Nodus AI — Roles and permissions (RBAC)

* Permissions are fine-grained codes (`module:action`). Roles are sets of permissions.
* A user can hold several roles, each **org-wide** or **scoped to one location** (branch or warehouse). A
  location-scoped role grants its permissions only for that location's data.
* The backend checks permissions on every route (`require(...)`) and again at the service layer for the specific
  location being touched (`ctx.require(permission, location_id)`). The frontend hides what a user cannot do, but this
  is cosmetic only.
* Organisation owners and admins can create **custom roles** from the same permission set (`POST /roles`).
* The **Super Administrator** is a platform flag (`users.is_platform_admin`), not a tenant role. It has no access
  to tenant business endpoints. Platform-management endpoints are not built yet (see 05-implementation-status).
* Separation of duties enforced in code: a stock adjustment above ₹5,000 (configurable) needs approval by a
  *different* user; agent-drafted purchase orders need a human with `purchase:approve`; the assistant and agents
  hold no approve permission.

## Matrix (generated from `app/modules/identity/permissions.py`)

| Permission | org_owner | pharmacy_admin | branch_manager | chief_pharmacist | pharmacist | inventory_manager | purchase_manager | warehouse_manager | pharmacy_staff | finance_user | auditor | read_only_analyst |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `org:read` | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  |  | ✓ | ✓ |
| `org:manage` | ✓ | ✓ |  |  |  |  |  |  |  |  |  |  |
| `location:read` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `location:manage` | ✓ | ✓ |  |  |  |  |  |  |  |  |  |  |
| `user:read` | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  |  | ✓ |  |
| `user:manage` | ✓ | ✓ |  |  |  |  |  |  |  |  |  |  |
| `role:manage` | ✓ | ✓ |  |  |  |  |  |  |  |  |  |  |
| `audit:read` | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  |  | ✓ |  |
| `subscription:manage` | ✓ |  |  |  |  |  |  |  |  |  |  |  |
| `medicine:read` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |  | ✓ | ✓ |
| `medicine:manage` | ✓ | ✓ |  | ✓ |  | ✓ |  |  |  |  |  |  |
| `tax:manage` | ✓ | ✓ |  |  |  |  |  |  |  |  |  |  |
| `inventory:read` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `inventory:receive` | ✓ | ✓ | ✓ | ✓ |  | ✓ |  | ✓ |  |  |  |  |
| `inventory:issue` | ✓ | ✓ | ✓ |  |  | ✓ |  | ✓ |  |  |  |  |
| `inventory:adjust` | ✓ | ✓ | ✓ | ✓ |  | ✓ |  | ✓ |  |  |  |  |
| `inventory:adjust_approve` | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  |  |  |  |
| `inventory:transfer` | ✓ | ✓ | ✓ |  |  | ✓ |  | ✓ |  |  |  |  |
| `inventory:reconcile` | ✓ | ✓ | ✓ |  |  | ✓ |  | ✓ |  |  |  |  |
| `batch:recall` | ✓ | ✓ |  | ✓ |  |  |  |  |  |  |  |  |
| `sales:read` | ✓ | ✓ | ✓ | ✓ | ✓ |  |  |  | ✓ | ✓ | ✓ | ✓ |
| `sales:create` | ✓ | ✓ | ✓ | ✓ | ✓ |  |  |  | ✓ |  |  |  |
| `sales:refund` | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  |  |  |  |
| `sales:cancel` | ✓ | ✓ | ✓ |  |  |  |  |  |  |  |  |  |
| `customer:read` | ✓ | ✓ | ✓ | ✓ | ✓ |  |  |  | ✓ |  | ✓ |  |
| `customer:manage` | ✓ | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  |  |  |
| `supplier:read` | ✓ | ✓ | ✓ | ✓ |  | ✓ | ✓ | ✓ |  | ✓ | ✓ | ✓ |
| `supplier:manage` | ✓ | ✓ |  |  |  |  | ✓ |  |  |  |  |  |
| `purchase:read` | ✓ | ✓ | ✓ | ✓ |  | ✓ | ✓ | ✓ |  | ✓ | ✓ | ✓ |
| `purchase:create` | ✓ | ✓ | ✓ |  |  |  | ✓ |  |  |  |  |  |
| `purchase:approve` | ✓ | ✓ | ✓ |  |  |  | ✓ |  |  |  |  |  |
| `purchase:receive` | ✓ | ✓ | ✓ |  |  |  | ✓ | ✓ |  |  |  |  |
| `report:read` | ✓ | ✓ | ✓ | ✓ |  | ✓ | ✓ | ✓ |  | ✓ | ✓ | ✓ |
| `report:export` | ✓ | ✓ | ✓ |  |  |  | ✓ |  |  | ✓ |  |  |
| `finance:read` | ✓ | ✓ | ✓ | ✓ |  |  | ✓ |  |  | ✓ | ✓ | ✓ |
| `ai:read` | ✓ | ✓ | ✓ | ✓ |  | ✓ | ✓ |  |  |  | ✓ | ✓ |
| `ai:run` | ✓ | ✓ | ✓ |  |  | ✓ | ✓ |  |  |  |  |  |
| `assistant:use` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |  |  |  |  |  |
| `agent:run` | ✓ | ✓ | ✓ |  |  |  | ✓ |  |  |  |  |  |
| `agent:approve` | ✓ | ✓ | ✓ |  |  |  | ✓ |  |  |  |  |  |
| `anomaly:review` | ✓ | ✓ | ✓ | ✓ |  | ✓ |  |  |  |  |  |  |
| `notification:read` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |

- **org_owner** (Organization Owner): Full control of the organisation
- **pharmacy_admin** (Pharmacy Administrator): Administers users, locations and configuration
- **branch_manager** (Branch Manager): Runs a branch: stock, sales, purchasing approvals
- **chief_pharmacist** (Chief Pharmacist): Clinical and regulatory oversight, batch recalls
- **pharmacist** (Pharmacist): Dispenses and bills medicines
- **inventory_manager** (Inventory Manager): Owns stock accuracy
- **purchase_manager** (Purchase Manager): Owns procurement and supplier relationships
- **warehouse_manager** (Warehouse Manager): Runs warehouse receipts and transfers
- **pharmacy_staff** (Pharmacy Staff): Counter staff: billing and stock lookup
- **finance_user** (Finance / Accounts): Financial reporting and reconciliation
- **auditor** (Auditor): Read-only access including the audit trail
- **read_only_analyst** (Read-Only Analyst): Read-only analytics
