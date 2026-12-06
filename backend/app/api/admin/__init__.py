"""Admin routes (``/api/v1/admin/*``). Every route carries the ``require_platform_admin`` guard."""

from fastapi import APIRouter

from app.api.admin import admin_me, tenants

router = APIRouter()
router.include_router(admin_me.router)
router.include_router(tenants.router)
