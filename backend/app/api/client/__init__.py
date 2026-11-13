"""Client routes (``/api/v1/client/*``). Every route declares ``Depends(require(<permission>))``."""

from fastapi import APIRouter

from app.api.client import tenant_me

router = APIRouter()
router.include_router(tenant_me.router)
