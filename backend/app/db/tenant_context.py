"""The signed TENANT context (DECISIONS S3 and its amendment S3b): which user acts in which tenant.

Same format, key and transport as the principal context (``app.db.principal_context``); only the
payload differs::

    payload = {"exp": <unix seconds>, "kid": "...", "kind": "tenant", "tenant_id": "<uuid>",
               "txid": "<transaction id as a decimal string>", "user_id": "<uuid>"}

``nexoro_sec.verified_tenant_claims()`` verifies it in SQL (signature, ``txid``, ``exp``) and
``nexoro_sec.current_tenant_id()`` then has the active user and active membership re-checked by
``nexoro_auth.confirm_tenant_member``. ``verify_tenant_token`` is the executable specification of
the first part; the tests use it, nothing in the request path calls it.

A principal token is "no tenant context" here and a tenant token is "no principal" in
``verified_principal()`` (the kinds never grant each other anything); any other kind is refused.
"""

import hashlib
import hmac
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID, uuid4

from app.db.principal_context import (
    LIFETIME_SECONDS,
    MAX_ACCEPTED_LIFETIME_SECONDS,
    TOKEN_VERSION,
    ContextKey,
    KeyStatus,
    PrincipalContextRejected,
    _b64,
    _unb64,
)

KIND: Final = "tenant"


@dataclass(frozen=True)
class MailboxMove:
    """The one move a signed context may authorise (``rl1_0001``). Tenant, actor, transaction and
    expiry are the context's own; the database consumes ``nonce``."""

    channel_id: UUID
    old_connection_id: UUID
    new_connection_id: UUID
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 2,
            "purpose": "gmail_reconnect_move",
            "channel": str(self.channel_id),
            "old": str(self.old_connection_id),
            "new": str(self.new_connection_id),
            "nonce": str(self.nonce),
        }


@dataclass(frozen=True)
class TenantCreation:
    """The one workspace creation a signed context may authorise (``ad1_0001``).

    The context's tenant is the NEW tenant, so it grants the staff user nothing in any existing
    workspace; the database consumes ``nonce``."""

    tenant_id: UUID
    owner_id: UUID
    status: str
    token_limit: int | None
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_create_tenant",
            "tenant": str(self.tenant_id),
            "owner": str(self.owner_id),
            "status": self.status,
            "token_limit": self.token_limit,
            "nonce": str(self.nonce),
        }


@dataclass(frozen=True)
class TenantStatusChange:
    """The one suspend or resume a signed context may authorise (``ad2_0001``).
    The reason is part of what is signed, so the audit row cannot say anything else."""

    tenant_id: UUID
    status: str
    reason: str
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_set_tenant_status",
            "tenant": str(self.tenant_id),
            "status": self.status,
            "reason": self.reason,
            "nonce": str(self.nonce),
        }


@dataclass(frozen=True)
class GlobalStopChange:
    """The one stop or resume of ALL execution a signed context may authorise (``ad4_0001``). The
    context names the NIL workspace (a global change belongs to none); the reason is signed too."""

    stopped: bool
    reason: str
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_set_execution_stop",
            "stopped": self.stopped,
            "reason": self.reason,
            "nonce": str(self.nonce),
        }


@dataclass(frozen=True)
class DispatchEnrollment:
    """The one service user a signed context may enrol for ONE workspace (``dp1_0001``)."""

    tenant_id: UUID
    service_user_id: UUID
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_enroll_dispatch",
            "tenant": str(self.tenant_id),
            "service_user": str(self.service_user_id),
            "nonce": str(self.nonce),
        }


@dataclass(frozen=True)
class DispatchDiscovery:
    """The worker's read of the clients to serve (``dp1_0001``): read-only, so no nonce."""

    def claim(self) -> dict[str, object]:
        return {"v": 1, "purpose": "dispatch_discovery"}


@dataclass(frozen=True)
class AgentStopChange:
    """The one stop or resume of ONE agent a signed context may authorise (``ad3_0001``); the
    reason is signed too, so the audit row cannot say anything else."""

    tenant_id: UUID
    agent_id: UUID
    stopped: bool
    reason: str
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_set_agent_stop",
            "tenant": str(self.tenant_id),
            "agent": str(self.agent_id),
            "stopped": self.stopped,
            "reason": self.reason,
            "nonce": str(self.nonce),
        }


@dataclass(frozen=True)
class SpecialistAdd:
    """The one specialist a signed context may add to ONE workspace (``ad6_0001``). The long
    texts are signed by their SHA-256 so the token stays small."""

    tenant_id: UUID
    agent_id: UUID
    name: str
    description: str
    instructions: str
    tier: str
    role: str
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        def sha(text: str) -> str:
            return hashlib.sha256(text.encode("utf-8")).hexdigest()

        return {
            "v": 1,
            "purpose": "platform_add_specialist",
            "tenant": str(self.tenant_id),
            "agent": str(self.agent_id),
            "name": self.name,
            "tier": self.tier,
            "role": self.role,
            "description_sha256": sha(self.description),
            "instructions_sha256": sha(self.instructions),
            "nonce": str(self.nonce),
        }


@dataclass(frozen=True)
class AgentConfigure:
    """The one new version and token-limit change a signed context may apply to ONE agent."""

    tenant_id: UUID
    agent_id: UUID
    instructions: str
    tier: str
    limit_mode: str  # keep, set or clear
    token_limit: int | None
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        claim: dict[str, object] = {
            "v": 1,
            "purpose": "platform_configure_agent",
            "tenant": str(self.tenant_id),
            "agent": str(self.agent_id),
            "tier": self.tier,
            "limit_mode": self.limit_mode,
            "instructions_sha256": hashlib.sha256(self.instructions.encode("utf-8")).hexdigest(),
            "nonce": str(self.nonce),
        }
        if self.token_limit is not None:
            claim["token_limit"] = str(self.token_limit)
        return claim


@dataclass(frozen=True)
class SkillAssignment:
    """The one skill assignment (version set) or removal (None) a signed context may make."""

    tenant_id: UUID
    agent_id: UUID
    skill_id: UUID
    version: int | None = None
    nonce: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        claim: dict[str, object] = {
            "v": 1,
            "purpose": "platform_unassign_skill"
            if self.version is None
            else "platform_assign_skill",
            "tenant": str(self.tenant_id),
            "agent": str(self.agent_id),
            "skill": str(self.skill_id),
            "nonce": str(self.nonce),
        }
        if self.version is not None:
            claim["version"] = str(self.version)
        return claim


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class ConnectionCreate:
    """The one API-key connection (with its sealed credential) a signed context may store."""

    tenant_id: UUID
    connection_id: UUID
    connector_id: str
    label: str
    scopes: tuple[str, ...]
    key_id: str
    nonce: bytes
    ciphertext: bytes
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_create_connection",
            "tenant": str(self.tenant_id),
            "connection": str(self.connection_id),
            "connector": self.connector_id,
            "label": self.label,
            "scopes": ",".join(self.scopes),
            "key_id": self.key_id,
            "nonce_sha256": _sha(self.nonce),
            "ciphertext_sha256": _sha(self.ciphertext),
            "nonce": str(self.token),
        }


@dataclass(frozen=True)
class CredentialRead:
    """The one read of a connection's SEALED credential (never plaintext)."""

    tenant_id: UUID
    connection_id: UUID
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_read_credential",
            "tenant": str(self.tenant_id),
            "connection": str(self.connection_id),
            "nonce": str(self.token),
        }


@dataclass(frozen=True)
class ChannelCreate:
    """The one mailbox channel (shared, or dedicated to one agent) a signed context may store."""

    tenant_id: UUID
    channel_id: UUID
    connection_id: UUID
    provider: str
    external_id: str
    address: str
    agent_id: UUID | None
    can_send: bool
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        claim: dict[str, object] = {
            "v": 1,
            "purpose": "platform_create_channel",
            "tenant": str(self.tenant_id),
            "channel": str(self.channel_id),
            "connection": str(self.connection_id),
            "provider": self.provider,
            "external_id": self.external_id,
            "address": self.address,
            "can_send": self.can_send,
            "nonce": str(self.token),
        }
        if self.agent_id is not None:
            claim["agent"] = str(self.agent_id)
        return claim


@dataclass(frozen=True)
class PermissionChange:
    """One change of who may use a client's mailbox or connection. ``action`` names the function
    (set_channel_access, remove_channel_access, grant_connection or ungrant_connection);
    ``target_id`` is the channel or connection; ``can_send`` is only for set_channel_access."""

    tenant_id: UUID
    action: str
    target_id: UUID
    agent_id: UUID
    can_send: bool | None = None
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        claim: dict[str, object] = {
            "v": 1,
            "purpose": f"platform_{self.action}",
            "tenant": str(self.tenant_id),
            "target": str(self.target_id),
            "agent": str(self.agent_id),
            "nonce": str(self.token),
        }
        if self.can_send is not None:
            claim["can_send"] = self.can_send
        return claim


@dataclass(frozen=True)
class EntitlementChange:
    """The one set of features and limits a signed context may write (max_agents None: no limit)."""

    tenant_id: UUID
    mailboxes_enabled: bool
    max_agents: int | None
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        claim: dict[str, object] = {
            "v": 1,
            "purpose": "platform_set_entitlements",
            "tenant": str(self.tenant_id),
            "mailboxes": self.mailboxes_enabled,
            "nonce": str(self.token),
        }
        if self.max_agents is not None:
            claim["max_agents"] = self.max_agents
        return claim


@dataclass(frozen=True)
class PlanDefinition:
    """One plan a signed context may create or change for the whole platform (``pl1_0001``)."""

    code: str
    name: str
    mailboxes_enabled: bool
    max_agents: int | None
    max_desktops: int | None
    max_concurrent_tasks: int | None
    active: bool
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        claim: dict[str, object] = {
            "v": 1,
            "purpose": "platform_set_plan",
            "code": self.code,
            "name": self.name,
            "mailboxes": self.mailboxes_enabled,
            "active": self.active,
            "nonce": str(self.token),
        }
        if self.max_agents is not None:
            claim["max_agents"] = self.max_agents
        if self.max_desktops is not None:
            claim["max_desktops"] = self.max_desktops
        if self.max_concurrent_tasks is not None:
            claim["max_concurrent_tasks"] = self.max_concurrent_tasks
        return claim


UNUSED_GRACE_DAYS: Final = 0  # an argument of ``set_subscription`` that nothing acts on any more


@dataclass(frozen=True)
class SubscriptionChange:
    """The plan and state of ONE client's subscription (``pl1_0001``)."""

    tenant_id: UUID
    plan_code: str
    state: str
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_set_subscription",
            "tenant": str(self.tenant_id),
            "plan": self.plan_code,
            "state": self.state,
            "grace_days": UNUSED_GRACE_DAYS,
            "nonce": str(self.token),
        }


@dataclass(frozen=True)
class SubscriptionRead:
    """One audited read of ONE client's plan, state and limits (``pl2_0001``)."""

    tenant_id: UUID
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_read_subscription",
            "tenant": str(self.tenant_id),
            "nonce": str(self.token),
        }


@dataclass(frozen=True)
class PlanList:
    """One audited read of the platform's plan catalog (``pl2_0001``)."""

    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {"v": 1, "purpose": "platform_list_plans", "nonce": str(self.token)}


@dataclass(frozen=True)
class MonitorRead:
    """One metadata read of a client: the overview (``window`` newest tasks) or one task."""

    tenant_id: UUID
    window: int | None = None
    task_id: UUID | None = None
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        claim: dict[str, object] = {
            "v": 1,
            "purpose": "platform_monitor_tenant"
            if self.task_id is None
            else "platform_monitor_task",
            "tenant": str(self.tenant_id),
            "nonce": str(self.token),
        }
        if self.task_id is None:
            claim["window"] = self.window
        else:
            claim["task"] = str(self.task_id)
        return claim


@dataclass(frozen=True)
class WorkspaceNameChange:
    """The name staff give ONE client's workspace (``wn1_0001``)."""

    tenant_id: UUID
    name: str
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        return {
            "v": 1,
            "purpose": "platform_set_workspace_name",
            "tenant": str(self.tenant_id),
            "name": self.name,
            "nonce": str(self.token),
        }


@dataclass(frozen=True)
class TenantListRead:
    """One page of the platform's workspaces, or the one named (``wn1_0001``)."""

    status: str | None
    tenant_id: UUID | None
    limit: int
    offset: int
    token: UUID = field(default_factory=uuid4)

    def claim(self) -> dict[str, object]:
        claim: dict[str, object] = {
            "v": 1,
            "purpose": "platform_list_tenants",
            "limit": self.limit,
            "offset": self.offset,
            "nonce": str(self.token),
        }
        if self.status is not None:
            claim["status"] = self.status
        if self.tenant_id is not None:
            claim["tenant"] = str(self.tenant_id)
        return claim


class TenantContextSigner:
    """Signs the tenant context for one (user, tenant, transaction)."""

    def __init__(self, key: ContextKey, clock: Callable[[], float] = time.time) -> None:
        self._key = key
        self._clock = clock

    def sign(
        self,
        user_id: UUID,
        tenant_id: UUID,
        txid: int,
        move: MailboxMove | None = None,
        creation: TenantCreation | None = None,
        status_change: TenantStatusChange | None = None,
        agent_stop: AgentStopChange | None = None,
        global_stop: GlobalStopChange | None = None,
        specialist: SpecialistAdd | None = None,
        configure: AgentConfigure | None = None,
        skill: SkillAssignment | None = None,
        integration: ConnectionCreate | CredentialRead | ChannelCreate | None = None,
        permission: PermissionChange | None = None,
        entitlements: EntitlementChange | None = None,
        monitor: MonitorRead | None = None,
        dispatch: DispatchEnrollment | DispatchDiscovery | None = None,
        billing: PlanDefinition | SubscriptionChange | SubscriptionRead | PlanList | None = None,
        workspace: WorkspaceNameChange | TenantListRead | None = None,
    ) -> str:
        """``move`` authorises one mailbox move in this transaction (``rl1_0001``): the database
        role cannot make such a claim, it needs the signing key."""
        if txid <= 0:
            raise ValueError("txid must be positive")
        payload: dict[str, object] = {
            "exp": int(self._clock()) + LIFETIME_SECONDS,
            "kid": self._key.kid,
            "kind": KIND,
            "tenant_id": str(tenant_id),
            "txid": str(txid),
            "user_id": str(user_id),
        }
        if move is not None:
            payload["move"] = move.claim()
        if (
            sum(
                x is not None
                for x in (
                    creation,
                    status_change,
                    agent_stop,
                    global_stop,
                    specialist,
                    configure,
                    skill,
                    integration,
                    permission,
                    entitlements,
                    monitor,
                    dispatch,
                    billing,
                    workspace,
                )
            )
            > 1
        ):
            raise ValueError("one administrative authorisation per context")
        if (
            admin := creation
            or status_change
            or agent_stop
            or global_stop
            or specialist
            or configure
            or skill
            or integration
            or permission
            or entitlements
            or monitor
            or dispatch
            or billing
            or workspace
        ) is not None:
            payload["admin"] = admin.claim()
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        message = f"{TOKEN_VERSION}.{_b64(body)}"
        signature = hmac.new(self._key.secret, message.encode("ascii"), hashlib.sha256).digest()
        return f"{message}.{_b64(signature)}"

    def __repr__(self) -> str:
        return "TenantContextSigner(key=<hidden>)"


def verify_tenant_token(
    token: str | None,
    keys: Mapping[str, tuple[bytes, KeyStatus]],
    *,
    txid: int,
    now: float,
) -> tuple[UUID, UUID] | None:
    """Reference implementation of ``nexoro_sec.verified_tenant_claims()``.

    ``None`` for no token or a principal token (no tenant context); ``(user_id, tenant_id)`` for a
    valid tenant token; ``PrincipalContextRejected`` for anything else.
    """
    if token is None or token == "":
        return None
    try:
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != TOKEN_VERSION:
            raise PrincipalContextRejected
        payload = json.loads(_unb64(parts[1]).decode("utf-8"))
        if not isinstance(payload, dict):
            raise PrincipalContextRejected
        if payload.get("kind") == "principal":
            return None
        if payload.get("kind") != KIND:
            raise PrincipalContextRejected
        entry = keys.get(str(payload.get("kid")))
        if entry is None or entry[1] not in (KeyStatus.ACTIVE, KeyStatus.RETIRING):
            raise PrincipalContextRejected
        message = f"{parts[0]}.{parts[1]}".encode("ascii")
        expected = hmac.new(entry[0], message, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(parts[2])):
            raise PrincipalContextRejected
        if int(str(payload["txid"])) != txid:
            raise PrincipalContextRejected
        expires = float(payload["exp"])
        if expires <= now or expires > now + MAX_ACCEPTED_LIFETIME_SECONDS:
            raise PrincipalContextRejected
        return UUID(str(payload["user_id"])), UUID(str(payload["tenant_id"]))
    except PrincipalContextRejected:
        raise
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        raise PrincipalContextRejected from None
