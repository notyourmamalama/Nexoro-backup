"""Staff create a client workspace: one call to ``nexoro_admin.create_tenant`` (``ad1_0001``).

The database decides. The context is signed for the staff user and the NEW tenant, with a one-use
claim naming exactly this creation; the function re-checks the signature, the claim and that the
user is an active platform admin. Failures: 42501 is 403, bad details 422, a clash 409, else a
generic 503 (never the driver's text).
"""

import logging
from typing import Any, Protocol
from uuid import UUID, uuid4

import psycopg
import sqlalchemy.exc
from sqlalchemy.engine import Engine

from app.core.security.contracts import PermissionDeniedError
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.principal_context import SETTING_NAME
from app.db.tenant_context import (
    UNUSED_GRACE_DAYS,
    AgentConfigure,
    AgentStopChange,
    ChannelCreate,
    ConnectionCreate,
    CredentialRead,
    DispatchEnrollment,
    EntitlementChange,
    GlobalStopChange,
    MonitorRead,
    PermissionChange,
    PlanDefinition,
    PlanList,
    SkillAssignment,
    SpecialistAdd,
    SubscriptionChange,
    SubscriptionRead,
    TenantContextSigner,
    TenantCreation,
    TenantListRead,
    TenantStatusChange,
    WorkspaceNameChange,
)
from app.skills.errors import ConflictError, InvalidReferenceError
from app.usage.budget_sql import MAX_LIMIT

logger = logging.getLogger("nexoro.db")
_TXID = "SELECT pg_catalog.txid_current()"
_SET_CONTEXT = f"SELECT pg_catalog.set_config('{SETTING_NAME}', %s, true)"
_CALL = "SELECT nexoro_admin.create_tenant(%s, %s, %s, %s)"
_SET_STATUS = "SELECT nexoro_admin.set_tenant_status(%s, %s, %s)"
_SET_AGENT_STOP = "SELECT nexoro_admin.set_agent_stop(%s, %s, %s, %s)"
_CONFIGURE_AGENT = "SELECT nexoro_admin.configure_agent(%s, %s, %s, %s, %s, %s)"
_ASSIGN_SKILL = "SELECT nexoro_admin.assign_skill(%s, %s, %s, %s)"
_UNASSIGN_SKILL = "SELECT nexoro_admin.unassign_skill(%s, %s, %s)"
_CREATE_CONNECTION = "SELECT nexoro_admin.create_connection(%s, %s, %s, %s, %s, %s, %s, %s)"
_READ_CREDENTIAL = "SELECT nexoro_admin.read_credential(%s, %s)"
_CREATE_CHANNEL = "SELECT nexoro_admin.create_channel(%s, %s, %s, %s, %s, %s, %s, %s)"
_MONITOR_TENANT = "SELECT nexoro_admin.monitor_tenant(%s, %s)"
_MONITOR_TASK = "SELECT nexoro_admin.monitor_task(%s, %s)"
_SET_ENTITLEMENTS = "SELECT nexoro_admin.set_entitlements(%s, %s, %s)"
_SET_PLAN = "SELECT nexoro_admin.set_plan(%s, %s, %s, %s, %s, %s, %s)"
_SET_SUBSCRIPTION = "SELECT nexoro_admin.set_subscription(%s, %s, %s, %s)"
_READ_SUBSCRIPTION = "SELECT nexoro_admin.read_subscription(%s)"
_LIST_PLANS = "SELECT nexoro_admin.list_plans()"
_SET_NAME = "SELECT nexoro_admin.set_workspace_name(%s, %s)"
_LIST_TENANTS = "SELECT nexoro_admin.list_tenants(%s, %s, %s, %s)"
_PERMISSION_SQL = {
    "set_channel_access": "SELECT nexoro_admin.set_channel_access(%s, %s, %s, %s)",
    "remove_channel_access": "SELECT nexoro_admin.remove_channel_access(%s, %s, %s)",
    "grant_connection": "SELECT nexoro_admin.grant_connection(%s, %s, %s)",
    "ungrant_connection": "SELECT nexoro_admin.ungrant_connection(%s, %s, %s)",
}
_ADD_SPECIALIST = "SELECT nexoro_admin.add_specialist(%s, %s, %s, %s, %s, %s, %s)"
_SET_EXECUTION_STOP = "SELECT nexoro_admin.set_execution_stop(%s, %s)"
_EXECUTION_STOPPED = "SELECT nexoro_admin.execution_stopped()"
_ENROLL_DISPATCH = "SELECT nexoro_admin.enroll_dispatch(%s, %s)"
NIL_TENANT = UUID(int=0)  # a global change belongs to no workspace
_ERRORS: dict[str, type[Exception]] = {
    "42501": PermissionDeniedError,
    "22023": InvalidReferenceError,
    "23514": InvalidReferenceError,
    "23505": ConflictError,
}
MAX_TOKEN_LIMIT = MAX_LIMIT


def _mapped(error: BaseException) -> Exception:
    state = getattr(getattr(error, "orig", error), "sqlstate", None)
    if isinstance(state, str) and state in _ERRORS:
        return _ERRORS[state]()
    logger.warning("admin tenant change failed")  # the category only
    return InfrastructureUnavailableError(InfrastructureReason.DATABASE)


class AdminTenantRepository(Protocol):
    def create_tenant(
        self, staff_user_id: UUID, owner_id: UUID, status: str, token_limit: int | None
    ) -> UUID: ...

    def set_status(
        self, staff_user_id: UUID, tenant_id: UUID, status: str, reason: str
    ) -> None: ...

    def set_agent_stop(
        self, staff_user_id: UUID, tenant_id: UUID, agent_id: UUID, stopped: bool, reason: str
    ) -> None: ...

    def add_specialist(
        self,
        staff_user_id: UUID,
        tenant_id: UUID,
        name: str,
        description: str,
        instructions: str,
        tier: str,
        role: str,
    ) -> UUID: ...

    def configure_agent(
        self,
        staff_user_id: UUID,
        tenant_id: UUID,
        agent_id: UUID,
        instructions: str,
        tier: str,
        limit_mode: str,
        token_limit: int | None,
    ) -> int: ...

    def assign_skill(
        self, staff_user_id: UUID, tenant_id: UUID, agent_id: UUID, skill_id: UUID, version: int
    ) -> list[str]: ...

    def unassign_skill(
        self, staff_user_id: UUID, tenant_id: UUID, agent_id: UUID, skill_id: UUID
    ) -> None: ...

    def create_connection(self, staff_user_id: UUID, new: ConnectionCreate) -> None: ...

    def read_credential(
        self, staff_user_id: UUID, tenant_id: UUID, connection_id: UUID
    ) -> dict[str, Any]: ...

    def create_channel(self, staff_user_id: UUID, new: ChannelCreate) -> None: ...

    def change_permission(self, staff_user_id: UUID, change: PermissionChange) -> None: ...

    def set_entitlements(self, staff_user_id: UUID, change: EntitlementChange) -> None: ...
    def set_plan(self, staff_user_id: UUID, plan: PlanDefinition) -> None: ...
    def set_subscription(self, staff_user_id: UUID, change: SubscriptionChange) -> None: ...
    def read_subscription(self, staff_user_id: UUID, tenant_id: UUID) -> dict[str, Any]: ...
    def list_plans(self, staff_user_id: UUID) -> list[dict[str, Any]]: ...
    def set_name(self, staff_user_id: UUID, tenant_id: UUID, name: str) -> None: ...
    def list_tenants(
        self,
        staff_user_id: UUID,
        status: str | None,
        tenant_id: UUID | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]: ...

    def monitor_tenant(
        self, staff_user_id: UUID, tenant_id: UUID, window: int
    ) -> dict[str, Any]: ...

    def monitor_task(
        self, staff_user_id: UUID, tenant_id: UUID, task_id: UUID
    ) -> dict[str, Any]: ...

    def set_execution_stop(self, staff_user_id: UUID, stopped: bool, reason: str) -> None: ...

    def execution_stopped(self, staff_user_id: UUID) -> bool: ...

    def enroll_dispatch(self, staff_user_id: UUID, tenant_id: UUID) -> UUID: ...


class PostgresAdminTenantRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def create_tenant(
        self, staff_user_id: UUID, owner_id: UUID, status: str, token_limit: int | None
    ) -> UUID:
        tenant = uuid4()
        creation = TenantCreation(tenant, owner_id, status, token_limit)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant, int(txid), creation=creation)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(_CALL, (tenant, owner_id, status, token_limit))
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None
        return tenant

    def set_status(self, staff_user_id: UUID, tenant_id: UUID, status: str, reason: str) -> None:
        change = TenantStatusChange(tenant_id, status, reason)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant_id, int(txid), status_change=change)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(_SET_STATUS, (tenant_id, status, reason))
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def set_agent_stop(
        self, staff_user_id: UUID, tenant_id: UUID, agent_id: UUID, stopped: bool, reason: str
    ) -> None:
        change = AgentStopChange(tenant_id, agent_id, stopped, reason)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant_id, int(txid), agent_stop=change)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(_SET_AGENT_STOP, (tenant_id, agent_id, stopped, reason))
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def add_specialist(
        self,
        staff_user_id: UUID,
        tenant_id: UUID,
        name: str,
        description: str,
        instructions: str,
        tier: str,
        role: str,
    ) -> UUID:
        agent = uuid4()
        add = SpecialistAdd(tenant_id, agent, name, description, instructions, tier, role)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant_id, int(txid), specialist=add)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(
                    _ADD_SPECIALIST,
                    (tenant_id, agent, name, description, instructions, tier, role),
                )
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None
        return agent

    def configure_agent(
        self,
        staff_user_id: UUID,
        tenant_id: UUID,
        agent_id: UUID,
        instructions: str,
        tier: str,
        limit_mode: str,
        token_limit: int | None,
    ) -> int:
        change = AgentConfigure(tenant_id, agent_id, instructions, tier, limit_mode, token_limit)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant_id, int(txid), configure=change)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                version = c.exec_driver_sql(
                    _CONFIGURE_AGENT,
                    (tenant_id, agent_id, instructions, tier, limit_mode, token_limit),
                ).scalar_one()
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None
        return int(version)

    def assign_skill(
        self, staff_user_id: UUID, tenant_id: UUID, agent_id: UUID, skill_id: UUID, version: int
    ) -> list[str]:
        change = SkillAssignment(tenant_id, agent_id, skill_id, version)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant_id, int(txid), skill=change)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                tools = c.exec_driver_sql(
                    _ASSIGN_SKILL, (tenant_id, agent_id, skill_id, version)
                ).scalar_one()
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None
        return [str(t["name"]) for t in tools]

    def unassign_skill(
        self, staff_user_id: UUID, tenant_id: UUID, agent_id: UUID, skill_id: UUID
    ) -> None:
        change = SkillAssignment(tenant_id, agent_id, skill_id)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant_id, int(txid), skill=change)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(_UNASSIGN_SKILL, (tenant_id, agent_id, skill_id))
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def create_connection(self, staff_user_id: UUID, new: ConnectionCreate) -> None:
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, new.tenant_id, int(txid), integration=new)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(
                    _CREATE_CONNECTION,
                    (
                        new.tenant_id,
                        new.connection_id,
                        new.connector_id,
                        new.label,
                        list(new.scopes),
                        new.key_id,
                        new.nonce,
                        new.ciphertext,
                    ),
                )
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def read_credential(
        self, staff_user_id: UUID, tenant_id: UUID, connection_id: UUID
    ) -> dict[str, Any]:
        read = CredentialRead(tenant_id, connection_id)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant_id, int(txid), integration=read)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                found = c.exec_driver_sql(_READ_CREDENTIAL, (tenant_id, connection_id)).scalar_one()
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None
        return dict(found)

    def create_channel(self, staff_user_id: UUID, new: ChannelCreate) -> None:
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, new.tenant_id, int(txid), integration=new)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(
                    _CREATE_CHANNEL,
                    (
                        new.tenant_id,
                        new.channel_id,
                        new.connection_id,
                        new.provider,
                        new.external_id,
                        new.address,
                        new.agent_id,
                        new.can_send,
                    ),
                )
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def change_permission(self, staff_user_id: UUID, change: PermissionChange) -> None:
        args: tuple[Any, ...] = (change.tenant_id, change.target_id, change.agent_id)
        if change.can_send is not None:
            args += (change.can_send,)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(
                    staff_user_id, change.tenant_id, int(txid), permission=change
                )
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(_PERMISSION_SQL[change.action], args)
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def set_entitlements(self, staff_user_id: UUID, change: EntitlementChange) -> None:
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(
                    staff_user_id, change.tenant_id, int(txid), entitlements=change
                )
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(
                    _SET_ENTITLEMENTS,
                    (change.tenant_id, change.mailboxes_enabled, change.max_agents),
                )
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def set_plan(self, staff_user_id: UUID, plan: PlanDefinition) -> None:
        args = (
            plan.code,
            plan.name,
            plan.mailboxes_enabled,
            plan.max_agents,
            plan.max_desktops,
            plan.max_concurrent_tasks,
            plan.active,
        )
        self._signed(staff_user_id, NIL_TENANT, _SET_PLAN, args, billing=plan)

    def set_subscription(self, staff_user_id: UUID, change: SubscriptionChange) -> None:
        args = (change.tenant_id, change.plan_code, change.state, UNUSED_GRACE_DAYS)
        self._signed(staff_user_id, change.tenant_id, _SET_SUBSCRIPTION, args, billing=change)

    def read_subscription(self, staff_user_id: UUID, tenant_id: UUID) -> dict[str, Any]:
        read = SubscriptionRead(tenant_id)
        return dict(
            self._signed(staff_user_id, tenant_id, _READ_SUBSCRIPTION, (tenant_id,), billing=read)
        )

    def list_plans(self, staff_user_id: UUID) -> list[dict[str, Any]]:
        return list(self._signed(staff_user_id, NIL_TENANT, _LIST_PLANS, (), billing=PlanList()))

    def set_name(self, staff_user_id: UUID, tenant_id: UUID, name: str) -> None:
        change = WorkspaceNameChange(tenant_id, name)
        self._signed(staff_user_id, tenant_id, _SET_NAME, (tenant_id, name), workspace=change)

    def list_tenants(
        self,
        staff_user_id: UUID,
        status: str | None,
        tenant_id: UUID | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        args = (status, tenant_id, limit, offset)
        read = TenantListRead(*args)
        return dict(self._signed(staff_user_id, NIL_TENANT, _LIST_TENANTS, args, workspace=read))

    def _signed(
        self, staff_user_id: UUID, scope: UUID, sql: str, args: tuple[Any, ...], **claim: Any
    ) -> Any:
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                c.exec_driver_sql(
                    _SET_CONTEXT, (self._signer.sign(staff_user_id, scope, int(txid), **claim),)
                )
                return c.exec_driver_sql(sql, args).scalar()
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def monitor_tenant(self, staff_user_id: UUID, tenant_id: UUID, window: int) -> dict[str, Any]:
        read = MonitorRead(tenant_id, window=window)
        return self._read(staff_user_id, read, _MONITOR_TENANT, (tenant_id, window))

    def monitor_task(self, staff_user_id: UUID, tenant_id: UUID, task_id: UUID) -> dict[str, Any]:
        read = MonitorRead(tenant_id, task_id=task_id)
        return self._read(staff_user_id, read, _MONITOR_TASK, (tenant_id, task_id))

    def _read(
        self, staff_user_id: UUID, read: MonitorRead, sql: str, args: tuple[Any, ...]
    ) -> dict[str, Any]:
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, read.tenant_id, int(txid), monitor=read)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                found = c.exec_driver_sql(sql, args).scalar_one()
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None
        return dict(found)

    def set_execution_stop(self, staff_user_id: UUID, stopped: bool, reason: str) -> None:
        change = GlobalStopChange(stopped, reason)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, NIL_TENANT, int(txid), global_stop=change)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(_SET_EXECUTION_STOP, (stopped, reason))
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def execution_stopped(self, staff_user_id: UUID) -> bool:
        """Whether all execution is stopped now (read-only; the route is staff-only)."""
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                c.exec_driver_sql(
                    _SET_CONTEXT, (self._signer.sign(staff_user_id, NIL_TENANT, int(txid)),)
                )
                return bool(c.exec_driver_sql(_EXECUTION_STOPPED).scalar_one())
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None

    def enroll_dispatch(self, staff_user_id: UUID, tenant_id: UUID) -> UUID:
        """Give the client its worker service user (a fresh id, no sign-in account) and list it for
        the worker. Refused (422) when the client already has one."""
        service_user = uuid4()
        enrolment = DispatchEnrollment(tenant_id, service_user)
        try:
            with self._engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = self._signer.sign(staff_user_id, tenant_id, int(txid), dispatch=enrolment)
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(_ENROLL_DISPATCH, (tenant_id, service_user))
        except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
            raise _mapped(error) from None
        return service_user
