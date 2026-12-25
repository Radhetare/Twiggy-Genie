# Twiggy Genie — Architecture

## Overview

Twiggy Genie is an AI-assisted food ordering system built with strict **code-level safety guardrails** shared between a FastAPI REST API, a remote Streamable HTTP MCP server (`/mcp`), a provider-abstracted tool-calling agent (Gemini Flash-Lite primary, Groq fallback), and a React/TypeScript/Vite web app.

```mermaid
flowchart LR
    UI["React + Vite Web App\n(:5173)"] -->|"REST + SSE (/api/*)"| API["FastAPI Backend\n(:8000)"]
    MCPClient["External MCP Client / Eval"] -->|"Streamable HTTP + Bearer JWT\n(/mcp)"| API
    API --> Agent["Genie Agent\n(Gemini primary -> Groq fallback)"]
    Agent --> Services["Shared Commerce Services\n(catalog, cart, orders, eta, guardrails)"]
    API --> Services
    Services --> DB[("PostgreSQL\n(Local Docker / Neon)")]
```

## Core Components

### 1. Data Layer (`backend/app/db/`)
- **ORM**: SQLAlchemy 2.x with Alembic migrations (`0001_initial_schema`, `0002_unique_confirmation_id`).
- **Tables**: `users`, `restaurants`, `dishes`, `carts`, `cart_items`, `order_confirmations`, `orders`, `order_items`.
- **Seed**: Idempotent `python -m app.db.seed` loading `120` restaurants (`R001`–`R120`) and `3,000` dishes (`D0001`–`D3000`) with original IDs preserved verbatim.
- **Integrity**:
  - Unique index on `orders.confirmation_id` prevents duplicate orders from a single confirmation.
  - SQLite fallback enables `PRAGMA foreign_keys=ON`.

### 2. Shared Commerce Services & Guardrails (`backend/app/services/`)
- `eta.py`: Deterministic Haversine distance + ETA (`prep_minutes + travel @ 22 km/h + 5m buffer`).
- `guardrails.py`: Hard code-level gates raising `GuardrailViolationError` (`409`/`404`):
  - `RESTAURANT_CLOSED` (`is_open = false`)
  - `ALLERGEN_VIOLATION` (normalized lowercase intersection with user profile)
  - `DIET_VIOLATION` (`veg`, `jain`, `eggetarian`, `nonveg`)
  - `DIFFERENT_RESTAURANT` (single-restaurant cart unless `clear_existing=true`)
  - `INVALID_CONFIRMATION`, `CONFIRMATION_ALREADY_USED`, `CONFIRMATION_EXPIRED`, `STALE_CONFIRMATION`
  - `HIGH_VALUE_CONFIRM_REQUIRED` (orders > ₹2,000 require explicit re-confirmation)
  - Soft warning: `BUDGET_EXCEEDED` (default profile budget)
- `cart.py`: Row-locked single-restaurant cart CRUD, positive-quantity re-validation, and monotonic `cart.version` bumping.
- `orders.py`: Atomic compare-and-set cart version claim + single-use confirmation consumption, boundary-aligned 30s auto-advance status simulator (`PLACED` → `ACCEPTED` → `PREPARING` → `OUT_FOR_DELIVERY` → `DELIVERED`), manual advance, and cancel allowed strictly before `OUT_FOR_DELIVERY`.

### 3. Remote MCP Server (`backend/app/mcp_server.py`)
- Built on **`mcp 2.4.1`** (`MCPServer`, stateless Streamable HTTP) mounted directly at `/mcp`.
- Pure-ASGI `MCPAuthMiddleware` enforces `Authorization: Bearer <jwt>` (`401` on missing, invalid, or non-Bearer headers) and binds `user_id` via per-request `ContextVar`.
- Exposes **9 typed tools**: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `confirm_high_value`, `place_order`, `track_order`, `cancel_order`.
- Guardrail errors return `CallToolResult(is_error=True)` with structured JSON so agents can self-correct.

### 4. Genie Agent (`backend/app/services/llm.py`, `agent.py`)
- Direct `httpx` REST calls (no heavy LLM SDKs):
  - **Primary**: Gemini (`x-goog-api-key` header — never URL query params).
  - **Fallback**: Groq OpenAI-compatible API (`Authorization: Bearer`).
- Automatic fallback on missing/placeholder keys, timeouts, `429`, `5xx`, or malformed responses.
- Errors are sanitized (`_sanitize_error`) so API keys and query strings never leak to logs or SSE clients.
- Compact tool history projections prevent token bloat / HTTP `413` limits across multi-turn sessions.
- SSE events emitted by `POST /api/chat`: `meta`, `tool_call`, `tool_result`, `delta`, `cart`, `done`, `error`.

### 5. Web App (`frontend/`)
- React + TypeScript + Vite dark food-assistant interface.
- Features: Auth (Login/Signup with readable `422` formatting), streaming Chat with safe Markdown table renderer, toggleable **Trace (N)** debug drawer, Live Cart sidebar (`+/-`, clear, preview, >₹2,000 confirmation, place, cancel recent orders), and Profile editor modal.
