from app.routes.internal import router as internal_router
from app.routes.web import router

router.include_router(internal_router)

__all__ = ["router"]
