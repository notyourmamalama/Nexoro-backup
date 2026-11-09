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
