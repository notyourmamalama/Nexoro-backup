# Nexoro

Cloud-based AI Workforce Management Platform.

| Component | Location | Status |
|---|---|---|
| Master Studio (`/studio`) + Client Workspace (`/app`) | `frontend/` (Next.js) | Phase 0 skeleton |
| API + AI Runtime | `backend/` (FastAPI, Python 3.12) | Phase 0 skeleton (`/health` only) |
| Architecture | `docs/` | Approved decisions in [`docs/DECISIONS.md`](docs/DECISIONS.md) |

## Prerequisites (development machine)

- Git
- Node.js 20+ and npm
- [uv](https://docs.astral.sh/uv/) (installs and pins Python 3.12 for the backend)

No local database, Redis, Docker or WSL is required. Hosted Supabase and Redis are
introduced in later phases.

## Run locally

Backend (http://localhost:8000):

```bash
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

Frontend (http://localhost:3000):

```bash
cd frontend
npm install
npm run dev
```

Environment files: copy `backend/.env.example` to `backend/.env` and
`frontend/.env.example` to `frontend/.env.local`. Never commit real environment files.

## Checks

```bash
cd backend
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

```bash
cd frontend
npm run lint
npm run format:check
npm run typecheck
npm test
```

## Development machine notes

The current dev laptop has 8 GB RAM. Run only one Next.js process at a time (do not run
`npm run build` while `npm run dev` is running).
