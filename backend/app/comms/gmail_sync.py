# ruff: noqa: E501 - prose docstrings
"""Gmail inbound sync: a Pub/Sub notification says "this mailbox changed up to historyId N"; this
module fetches what changed through the Gmail API and stores it as ordinary channel events.

Per Google's documented design:
- ``users.watch`` (INBOX) makes Gmail publish ``{emailAddress, historyId}`` to the topic; the watch
  expires within 7 days and is renewed here before that (``renew_due``);
- ``users.history.list`` returns messages ADDED since a stored cursor; a cursor that is too old is
  answered 404, and then the mailbox is RESYNCED from the notification's historyId: messages that
  arrived in the gap cannot be listed any more and are NOT imported (recorded, never guessed);
- ``users.messages.get`` returns the content, fetched with the connection's own credential.

Safety: the notification's address must equal the mailbox stored on an ACTIVE channel of THIS
tenant's connection; tenant, agent and connection ids never come from the payload. Events are keyed
``gmail:<message id>`` so a duplicate notification, a retry or an overlapping sync stores nothing
twice; the cursor only moves forward and only after the page it covers was stored. A revoked or
expired connection opens no credential and imports nothing.

The cursor and watch expiry live in the connection's bounded descriptive metadata (no secrets);
every advance is one ``updated`` audit event on the connection. shortcut: a metadata read-modify-write
can lose a concurrent owner edit of those three keys' neighbours, and a lost cursor write only repeats
(deduplicated) work; move to a table if a mailbox sees notification storms."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from app.agents.service import MANAGE_ROLES
from app.comms.models import MAX_SHORT, MAX_TEXT, Channel, ChannelStatus, NewChannelEvent
from app.comms.repository import ChannelRepository
from app.connectors import gmail
from app.connectors.crypto import CredentialError
from app.connectors.models import AuthType, Connection, ConnectionStatus
from app.connectors.provider import ProviderError
from app.connectors.repository import ConnectorRepository
from app.connectors.service import ConnectionService
from app.core.security.contracts import PermissionDeniedError, TenantPrincipal, TenantRole
from app.core.security.service_identity import ServicePrincipal
from app.skills.errors import ConflictError, UpstreamError

logger = logging.getLogger("nexoro.gmail")

META_HISTORY = "gmail_history"  # the last history id fully stored
META_WATCH_UNTIL = "gmail_watch_until"  # ISO time the Gmail watch lapses
META_SYNCED_AT = "gmail_synced_at"  # ISO time up to which the mailbox is known to be fully imported
META_GAP = "gmail_gap"  # present while some mail may be missing: "<kind>@<iso time>"
MAX_PAGES = 10  # history pages per notification; the next notification continues from the cursor
RENEW_WITHIN = timedelta(days=2)
RECONCILE_AFTER = timedelta(minutes=10)  # a quiet mailbox is still polled, in case a push was lost
RESYNC_PAGES = 5  # messages.list pages (100 each) per catch-up
CATCH_UP_MARGIN = timedelta(hours=1)  # re-list a little before the last sync; events dedupe


class SyncFailed(Exception):  # noqa: N818 - a retryable failure, carries no detail
    """A provider call failed; the notification must be retried (the cursor did not move)."""


@dataclass(slots=True)
class SyncResult:
    status: str  # synced | baselined | stale | resynced | ignored
    event_ids: list[UUID] = field(default_factory=list)
    gap: str | None = None  # set when some mail may be missing, and why


def _newer(a: str, b: str) -> bool:
    return int(a) > int(b)


class GmailSync:
    def __init__(
        self,
        channels: ChannelRepository,
        connectors: ConnectorRepository,
        connections: ConnectionService,
        provider: gmail.GmailProvider,
        topic: str | None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._channels = channels
        self._connectors = connectors
        self._connections = connections
        self._provider = provider
        self._topic = topic
        self._clock = clock

    # ------------------------------------------------------------------ owner: start / renew a watch

    def watch(self, principal: TenantPrincipal, connection_id: UUID) -> Connection:
        """Start (or renew) the Gmail push watch for an adopted mailbox. Owner only."""
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        connection = self._connections.get(principal, connection_id)
        if not self._topic:
            raise ConflictError  # Gmail push is not configured for this deployment
        return self._watch(principal, connection)

    def _watch(self, principal: TenantPrincipal, connection: Connection) -> Connection:
        if (
            connection.connector_id != gmail.CONNECTOR_ID
            or connection.status is not ConnectionStatus.ACTIVE
            or gmail.READONLY not in connection.scopes
            or not self._has_channel(principal, connection)
            or self._topic is None
        ):
            raise ConflictError
        try:
            history, until = self._provider.start_watch(
                self._connections.access_token(principal, connection), self._topic
            )
        except (CredentialError, ProviderError) as error:
            logger.warning("gmail watch failed (%s)", getattr(error, "code", "credential"))
            raise UpstreamError from None
        meta = {**connection.metadata, META_WATCH_UNTIL: until.isoformat()}
        if META_HISTORY not in meta:  # a renewal keeps the cursor: nothing is skipped
            meta[META_HISTORY] = history
            meta[META_SYNCED_AT] = self._clock().isoformat()
        updated = self._connectors.update_connection(principal, connection.id, {"metadata": meta})
        if updated is None:
            raise ConflictError
        return updated

    def _has_channel(self, principal: TenantPrincipal, connection: Connection) -> bool:
        return any(
            c.connection_id == connection.id and c.status is ChannelStatus.ACTIVE
            for c in self._channels.list_channels(principal)
        )

    def renew_due(self, service: ServicePrincipal) -> int:
        """Renew every Gmail watch of the tenant that lapses within two days. Used by the worker;
        a failure on one connection never stops the others."""
        principal = service.principal
        renewed = 0
        for connection in self._connectors.list_connections(
            principal, status=ConnectionStatus.ACTIVE, connector_id=gmail.CONNECTOR_ID, limit=200
        ):
            until = connection.metadata.get(META_WATCH_UNTIL)
            if connection.connector_id != gmail.CONNECTOR_ID or until is None or not self._topic:
                continue
            try:
                due = datetime.fromisoformat(until) - self._clock() <= RENEW_WITHIN
                if due and connection.status is ConnectionStatus.ACTIVE:
                    self._watch(principal, connection)
                    renewed += 1
            except (ValueError, ConflictError, UpstreamError):
                logger.warning("gmail watch renewal failed for one connection (details withheld)")
        return renewed

    # ------------------------------------------------------------------ the notification

    def _target(
        self, principal: TenantPrincipal, connection_id: UUID, address: str | None
    ) -> tuple[Connection, Channel] | None:
        """The usable connection and its channel, or None (not ours, revoked, expired, out of scope).
        With ``address`` (a notification) it must equal the stored mailbox."""
        found = self._connectors.get_connection(principal, connection_id)
        if found is None or found.connector_id != gmail.CONNECTOR_ID:
            return None
        connection = self._connections.refresh_status(principal, found)
        if (
            connection.status is not ConnectionStatus.ACTIVE
            or connection.auth_type is not AuthType.OAUTH2
            or gmail.READONLY not in connection.scopes
        ):
            return None
        channels = [
            c
            for c in self._channels.list_channels(principal)
            if c.connection_id == connection_id and c.status is ChannelStatus.ACTIVE
        ]
        channel = next((c for c in channels if address is None or c.external_id == address), None)
        return (connection, channel) if channel is not None else None

    def handle(
        self, service: ServicePrincipal, connection_id: UUID, address: str, history_id: str
    ) -> SyncResult:
        principal = service.principal
        target = self._target(principal, connection_id, address.lower())
        if target is None:
            return SyncResult(
                "ignored"
            )  # not this tenant's mailbox, revoked, expired or out of scope
        connection, channel = target
        cursor = connection.metadata.get(META_HISTORY)
        if cursor is None:
            self._save(principal, connection.id, history=history_id)
            return SyncResult("baselined")  # first contact: only mail from now on
        if not _newer(history_id, cursor):
            return SyncResult("stale")  # a duplicate or out-of-order notification
        return self._pull(principal, connection, channel, cursor, history_id)

    def _token(self, principal: TenantPrincipal, connection: Connection) -> str:
        try:
            return self._connections.access_token(principal, connection)
        except (CredentialError, ProviderError):
            raise SyncFailed from None

    def _store(
        self,
        principal: TenantPrincipal,
        channel: Channel,
        ids: list[str],
        token: str,
        result: SyncResult,
    ) -> None:
        for mid in ids:
            message = self._provider.inbound_message(token, mid, channel.external_id)
            if message is None:
                continue
            event, created = self._channels.insert_event(
                principal,
                NewChannelEvent(
                    id=uuid4(),
                    channel_id=channel.id,
                    event_id=message.event_id,
                    message_id=message.message_id,
                    thread_id=message.thread_id,
                    sender=message.sender[:MAX_SHORT],
                    subject=message.subject[:MAX_SHORT],
                    text=message.text[:MAX_TEXT],
                    received_at=message.received_at,
                ),
            )
            if created:
                result.event_ids.append(event.id)

    def _pull(
        self,
        principal: TenantPrincipal,
        connection: Connection,
        channel: Channel,
        cursor: str,
        hint: str | None,
    ) -> SyncResult:
        """Import what changed since ``cursor``. Events are stored BEFORE the cursor moves, page by
        page, so a failure anywhere repeats work (deduplicated) and never loses a message."""
        token = self._token(principal, connection)
        result = SyncResult("synced")
        page: str | None = None
        for _ in range(MAX_PAGES):
            try:
                ids, last, page, newest = self._provider.history_page(token, cursor, page)
                self._store(principal, channel, ids, token, result)
            except ProviderError as error:
                if error.code == "not_found" and not result.event_ids:
                    return self._recover(principal, connection, channel, token, hint)
                raise SyncFailed from None
            cursor = newest if page is None else (last or cursor)
            self._save(principal, connection.id, history=cursor, synced=page is None)
            if page is None:
                break
        return result

    def _since(self, connection: Connection) -> datetime | None:
        try:
            return datetime.fromisoformat(connection.metadata[META_SYNCED_AT])
        except (KeyError, ValueError):
            return None

    def _catch_up(
        self,
        principal: TenantPrincipal,
        channel: Channel,
        token: str,
        since: datetime,
        result: SyncResult,
    ) -> bool:
        """List INBOX mail since ``since`` (documented full-sync fallback) and store it. True when
        the whole window was covered; False when it was cut off at ``RESYNC_PAGES`` pages."""
        page: str | None = None
        for _ in range(RESYNC_PAGES):
            ids, page = self._provider.inbox_since(token, since - CATCH_UP_MARGIN, page)
            self._store(principal, channel, ids, token, result)
            if page is None:
                return True
        return False

    def _recover(
        self,
        principal: TenantPrincipal,
        connection: Connection,
        channel: Channel,
        token: str,
        hint: str | None,
    ) -> SyncResult:
        """Gmail no longer has the stored history id (404). Resynchronise from the last fully imported
        time; if that is unknown or the window is too large, SAY SO with a gap marker (shown by
        ``state``, cleared by a complete ``resume``) instead of pretending nothing was missed."""
        logger.warning("gmail history expired; resynchronising")
        result = SyncResult("resynced")
        since = self._since(connection)
        try:
            baseline = hint or self._provider.current_history_id(
                token
            )  # BEFORE listing: nothing falls between
            complete = since is not None and self._catch_up(
                principal, channel, token, since, result
            )
        except ProviderError:
            raise SyncFailed from None
        kind = "expired_partial" if since is not None else "expired_unrecoverable"
        result.gap = None if complete else f"{kind}@{self._clock().isoformat()}"
        self._save(
            principal,
            connection.id,
            history=baseline,
            gap=result.gap or "",
            synced=complete,
            force=True,
        )
        return result

    def _save(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        *,
        history: str | None = None,
        gap: str | None = None,  # "" clears the gap marker, a value sets it, None leaves it
        synced: bool = True,
        force: bool = False,
    ) -> None:
        current = self._connectors.get_connection(principal, connection_id)
        if current is None:
            return
        meta = dict(current.metadata)
        old = meta.get(META_HISTORY)
        if history is not None and (old is None or _newer(history, old) or force):
            meta[META_HISTORY] = history
        if synced:
            meta[META_SYNCED_AT] = self._clock().isoformat()
        if gap is not None:
            meta.pop(META_GAP, None)
            if gap:
                meta[META_GAP] = gap
        if meta != current.metadata:
            self._connectors.update_connection(principal, connection_id, {"metadata": meta})

    # ------------------------------------------------------------------ recovery and visibility

    def reconcile_due(self, service: ServicePrincipal) -> int:
        """Poll every adopted mailbox that has not synced for ``RECONCILE_AFTER``: the safety net for
        a lost push notification or a lapsed watch. Returns the number of events stored."""
        principal, stored = service.principal, 0
        for connection in self._connectors.list_connections(
            principal, status=ConnectionStatus.ACTIVE, connector_id=gmail.CONNECTOR_ID, limit=200
        ):
            cursor, synced = connection.metadata.get(META_HISTORY), self._since(connection)
            if cursor is None or (synced is not None and self._clock() - synced < RECONCILE_AFTER):
                continue
            target = self._target(principal, connection.id, None)
            if target is None:
                continue
            try:
                stored += len(self._pull(principal, target[0], target[1], cursor, None).event_ids)
            except (SyncFailed, ProviderError):
                logger.warning("gmail reconcile failed for one connection (details withheld)")
        return stored

    def state(self, principal: TenantPrincipal, connection_id: UUID) -> dict[str, str | None]:
        """Owner or member: where the sync is, and whether mail may be missing."""
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError
        meta = self._connections.get(principal, connection_id).metadata
        return {
            "history_cursor": meta.get(META_HISTORY),
            "synced_through": meta.get(META_SYNCED_AT),
            "watch_until": meta.get(META_WATCH_UNTIL),
            "gap": meta.get(META_GAP),
        }

    def resume(
        self, principal: TenantPrincipal, connection_id: UUID, since: datetime | None = None
    ) -> SyncResult:
        """Owner: import everything since ``since`` (default: the last fully imported time) and, when
        that covers the window, clear the gap and re-baseline the history cursor. Events found are
        picked up by the normal inbound sweep. Safe to repeat: events deduplicate."""
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        connection = self._connections.get(principal, connection_id)
        target = self._target(principal, connection_id, None)
        window = since or self._since(connection)
        if target is None or window is None:
            raise ConflictError  # not usable, or no known starting point: pass ``since``
        token = self._token(principal, target[0])
        result = SyncResult("resumed")
        try:
            baseline = self._provider.current_history_id(token)
            complete = self._catch_up(principal, target[1], token, window, result)
        except ProviderError:
            raise UpstreamError from None
        if complete:
            self._save(principal, connection_id, history=baseline, gap="", force=True)
        else:
            result.gap = f"resume_partial@{self._clock().isoformat()}"
            self._save(principal, connection_id, gap=result.gap, synced=False)
        return result
