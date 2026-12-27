# Twiggy Genie

AI-assisted food ordering backend, remote MCP server (`/mcp`), tool-calling Genie agent (Gemini Flash-Lite primary, Groq fallback), and React/TypeScript/Vite web app with code-level safety guardrails.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full design and security invariants.

## Prerequisites
- Python 3.11+
- Node.js 20+ & npm
- Docker (for local PostgreSQL) or a Neon PostgreSQL URL

## Quickstart

### 1. Environment Configuration
```bash
cp .env.example .env
```
Update `.env` with:
- `DATABASE_URL` (`postgresql+psycopg://...`)
- `JWT_SECRET` (must be a non-placeholder random string)
- `GEMINI_API_KEY` / `GEMINI_MODEL` (default: `gemini-3.5-flash-lite`)
- `GROQ_API_KEY` / `GROQ_MODEL` (default: `openai/gpt-oss-120b`)

### 2. Start PostgreSQL, Migrate & Seed
```bash
docker run -d --name twiggy-postgres --restart unless-stopped \
  -e POSTGRES_USER=twiggy -e POSTGRES_PASSWORD=twiggy_dev_pw -e POSTGRES_DB=twiggy_genie \
  -p 127.0.0.1:5433:5432 -v twiggy_pgdata:/var/lib/postgresql/data \
  postgres:16-alpine

cd backend
.venv/bin/alembic upgrade head
.venv/bin/python -m app.db.seed
```
To switch to **Neon**, replace `DATABASE_URL` in `.env` with your Neon connection string (`postgresql+psycopg://...?sslmode=require`) and re-run the two commands above.

### 3. Run Backend & Frontend
```bash
# Terminal 1: FastAPI + /mcp on :8000
cd backend
.venv/bin/uvicorn app.main:app --reload --port 8000

# Terminal 2: React/Vite on :5173 (proxies /api and /mcp -> :8000)
cd frontend
npm install && npm run dev
```

Or run Postgres + Backend via Docker Compose:
```bash
docker compose up --build
```

## Key Endpoints
- **Health**: `GET /health`
- **Auth & Profile**: `POST /api/auth/signup`, `POST /api/auth/login`, `GET /api/auth/me`, `GET/PATCH /api/profile`, `POST /api/eval/token`
- **Catalog**: `GET /api/restaurants`, `GET /api/restaurants/{restaurant_id}/menu`
- **Cart**: `GET/DELETE /api/cart`, `POST /api/cart/items`, `PATCH/DELETE /api/cart/items/{dish_id}`
- **Orders**: `POST /api/orders/preview`, `POST /api/orders/confirm-high-value`, `POST/GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/advance`, `POST /api/orders/{id}/cancel`
- **Chat Agent (SSE)**: `POST /api/chat`, `DELETE /api/chat/{session_id}`
- **Remote MCP**: `POST /mcp` (Streamable HTTP, `Authorization: Bearer <jwt>`)

## Tests & Evals
```bash
cd backend
.venv/bin/pytest -v

# Deterministic offline eval (>=25 intents, 0 LLM cost)
.venv/bin/python evals/run_evals.py --mode offline --limit 25

# Live eval against configured Gemini/Groq keys
.venv/bin/python evals/run_evals.py --mode live --limit 25 --output evals/results.json
```

Frontend production build:
```bash
cd frontend && npm run build
```

## Eval Results

Measured locally against PostgreSQL (`120` restaurants, `3,000` dishes, `Dataset/intents.json`):

| Mode | Intents | Task Success | Constraint Violations | Avg Tool Calls | Avg Latency | Est. Cost |
|---|---:|---:|---:|---:|---:|---:|
| **Offline** (deterministic guardrails & catalog) | 40 | **40/40 (100.0%)** | **0** | 3.17 | 259.96 ms | $0.00 |
| **Live** (Groq primary → Gemini fallback, free tier, no pacing delay) | 25 | 6/25 (24.0%)\* | **0** | 0.52 | 1,934.53 ms | $0.00325 |

*\*19 of the 25 live intents hit simultaneous free-tier `HTTP 429` rate limits on both Groq and Gemini during the unpaced burst run, triggering the `60s` circuit-breaker cooldown cleanly with **0 constraint violations** and **0 leaked API keys**. Re-run with paced requests or paid-tier keys for full live pass-rate measurement.*

Raw reports are saved in `backend/evals/results_offline.json` and `backend/evals/results_live.json`.
