from fastapi import APIRouter

from app.api.v1.cron import router as cron_router
from app.modules.agents.router import router as agents_router
from app.modules.ai.router import router as ai_router
from app.modules.analytics.router import router as analytics_router
from app.modules.assistant.router import router as assistant_router
from app.modules.catalog.router import router as catalog_router
from app.modules.identity.router import auth_router, users_router
from app.modules.inventory.router import router as inventory_router
from app.modules.notifications.router import router as notifications_router
from app.modules.organization.router import router as org_router
from app.modules.purchasing.router import router as purchasing_router
from app.modules.sales.router import router as sales_router

api_router = APIRouter()
api_router.include_router(cron_router)
for r in (
    auth_router,
    users_router,
    org_router,
    catalog_router,
    inventory_router,
    sales_router,
    purchasing_router,
    notifications_router,
    analytics_router,
    ai_router,
    assistant_router,
    agents_router,
):
    api_router.include_router(r)
