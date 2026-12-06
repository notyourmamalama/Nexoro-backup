"""Platform staff set up a client's API-key connection and mailbox channel (S5-T07).

Staff have no standing in a client workspace (DS-14), so every write goes through the audited
``nexoro_admin`` database functions of ``ad9_0001``. The provider is called here, in the API
process, as the owner's own requests do: the key staff type is checked at the provider and
sealed at once (bound to the client and the new connection id); it is never returned, logged
or audited. A channel is provisioned with the key opened from the SEALED credential (read
through an audited function), so the key is never asked for twice."""

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from app.admin.postgres import AdminTenantRepository
from app.comms.service import MailProvider
from app.connectors.crypto import CredentialCipher, CredentialError, SealedSecret
from app.connectors.provider import ProviderError, ToolRegistry
from app.connectors.service import prepare_api_key
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.tenant_context import ChannelCreate, ConnectionCreate
from app.skills.errors import ConflictError, UpstreamError

logger = logging.getLogger("nexoro.admin")
_CONNECTION = "connection"  # the sealing purpose the owner's own connections use


class AdminIntegrations:
    def __init__(
        self,
        repository: AdminTenantRepository,
        registry: ToolRegistry,
        cipher: CredentialCipher | None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repo, self._registry, self._cipher, self._clock = repository, registry, cipher, clock

    def connect(
        self,
        staff: UUID,
        tenant: UUID,
        connector_id: str,
        label: str,
        api_key: str,
        webhook_base_url: str | None = None,
        signing_secret: str | None = None,
    ) -> UUID:
        new, sealed = prepare_api_key(
            self._registry,
            self._cipher,
            self._clock,
            tenant,
            connector_id,
            label,
            api_key,
            webhook_base_url,
            None,
            None,
            signing_secret,
        )
        self._repo.create_connection(
            staff,
            ConnectionCreate(
                tenant,
                new.id,
                new.connector_id,
                new.label,
                tuple(new.scopes),
                sealed.key_id,
                sealed.nonce,
                sealed.ciphertext,
            ),
        )
        return new.id

    def provision_channel(
        self,
        staff: UUID,
        tenant: UUID,
        connection_id: UUID,
        username: str,
        display_name: str,
        agent_id: UUID | None,
        can_send: bool,
    ) -> tuple[UUID, str]:
        """A shared inbox, or one dedicated to ``agent_id``; the channel id and its address."""
        if can_send and agent_id is None:
            raise ConflictError  # a shared channel grants no one anything yet
        if self._cipher is None:
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
        stored = self._repo.read_credential(staff, tenant, connection_id)
        provider = self._registry.provider(str(stored["connector_id"]))
        if (
            provider is None
            or not isinstance(provider, MailProvider)
            or getattr(provider, "single_identity_per_agent", False)
        ):
            raise ConflictError
        raw = f"{tenant}|{connection_id}|{username}"
        try:
            plain = self._cipher.open(
                SealedSecret(
                    str(stored["key_id"]),
                    bytes.fromhex(str(stored["nonce_hex"])),
                    bytes.fromhex(str(stored["ciphertext_hex"])),
                ),
                purpose=_CONNECTION,
                tenant_id=tenant,
                record_id=str(connection_id),
            )
            key = str(json.loads(plain)["access_token"])
            inbox = provider.create_inbox(
                key, username, display_name, "nx-" + hashlib.sha256(raw.encode()).hexdigest()[:40]
            )
        except (CredentialError, ProviderError, ValueError, KeyError) as error:
            logger.warning(
                "staff channel provisioning failed (%s)", getattr(error, "code", "credential")
            )
            raise UpstreamError from None
        channel = uuid4()
        self._repo.create_channel(
            staff,
            ChannelCreate(
                tenant,
                channel,
                connection_id,
                str(stored["connector_id"]),
                inbox.external_id,
                inbox.address,
                agent_id,
                can_send,
            ),
        )
        return channel, inbox.address
