from fastapi import APIRouter, Depends

from app.api.deps import limit_api_requests
from app.api.routes.actions import router as actions_router
from app.api.routes.admin import router as admin_router
from app.api.routes.auth import router as auth_router
from app.api.routes.chat import router as chat_router
from app.api.routes.documents import router as documents_router
from app.api.routes.health import router as health_router
from app.api.routes.public import router as public_router
from app.api.routes.store import router as store_router
from app.api.routes.tickets import router as tickets_router
from app.api.routes.widget import router as widget_router

api_router = APIRouter()
# Probes from the platform and the load balancer are never rate limited.
api_router.include_router(health_router)

limited = APIRouter(dependencies=[Depends(limit_api_requests)])
limited.include_router(public_router)
limited.include_router(auth_router)
limited.include_router(admin_router)
limited.include_router(documents_router)
limited.include_router(store_router)
limited.include_router(chat_router)
limited.include_router(tickets_router)
limited.include_router(actions_router)
limited.include_router(widget_router)
api_router.include_router(limited)
