# S4-T13 live record: a human-approved send of a reviewed draft (2026-11-30)

Environment: the LOCAL dev stack (production API app, production worker, local PostgreSQL 17 data directory
`nexoro-it-pg-uhl7vqou`, dev authentication), the REAL Agent Identity provider and the REAL NVIDIA NIM model
(`nvidia/nemotron-3.5-lightning-30b-a3b`). Nothing hosted, no staging or production database, no E2B.
Tenant `0980e9ee-c80d-58a4-9e12-7d183223270c`, mailbox `research-agent@agent-identity.dev`, Research Agent
`c2e877bf-8455-46b9-b726-22dd1219c7ae`, the only recipient `notyourmamalama67699@gmail.com`, the human approver the tenant owner
`5081cb7a-cc25-534b-b136-61e4d40a8c28`. Times are IST (+05:30). No credential, token or secret appears in this record.

## Sequence

| Step | Result |
|---|---|
| Preflight (read-only) | channel, connection, agent, recipient, fixed values matched; `can_send` false; baseline 0 proposals, 0 approvals, 0 sends |
| One guarded inbound sync | stored 2 emails, planned 2 draft tasks; 8 GETs, 0 POSTs, 0 trips |
| Send skill | new skill "Send approved replies" (`agentidentity.send_message`) assigned to the Research Agent only (owner approval) |
| Send window | `can_send` true for the Research Agent only (driver's own PATCH) |
| Draft A | real model, 1 provider draft; collector fix needed (below); proposal `8d3775fb-8370-588c-8a8e-4c3fa88dd725` digest `a6372c24f8464537f2bdb9d10b89d567be990e9ed474bf4daf28b9bfd2dcdbde` |
| **Draft A rejected by the owner** (21:29:23) | proposal `rejected`, approval `rejected`, send task `failed approval_rejected`, never executed; 0 send requests |
| Draft B | real model, 1 provider draft `01a22d31-7e23-73c6-a139-cfd38cb5b592`; proposal `842d0f76-4982-54b4-b797-8fd07e7f623e` digest `54ed3dc40986d02075bdb8b48d91ee9eaf3a0d3270e5be0e72b3e2b93d6ddb98` |
| Owner-supplied revision of B | proposal `9f9b9dc2-25df-5a62-90a9-bd42556db4da`, digest `ad083573b6cab480d1ed832feb48ff461e82d67ccb288e0e9709bae894adf6fb`; original approval `rejected` ("superseded by a revision"), original send task `failed approval_rejected`, never executed |
| Guard authorization | written by the driver for exactly that proposal id and digest (before any approval) |
| **Owner approval of the revision** (21:59:03) | approval `approved` by the owner, then `consumed` at 21:59:04 |
| **The one send** (21:59:08) | guard claimed the single send, one `POST .../mail/send` returned **202**, provider message id `01a22d49-e400-78fd-a070-2bfe7cf660e9`; proposal `sent`, `sent_at` 21:59:08 |
| Cleanup | `can_send` false again (driver's own PATCH, verified in the database) |

## Sent message (the revision, exactly as approved)

To `notyourmamalama67699@gmail.com`, subject `Re: S4T13-B approve test`:

```
Hello,
Thanks for reaching out. I don't currently have access to the latest project update, so I can't provide an accurate summary just yet.
Could you share the project update or point me to the relevant document? I'll then help summarise the key points.
Best regards,
Research Agent
```

Content hash (recipient, subject, body) `9708fd9cc4a8b83433344fa7c43dde50bc8fef5f434df3628c38c749b3e598d7`: the hash the guard logged on the
send request equals the hash of the approved proposal. The provider request carried an `idempotency-key` header; the guard did not rely on it.

## Counts

- Provider sends: **1** (guard: 1 claim, 1 send request, 202). `tool_executions`: exactly 1 `succeeded` send; the other send rows are
  `denied approval_required` (the first pause at the approval gate of each send task).
- Provider drafts: 2 (A and B). The revision made none. Model calls: 4 (A 2 calls, 864 output tokens; B 2 calls, 683 output tokens).
- Guard trips: 0. Proposals: A rejected, B-original failed (superseded), B-revision sent. Approvals: A rejected, B-original rejected, B-revision consumed.
- Driver verification (`s4-t13-live-2026-11-30-163134.md`): 9 of 9 checks PASS, including the approver identity, unchanged snapshot,
  zero executions for A, exactly one executed send, 2xx with a message id equal to the stored one, authorized recipient and content hash.

## Acceptance criteria

| Criterion | Result |
|---|---|
| A human approves a reviewed draft and exactly one send happens | PASS (owner approval at 21:59:03; one send at 21:59:08) |
| Rejection sends nothing | PASS (Draft A rejected; 0 send requests; its task never executed) |
| `can_send` stays false until deliberately enabled | PASS (false at preflight; opened only for the test window with owner approval; false again afterwards) |
| Delivery to the recipient | The owner confirmed receiving the revised email. Nexoro itself records only provider ACCEPTANCE (202 and a message id) |

## Limitations and findings (honest)

1. **No provider read-back.** The provider's `mail.sent` event and a thread read-back were not performed in this run (scope was kept to the
   minimum post-send checks). Delivery rests on the owner's confirmation, not on a provider query. Idempotency-key behaviour on the provider side remains unproven.
2. **The revision has no provider draft of its own.** The revision workflow creates a new proposal, content hash and approval but makes no provider
   call. The sent email went out through the send API, not by sending a mailbox draft; the original B draft (`01a22d31-...`) remains an unsent draft in the mailbox.
3. **Collector gap found live and fixed:** the owner's sync route plans `email-draft:` tasks with origin `api`, which the proposal collector ignored.
   `TaskService.completed_draft_tasks` now accepts them only when exactly planner-shaped (`tests/test_draft_collector_origins.py`, 13 tests).
4. **`POST /replies/{id}/revise` returns 503 on the real stack:** the production app does not wire the service identity it needs (it was wired in tests only).
   The revision was made by calling `ReplyService.revise` directly as the owner. Wiring is still open.
5. **Driver limitation fixed:** `PgStore.proposal` returned an arbitrary proposal of an event; it now returns the latest, so revisions are handled.
   Two earlier `finish` attempts (`...-163106`, and `s4-t13-live-2026-11-30.md`) stopped on that bookkeeping and are kept as they are; they sent nothing.
6. A first approval click failed because a stack restart invalidated the owner's dev login; the retry after signing in again succeeded.
7. The live run used a local dev stack with dev authentication and no database role enforcement (S1-T15); Gmail has no equivalent live evidence.

## Preserved evidence

`s4-t13-guard-20261130.jsonl` (guard log) with its `.send-claim`, `.send-authorized` and `.state.json`; the driver evidence
`s4-t13-live-2026-11-30-163134.md` and `.json` (the passing run); `s4-t13-phase-e-preparation.md`; the pre-run database backup
`D:\Nexoro-archive\backups\2026-11-30\nexoro_it_before_s4t13_phase_e.dump` (SHA-256 `DAB918FEF51D123E6FCEB4F909E2A3B077FD8E6BF97EB5456341531BEB25D293`).
