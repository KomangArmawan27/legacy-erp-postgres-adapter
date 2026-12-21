from app.modules.meta.router import router
from app.modules.meta.service import MetaService

meta_service = MetaService()

__all__ = ["MetaService", "meta_service", "router"]
