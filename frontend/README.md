# IF/GO frontend

React + TypeScript + Vite. It talks to the existing engine through a thin JSON
API in `ifgo/web.py`; the engine, database, MCP tools and `server.py` are unchanged.

```
Browser ──/api/...──▶ ifgo/web.py ──▶ ifgo/engine.py ──▶ SQLite
                       (MCP stays available at /mcp in the same process)
```

## Run it (Windows PowerShell)

Needs Python 3.10+ and Node.js 20.19+ (or 22.12+).

```powershell
cd "E:\My Projects\SEED-official"
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"

# Terminal 1: backend (API + MCP) on http://127.0.0.1:8000
python -m ifgo.web

# Terminal 2: frontend with hot reload on http://localhost:5173
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. Vite forwards every `/api` call to the backend.

**One process instead of two:** run `npm run build` once, then `python -m ifgo.web`
serves the built UI at http://127.0.0.1:8000.

## Commands

| Command | What it does |
|---|---|
| `npm run dev` | Development server with hot reload |
| `npm run typecheck` | TypeScript check only |
| `npm run build` | Type-check, then build to `frontend/dist` |
| `python -m pytest -q` | Backend tests, including the web API (`tests/test_web.py`) |

## Where things live

```
src/api/        types.ts mirrors the engine's JSON; client.ts holds every fetch
src/state/      portfolio.tsx (shared data), actions.tsx (every change, incl. approvals), toasts.tsx
src/components/ reusable pieces: TripPass, ConditionPill, Timeline, ApprovalSheet, DecisionCard, ...
src/views/      one file per screen: Dashboard, Trips, TripDetail, Decisions, Money, Assistant
src/styles/     tokens.css (all colours/sizes) → base → components → views
```

## Rules the UI follows

- Money moves only through the approval sheet: request (nothing charged) → you approve → the server verifies.
- Viewing the plan never writes to the decision log; only **Re-check and log** does.
- The assistant is command-based, not AI. For open conversation, connect Claude to IF/GO over MCP.
- Use **News** in the top bar to record outcomes ("It happened") and **Reset demo data** to start over.
