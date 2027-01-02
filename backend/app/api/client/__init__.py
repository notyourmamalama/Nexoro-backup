"""Client routes (``/api/v1/client/*``). Every route declares ``Depends(require(<permission>))``."""

from fastapi import APIRouter

from app.api.client import (
    agents,
    channels,
    connectors,
    files,
    knowledge,
    members,
    memory,
    monitoring,
    notices,
    people,
    profile,
    sandbox,
    skills,
    tasks,
    tenant_me,
    turns,
    usage,
)

router = APIRouter()
router.include_router(tenant_me.router)
router.include_router(profile.router)
router.include_router(members.router)
router.include_router(people.router)
router.include_router(notices.router)
router.include_router(agents.router)
router.include_router(skills.router)
router.include_router(memory.router)
router.include_router(tasks.router)
router.include_router(connectors.router)
router.include_router(channels.router)
router.include_router(monitoring.router)
router.include_router(knowledge.router)
router.include_router(usage.router)
router.include_router(sandbox.router)
router.include_router(turns.router)
router.include_router(files.router)
