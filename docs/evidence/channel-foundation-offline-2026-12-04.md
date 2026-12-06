# Shared channel foundation (social and phone): offline evidence, 2026-12-04

Scope: the owner-approved shared foundation for S4-T20 and S4-T19. It is not a tracker task: no status or count
changes. Evidence level: **offline / mock only**. No real platform, number, message or provider call was involved.

## What changed

- Migration `ck1_0001` (after `dl2_0001`): a channel kind may be `email`, `chat` or `phone`. Downgrade refuses
  while a chat or phone channel exists. Applied to **throwaway databases only**, not the development database.
- `app/comms/kinds.py`: per kind, who is answered (from the stored event only), what is sent and how it is worded.
- A messaging provider can receive events and be adopted as a channel without creating mailboxes
  (`POST .../channels/adopt`, owner only); its tools pass through the existing channel guard.
- `/api/v1/webhooks/channels/{tenant}/{connection}`: same handler as the mail webhook; a setup challenge is
  answered only after the signature and freshness check.
- Review detail screen words chat and phone replies as messages (no subject).

## Results

| Check | Result |
|---|---|
| `tests/test_pg_mock_chat.py` (PostgreSQL 17, test-only provider) | 6 passed |
| `tests/test_channel_webhook_http.py` (in memory) | 1 passed |
| Email, reply, task, connector, migration, route and catalog test files, PostgreSQL included (the two above in the run) | 1338 passed, 0 failed |
| `ruff check .`, `mypy app` | clean |
| `ruff format --check .` | one file flagged, pre-existing and untouched: `tools/mutation/stage_1_2d.py` |
| Frontend `tsc`, `eslint src`, `prettier --check src`, `vitest` | clean, 64 passed |

The mock tests show: one signed delivery stores one event; the Lead delegates; one proposal; nothing sent before
approval and exactly one send after; duplicate deliveries stored once; forged, stale, tampered, self-sent and
unknown-workspace deliveries rejected or ignored; hostile text changes neither recipient nor tools; ungranted,
no-send-permission and revoked connections send nothing; another tenant sees and does nothing.

## Not shown

- No real provider adapter exists. Nothing here proves any platform's signature, handshake or payload format.
- A real adapter must also add its send tool to `SERVICE_TASK_TOOLS` (`app/tasks/service.py`) and be registered in
  the production catalog. The tests add the mock tools to that list for their own module only.
- The review screen was not opened in a browser. The reply list heading and its "Accepted by the email provider"
  status text are unchanged and read as email for chat and phone replies too.
- The full backend suite was not run.
