# Gmail integration

Gmail is a second email provider on the existing connection, channel, inbound and approved-reply
infrastructure. Nothing in the AgentMail workflow was redesigned: Gmail adds one OAuth connector, one
sync service and one Pub/Sub authenticator.

## Flow

1. **Authorize** (owner): `start_oauth` (PKCE S256, single-use hashed state, `access_type=offline`) and
   `complete_oauth` store the tokens sealed (AES-256-GCM, AAD-bound). Scopes offered: `gmail.readonly`,
   `gmail.compose`, `gmail.send`. Nothing broader. Refresh happens inside `ConnectionService.access_token`
   one minute before expiry; revoke calls Google's revoke endpoint and wipes the credential.
2. **Adopt the mailbox** (owner): `POST /api/v1/client/tenants/{t}/gmail/mailboxes`
   `{connection_id, agent_id?, can_send}`. The address is read from Google (`users.getProfile`), never
   supplied by the caller. Needs `gmail.readonly`; `can_send` also needs `gmail.send`. One mailbox belongs
   to one connection of a tenant. With `agent_id` the channel is dedicated, otherwise shared and assigned
   later through the existing channel assignment routes.
3. **Watch**: adopting starts `users.watch` (INBOX) when push is configured; renewal is automatic
   (`InboundWorker` renews watches that lapse within 2 days) or manual via
   `POST .../gmail/connections/{id}/watch`.
4. **Inbound**: Pub/Sub POSTs to `/api/v1/webhooks/gmail/{tenant}/{connection}` (`pubsub.push_url`).
   The route verifies Google's OIDC token (audience, service account, issuer, expiry, RS256 only, Google's
   JWKS) before reading the body. The notification's `emailAddress` must equal the mailbox stored on an
   active channel of that tenant's connection. Content is fetched with `users.history.list` and
   `users.messages.get`, stored as ordinary channel events keyed `gmail:<message id>`, and routed by the
   existing `InboundRouter` (Lead delegation, untrusted-content prompt, empty tool scope).
5. **Reply**: the existing `ReplyService` now picks the send tool by channel provider
   (`gmail.send_message`), builds the reviewable proposal and the approval-gated send task. Only the
   tenant owner approves; the digest binds the exact message; the send runs through the assigned
   connection and the provider message id is recorded. Approval is single use.

## Configuration (all optional; absent means the feature is off and the route answers 503)

| Variable | Meaning |
| --- | --- |
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI` | the OAuth client (existing). For connecting from the app, the redirect URI must be the web app's `/oauth/callback` page |
| `NEXORO_GMAIL_TOPIC` | `projects/<project>/topics/<topic>` that Gmail publishes to |
| `NEXORO_GMAIL_PUSH_AUDIENCE` | https audience set on the push subscription (the endpoint URL or a custom value) |
| `NEXORO_GMAIL_PUSH_SERVICE_ACCOUNT` | the service account email of the push subscription |

The three push variables must be set together. A per-tenant webhook service identity
(`NEXORO_WEBHOOK_TARGETS`) is required, as for AgentMail.

## Guarantees

- Tenant, agent and connection come from the URL, the verified connection and stored state, never from
  the notification body. A notification for another mailbox, another tenant's identity, or a revoked,
  expired or out-of-scope connection imports nothing and opens no credential.
- Duplicate, out-of-order and overlapping notifications store nothing twice (event key + forward-only
  cursor). A failed fetch returns 503 (Pub/Sub retries) and does not move the cursor.
- An expired `startHistoryId` (Gmail answers 404) resyncs from the notification's `historyId`; mail that
  arrived in the gap cannot be listed and is **not imported**. It is logged, not guessed.
- The send tool is `SENSITIVE`: approval gate, assignment with `can_send`, skill, task scope, grant,
  scope and connection status are all re-checked at execution. Tokens never appear in responses, logs,
  events or metadata.

## Known limits

- Replies carry `threadId`, `In-Reply-To` and `References` (the original's RFC Message-ID; the original's
  own References chain is not copied) and a `Re:` subject. Gmail's threading rules are documented but
  this has not been observed live.
- Expired history is recovered with `messages.list` from the last fully imported time (up to 500
  messages). Beyond that, or with no known sync time, a `gmail_gap` marker is set (see
  `GET .../gmail/connections/{id}/sync`) until the owner runs `POST .../resume`. A mailbox is also
  polled every 10 minutes if quiet, in case a push was lost.
- A send that may have been accepted (timeout, 5xx, unreadable success, lost lease) is `failed` with
  `outcome_unknown`, listed at `GET .../replies-uncertain`, never resent; the owner records the truth
  with `POST .../replies/{id}/resolve`.
- The history cursor and watch expiry live in the connection's metadata (one audit event per advance).
- No loop prevention beyond skipping mail from the mailbox itself; every reply still needs an owner.
- Google classifies `gmail.readonly` and `gmail.send` as restricted/sensitive scopes: a production
  consent screen needs Google's OAuth verification (and, for restricted scopes, a security assessment).
  Until then the app runs in Testing mode with listed test users and refresh tokens that expire after 7 days.

## Exact steps for a live test (needs your Google account; nothing here has been run)

1. In a Google Cloud project: enable the Gmail API and Cloud Pub/Sub API; create an OAuth client
   (Web) with redirect URI equal to `GOOGLE_OAUTH_REDIRECT_URI`; consent screen in *Testing*, your own
   address as a test user.
2. Create a Pub/Sub topic; grant `gmail-api-push@system.gserviceaccount.com` the *Pub/Sub Publisher* role
   on it. Create a push subscription to `pubsub.push_url(<public https base>, <tenant>, <connection>)`
   with OIDC authentication: a service account you create, and the audience you will put in
   `NEXORO_GMAIL_PUSH_AUDIENCE`.
3. Set the env variables above, restart the API/worker, and connect Gmail through the OAuth start and
   callback routes with scopes `gmail.readonly` and `gmail.send`.
4. Adopt the mailbox (route above), give the agent the `gmail.send_message` skill and a connection grant.
5. Send yourself a mail from another account: expect a channel event, an inbound task and, after the
   model runs, a reply proposal. Approve it as owner; expect one message in the other account.
6. Read-only live checks without Pub/Sub: `pytest tests/live/test_gmail_live.py -s` with the variables
   in its docstring (each gate is opt-in).
