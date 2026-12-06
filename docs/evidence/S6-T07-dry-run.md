# S6-T07 and S6-T10: restricted launcher and fake-Google dry run (2026-12-05)

**Level:** MOCK-VERIFIED end to end (real API and worker, throwaway PostgreSQL, FAKE Google, stand-in sign-in,
scripted agent, over HTTP; no browser) + OFFLINE-TESTED. **Not live. Google was not contacted.**
**Status:** S6-T07 and S6-T10 stay IMPLEMENTED — UNVERIFIED.

## What was built
| File (under `backend/`) | Role |
|---|---|
| `tools/s6_t07_guard.py` | fail-closed filter on every Gmail request; network name lock |
| `tools/s6_t07_live.py` | launcher: `--fake` or `--live` (live not run) |
| `tools/s6_t07_fake_google.py` | in-memory tokens and mailbox |
| `tools/s6_t07_dry_run.py` | the three end-to-end scenarios |
| `tests/test_s6_t07_guard.py`, `tests/test_pg_s6_t07_approval.py` | guard and approval-query tests |

The launcher and dry run changed no application code. The fixes below did; the second one adds migration `rl1_0001`.

**Allowed:** token and revoke; profile, message list, one message (at most 40 reads); one `messages/send` of the fixed
To, Subject and Text, with a consumed approval decided in time by a workspace owner, from a token that belongs to the
one account. Anything else is refused and trips the launcher until its state folder is changed by hand. The send claim
is written before the request leaves and is never released.

## Dry run results (0 failed; all three scenarios rerun after both fixes below)
**S6-T07**
- One pending approval showed the exact To, Subject and Text; nothing sent while waiting.
- Another customer and a decision naming other content were refused.
- Rejected: task failed, later approval refused, nothing sent.
- Four simultaneous approvals: one accepted, three 409. Sent once; the sent To, Subject and Text equalled the approved
  content; no Cc or Bcc. Approving the used item again: refused.
- A second request, approved: refused by the launcher (`second_send`).
- Unclear result (Google took the email, answered 503): no new approval; the task failed `outcome_unknown` after its
  retry. A further task, approved by the owner: the launcher sent nothing.
- Another recipient, approved by the owner: refused by the launcher (`wrong_recipient`), nothing sent.

**S6-T10**
- A callback that was never started connected nothing.
- A different Google account: not connected, nothing stored, launcher tripped.
- One read call; removed access showed reauthorisation required with the stored connection unchanged; reconnect of the
  same account cleared it.
- Disconnecting one of two connections to one account did not revoke at Google; disconnecting the last did.

## Other checks
- Launcher refused to start (exit 2, no port opened) with: no `--settings`, a missing file, a missing account, a
  missing state folder.
- 51 guard tests (another recipient, Cc, Bcc, subject, text, thread, other endpoints and hosts, other account, failed
  identity lookup, no approval, restart, network lock, log holds no secret).
- The approval query on a real PostgreSQL: 1 test, 13 cases.
- Deliberately breaking six guard rules made 2 to 13 tests fail each; the file was restored.
- 152 passed: the two new files, `test_gmail`, `test_approvals`, `test_connectors`, `test_pg_gmail_mock`. Ruff clean;
  mypy clean on `app`, the guard and the fake.

## Found in the product
1. **Fixed 2026-12-05: after an unclear send the app offered to send again.** The approval check now refuses to ask
   again once a send approval was used, unless the record proves nothing left (`outcome_unknown`; `already_sent` for
   the same email). A refusal that proves nothing was sent, such as 429, may still be approved again. Covers Gmail,
   AgentMail send and reply, Agent Identity and Slack sends (`app/connectors/executor.py`). Four new tests in
   `test_approvals.py` (the unclear and worker-death ones failed before the fix); 501 affected tests passed.
   Not covered: computer actions, phone calls, and a **new** task for the same email, which can still be approved
   with no warning. A token-refresh outage during a send now also ends as `outcome_unknown` instead of retrying.
2. **Fixed 2026-12-05: after disconnect and a new connection, re-adding the mailbox answered 409.** The mailbox's one
   channel now moves to the new connection (`app/comms/service.py`, `_follow`): only away from a disconnected one,
   only by the owner, only for the identity the provider reports, and every old agent assignment is removed. History
   stays. Needs migration `rl1_0001`, **applied to throwaway databases only**; without it a move fails. AgentMail's
   provisioning path was not changed.
   **Database enforcement (rebuilt the same day):** the move is one function, `nexoro_auth.relink_mailbox(channel, old,
   new)`, and the application role has no other way to change `channels.connection_id`. It needs a signed claim
   (version 2, purpose `gmail_reconnect_move`, channel, old and new connection, single-use nonce; tenant, actor,
   transaction and expiry from the signed context). It locks and re-checks tenant, user and owner membership, then the
   mailbox and both connections, and requires the new connection's recorded account to equal the mailbox's address. Move,
   removal of every assignment and the audit rows commit together. The downgrade refuses once a move is recorded.
   **Tests (OFFLINE-TESTED, throwaway PostgreSQL):** 45 relink, 2 catalog, 301 migration and boundary, 153
   communications, 140 PostgreSQL connection and integration, 134 connector and approval; 0 failed. Main fake-Google dry
   run 0 failed. Catalog snapshot now also records constraints and indexes; only the `rl1` delta was reviewed item by item.
   **Limits:** the database checks the recorded account, not Google; a connection without a recorded account cannot take
   a mailbox; the signing-key holder can authorise; the table owner and superusers can bypass. Not live.

## Limits
- The launcher limits the app process, not the browser, which reaches Google's consent page in a live run.
- The dry run sets the connection up over the API; consent denial on Google's own page was not simulated.
- After the second-send check the dry run removes the trip marker by hand to continue into S6-T10.
- Editing an approval is not covered (only email and chat replies can be edited).
- Real Google behaviour, token formats and the message it stores are unverified.
