# Nexoro frontend

One Next.js application with two sections:

- `/studio` — Master Studio (route group `src/app/(studio)`)
- `/app` — Client Workspace (route group `src/app/(workspace)`)

All authorisation is enforced by the FastAPI backend; the frontend only hides UI.

```bash
npm install
npm run dev            # http://localhost:3000 (expects the API at NEXT_PUBLIC_API_URL)
npm run lint
npm run format:check
npm run typecheck
npm test
npm run build          # do not run while `npm run dev` is running on an 8 GB machine
```

Copy `.env.example` to `.env.local`. Only public values may use the `NEXT_PUBLIC_` prefix.

## Running the customer journey locally

Login, workspace, Lead Agent chat, task progress and final answer run against the real API, worker and
a throwaway local PostgreSQL (no remote database is touched):

```powershell
# 1. backend: needs NEXORO_IT_PG_BIN = a PostgreSQL 17 bin folder; Ctrl+C deletes the database
cd backend; $env:PYTHONPATH="."; .venv\Scripts\python tools\dev_stack.py        # scripted model
# 2. frontend, with NEXT_PUBLIC_AUTH_MODE=dev in .env.local (see .env.example)
cd frontend; npm run dev                                                         # http://localhost:3000/login
```

`--model nim` (real model, paid) additionally needs `NVIDIA_API_KEY`, `NEXORO_LIVE_MODEL` and
`NEXORO_LIVE_ALLOW_PAID=1` in your own shell. `--auth supabase` signs in with a real account of the staging
project (public key set only) and needs `NEXORO_DEV_OWNER_IDS`.

### Documents and reports

In a conversation, 📎 attaches PDF (text layer) or TXT files. Each is uploaded, then processed by the worker
(Uploading → Processing → Ready, or Failed / Unsupported with the reason); Send stays disabled until every
attachment is ready. The Lead analyses the pages through a specialist and can attach a generated PDF report to
its reply; both the upload and the report have a Download button. The dev stack stores files in a temporary
folder (`NEXORO_FILE_STORAGE_DIR`) that is deleted when it stops. Limits: `NEXORO_FILE_MAX_BYTES` (10 MB),
`NEXORO_FILE_MAX_PER_MESSAGE` (5), `NEXORO_FILE_MAX_PDF_PAGES` (50), `NEXORO_DOC_CONTEXT_CHARS` (60000).
