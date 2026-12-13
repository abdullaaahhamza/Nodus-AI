"""Import every module's models so Base.metadata is complete (used by Alembic and tests)."""

from app.db.base import Base  # noqa: F401
from app.modules.agents import models as agents_models  # noqa: F401
from app.modules.ai import models as ai_models  # noqa: F401
from app.modules.assistant import models as assistant_models  # noqa: F401
from app.modules.catalog import models as catalog_models  # noqa: F401
from app.modules.identity import models as identity_models  # noqa: F401
from app.modules.inventory import models as inventory_models  # noqa: F401
from app.modules.notifications import models as notification_models  # noqa: F401
from app.modules.organization import models as organization_models  # noqa: F401
from app.modules.purchasing import models as purchasing_models  # noqa: F401
from app.modules.sales import models as sales_models  # noqa: F401
