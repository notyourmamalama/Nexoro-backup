# ruff: noqa: S608 - every interpolation is a module constant or a fixed column name, never input
"""PostgreSQL skill repository as ``nexoro_app`` (DECISIONS S3b, migration ``sk1_0001``).

Each call is ONE transaction under the signed tenant context (``app.db.tenant_tx``); row-level
security isolates the tenant and each statement also names ``tenant_id``. The tables use composite
foreign keys ``(…_id, tenant_id)``, so a version can only belong to a skill of its own tenant and an
assignment can only join an agent and a skill version of its own tenant, whatever the application
does. Publishing a version locks the skill row first (``UPDATE … latest_version + 1``), so two
concurrent publishes get distinct numbers. Column names in UPDATEs are fixed, values are bound.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import ValidationError
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.skills.errors import ConflictError
from app.skills.models import (
    AssignedSkill,
    Assignment,
    Skill,
    SkillContent,
    SkillCreate,
    SkillUpdate,
    SkillVersion,
    SkillVersionCreate,
)

Row = Sequence[Any]

_SKILL = "id, tenant_id, name, description, enabled, latest_version, created_at, updated_at"
_VERSION = (
    "skill_id, tenant_id, version, instructions, required_tools, input_schema, output_schema,"
    " created_at"
)
_EDITABLE = ("name", "description", "enabled")  # the UPDATE column grant, besides the version

_INSERT_SKILL = (
    "INSERT INTO nexoro.skills (id, tenant_id, name, description, enabled, latest_version) "
    f"VALUES (%s, %s, %s, %s, %s, 1) RETURNING {_SKILL}"
)
_INSERT_VERSION = (
    "INSERT INTO nexoro.skill_versions (skill_id, tenant_id, version, instructions, "
    "required_tools, input_schema, output_schema) VALUES (%s, %s, %s, %s, %s, %s, %s) "
    f"RETURNING {_VERSION}"
)
_GET_SKILL = f"SELECT {_SKILL} FROM nexoro.skills WHERE tenant_id = %s AND id = %s"
_LIST_SKILLS = f"SELECT {_SKILL} FROM nexoro.skills WHERE tenant_id = %s ORDER BY created_at, id"
_NEXT_VERSION = (
    "UPDATE nexoro.skills SET latest_version = latest_version + 1, updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s RETURNING latest_version"
)
_GET_VERSION = (
    f"SELECT {_VERSION} FROM nexoro.skill_versions "
    "WHERE tenant_id = %s AND skill_id = %s AND version = %s"
)
_ASSIGN = (
    "INSERT INTO nexoro.agent_skills (tenant_id, agent_id, skill_id, version) "
    "VALUES (%s, %s, %s, %s) RETURNING agent_id, skill_id, version, assigned_at"
)
_UNASSIGN = (
    "DELETE FROM nexoro.agent_skills WHERE tenant_id = %s AND agent_id = %s AND skill_id = %s "
    "RETURNING skill_id"
)
_LIST_ASSIGNED = (
    "SELECT a.agent_id, a.skill_id, s.name, a.assigned_at, "
    + ", ".join(f"v.{c.strip()}" for c in _VERSION.split(","))
    + " FROM nexoro.agent_skills AS a "
    "JOIN nexoro.skills AS s ON s.id = a.skill_id AND s.tenant_id = a.tenant_id "
    "JOIN nexoro.skill_versions AS v ON v.skill_id = a.skill_id AND v.version = a.version "
    "AND v.tenant_id = a.tenant_id WHERE a.tenant_id = %s AND a.agent_id = %s "
    "ORDER BY a.assigned_at, a.skill_id"
)

_UNIQUE_VIOLATION = "23505"
_FOREIGN_KEY_VIOLATION = "23503"
_ASSIGN_ERRORS = {
    _UNIQUE_VIOLATION: ConflictError,  # the agent already has this skill
    _FOREIGN_KEY_VIOLATION: TenantNotFoundError,  # no such agent or skill version in this tenant
}


def _corrupt() -> InfrastructureUnavailableError:
    return InfrastructureUnavailableError(InfrastructureReason.DATABASE)


def _as_skill(row: Row, tenant_id: UUID) -> Skill:
    skill = Skill(
        id=row[0],
        tenant_id=row[1],
        name=row[2],
        description=row[3],
        enabled=row[4],
        latest_version=row[5],
        created_at=row[6],
        updated_at=row[7],
    )
    if skill.tenant_id != tenant_id:  # RLS never returns this; refuse if it ever did
        raise _corrupt()
    return skill


def _as_version(row: Row, tenant_id: UUID) -> SkillVersion:
    try:
        version = SkillVersion(
            skill_id=row[0],
            tenant_id=row[1],
            version=row[2],
            instructions=row[3],
            required_tools=row[4],
            input_schema=row[5],
            output_schema=row[6],
            created_at=row[7],
        )
    except ValidationError:
        raise _corrupt() from None  # stored data that is not a valid version: never served
    if version.tenant_id != tenant_id:
        raise _corrupt()
    return version


def _content_params(content: SkillContent) -> tuple[Any, ...]:
    return (
        content.instructions,
        Jsonb([t.model_dump() for t in content.required_tools]),
        Jsonb(content.input_schema),
        Jsonb(content.output_schema),
    )


def _rows(connection: Connection, sql: str, params: tuple[Any, ...]) -> list[Row]:
    return [tuple(r) for r in connection.exec_driver_sql(sql, params).all()]


class PostgresSkillRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any, known: Any = None) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, known)

    def create_skill(self, principal: TenantPrincipal, data: SkillCreate) -> Skill:
        tenant = principal.tenant.tenant_id

        def work(connection: Connection) -> Skill:
            rows = _rows(
                connection,
                _INSERT_SKILL,
                (uuid4(), tenant, data.name, data.description, data.enabled),
            )
            if len(rows) != 1:
                raise _corrupt()
            skill = _as_skill(rows[0], tenant)
            stored = _rows(
                connection, _INSERT_VERSION, (skill.id, tenant, 1, *_content_params(data))
            )
            if len(stored) != 1:
                raise _corrupt()
            return skill

        skill: Skill = self._run(principal, work)
        return skill

    def get_skill(self, principal: TenantPrincipal, skill_id: UUID) -> Skill | None:
        tenant = principal.tenant.tenant_id
        rows = self._run(principal, lambda c: _rows(c, _GET_SKILL, (tenant, skill_id)))
        if len(rows) > 1:
            raise _corrupt()
        return _as_skill(rows[0], tenant) if rows else None

    def list_skills(self, principal: TenantPrincipal) -> list[Skill]:
        tenant = principal.tenant.tenant_id
        rows = self._run(principal, lambda c: _rows(c, _LIST_SKILLS, (tenant,)))
        return [_as_skill(row, tenant) for row in rows]

    def update_skill(
        self, principal: TenantPrincipal, skill_id: UUID, changes: SkillUpdate
    ) -> Skill | None:
        fields = changes.model_dump(exclude_none=True)
        if not fields:
            return self.get_skill(principal, skill_id)
        assigned = [name for name in _EDITABLE if name in fields]
        tenant = principal.tenant.tenant_id
        sql = (
            "UPDATE nexoro.skills SET "
            + ", ".join(f"{name} = %s" for name in assigned)
            + f", updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s RETURNING {_SKILL}"
        )
        params = (*(fields[n] for n in assigned), tenant, skill_id)
        rows = self._run(principal, lambda c: _rows(c, sql, params))
        if len(rows) > 1:
            raise _corrupt()
        return _as_skill(rows[0], tenant) if rows else None

    def publish_version(
        self, principal: TenantPrincipal, skill_id: UUID, data: SkillVersionCreate
    ) -> SkillVersion | None:
        tenant = principal.tenant.tenant_id

        def work(connection: Connection) -> SkillVersion | None:
            numbered = _rows(connection, _NEXT_VERSION, (tenant, skill_id))  # locks the skill row
            if not numbered:
                return None
            rows = _rows(
                connection,
                _INSERT_VERSION,
                (skill_id, tenant, numbered[0][0], *_content_params(data)),
            )
            if len(rows) != 1:
                raise _corrupt()
            return _as_version(rows[0], tenant)

        version: SkillVersion | None = self._run(principal, work)
        return version

    def get_version(
        self, principal: TenantPrincipal, skill_id: UUID, version: int
    ) -> SkillVersion | None:
        tenant = principal.tenant.tenant_id
        rows = self._run(principal, lambda c: _rows(c, _GET_VERSION, (tenant, skill_id, version)))
        if len(rows) > 1:
            raise _corrupt()
        return _as_version(rows[0], tenant) if rows else None

    def assign(
        self, principal: TenantPrincipal, agent_id: UUID, skill_id: UUID, version: int
    ) -> Assignment:
        tenant = principal.tenant.tenant_id
        rows = self._run(
            principal,
            lambda c: _rows(c, _ASSIGN, (tenant, agent_id, skill_id, version)),
            _ASSIGN_ERRORS,
        )
        if len(rows) != 1:
            raise _corrupt()
        return Assignment(
            agent_id=rows[0][0], skill_id=rows[0][1], version=rows[0][2], assigned_at=rows[0][3]
        )

    def unassign(self, principal: TenantPrincipal, agent_id: UUID, skill_id: UUID) -> bool:
        tenant = principal.tenant.tenant_id
        rows = self._run(principal, lambda c: _rows(c, _UNASSIGN, (tenant, agent_id, skill_id)))
        if len(rows) > 1:
            raise _corrupt()
        return bool(rows)

    def list_assignments(self, principal: TenantPrincipal, agent_id: UUID) -> list[AssignedSkill]:
        tenant = principal.tenant.tenant_id
        rows = self._run(principal, lambda c: _rows(c, _LIST_ASSIGNED, (tenant, agent_id)))
        return [
            AssignedSkill(
                agent_id=row[0],
                skill_id=row[1],
                skill_name=row[2],
                assigned_at=row[3],
                skill=_as_version(row[4:], tenant),
            )
            for row in rows
        ]
