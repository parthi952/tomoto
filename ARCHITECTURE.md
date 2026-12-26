# Tomato Live — Architecture

Tomato Live is a single-deployable FastAPI backend designed around clear module boundaries so orders, payments, dispatch, location ingestion, and live tracking can evolve independently without running heavy work inside HTTP request handlers.

---

## System Overview

```mermaid
flowchart LR
    Client["Customers / Restaurants / Riders / Eval"]
    API["FastAPI App (main.py)"]
    PG["PostgreSQL (SQLAlchemy Async)"]
    Redis["Redis (Streams + GEO + TTL)"]
    Worker["Background Dispatch Worker"]
    Realtime["SSE / WebSocket Gateway"]
    Gemini["Gemini AI Support"]

    Client --> API
    API --> PG
    API --> Redis
    API --> Realtime
    API --> Gemini
    API -- "XADD order.ready" --> Redis
    Redis -- "XREADGROUP / XAUTOCLAIM" --> Worker
    Worker --> PG
    Worker --> Redis
    Worker --> Realtime
```

---

## Core Components

### 1. API Layer (`App/api/` & role routers)
- Role-based routers (`/customer`, `/restaurant`, `/rider`, `/admin`) handle day-to-day console flows.
- Contract routers under `/api` provide the standardized evaluation and integration surface:
  - `orders.py` — order creation (`Idempotency-Key`), lookup, status transitions, and SSE tracking (`/api/orders/{id}/track`).
  - `riders.py` — 5-second location pings, active offer polling, and atomic offer acceptance.
  - `payments.py` — HMAC-SHA256 webhook ingestion (`t=<ts>,v1=<hex>`) with replay protection.
  - `eval.py` — environment-gated (`EVAL_MODE=true`) actor provisioning endpoint.
  - `support.py` — Gemini tool-calling assistant reading real order state from PostgreSQL.
- Global exception handlers in `main.py` normalize HTTP, validation, and unexpected errors into a single `{ "error": { "code", "message", "details" } }` envelope.

### 2. Data Layer (`module/`)
- PostgreSQL is the source of truth for durability and transactional locking.
- Key tables:
  - `customers`, `restaurants`, `menu_items`, `riders`, `admins`
  - `orders` (canonical states `PLACED`, `ACCEPTED`, `READY`, `PICKED_UP`, `DELIVERED`, `CANCELLED`, plus `(customer_id, idempotency_key)` uniqueness and paired delivery coordinates)
  - `order_items`
  - `dispatch_offers` (30-second offer TTL, `attempt` counter, partial unique index ensuring only one `PENDING` offer per order)
  - `payments` & `webhook_events` (strict replay protection via unique `event_id`)
- Startup migrations in `main.py` ensure new columns, indexes, and constraints exist on existing databases idempotently.

### 3. Rider Location Ingestion (Redis GEO + 60s TTL)
- Riders ping `POST /api/riders/{id}/location` every ~5 seconds.
- Coordinates are persisted to PostgreSQL (`current_lat`, `current_lng`, `last_location_at`) and written to Redis:
  - `GEOADD` stores coordinates in the geospatial index for fast radius lookups.
  - A per-rider key with a 60-second expiry tracks liveness. Any rider silent for 60 seconds expires automatically and is excluded from dispatch.

### 4. Asynchronous Dispatch Worker (`service/dispatch.py`)
- HTTP handlers never run dispatch matching inline. When an order becomes `READY`, the endpoint enqueues an `order.ready` message to Redis Streams and returns immediately.
- A background `asyncio` task started in FastAPI's lifespan consumes jobs via consumer groups (`XREADGROUP`) with pending-message recovery (`XAUTOCLAIM`).
- For each ready order, the worker:
  1. Queries Redis GEO for nearest online riders within radius.
  2. Filters out riders already offered this order or at capacity.
  3. Creates a `PENDING` row in `dispatch_offers` expiring in 30 seconds and broadcasts the offer over WebSocket.
- A periodic sweep loop marks overdue `PENDING` offers as `EXPIRED` and re-enqueues/offers the order to the next nearest eligible rider.

### 5. Concurrency & Safety Guarantees
- **One order → at most one rider:** Offer acceptance locks the `orders` row and `dispatch_offers` row with `SELECT ... FOR UPDATE`, verifies `order.rider_id IS NULL` and `offer.status == 'PENDING'`, and rejects competing pending offers for the same order in the same transaction.
- **Rider capacity enforcement:** Acceptance also locks the `riders` row and counts active `READY`/`PICKED_UP` orders before assigning; if `active_count >= rider.capacity`, the transaction rolls back with `409 Conflict`.
- **Idempotent order creation:** Duplicate `Idempotency-Key` values per customer return the existing order (with request hash validation) instead of creating a second row.
- **Webhook replay protection:** `webhook_events.event_id` uses `INSERT ... ON CONFLICT DO NOTHING` inside the same transaction that transitions `PLACED -> ACCEPTED` and records payment.

### 6. Realtime Tracking (`service/websoket.py` & SSE)
- **SSE (`GET /api/orders/{id}/track`):** Streams status, rider coordinates, and recalculated ETA to subscribed customers.
- **WebSocket (`ws://<host>:8000/restaurant/ws/orders/{order_id}?token=<JWT>`):** Authenticates the JWT, verifies order ownership (or admin role), broadcasts live events (`order.status_updated`, `order.payment_succeeded`, `order.rider_assigned`, `rider.location_updated`), and accepts role-validated status transitions.

### 7. Grounded AI Support (`App/api/support.py`)
- Uses Google Gemini with explicit tool declarations (`get_order_status`, `classify_order_delay`) and automatic function calling disabled so every tool invocation is executed and authorized by the server against PostgreSQL.
- Prevents hallucinated statuses or timelines by answering strictly from live DB snapshots and stage-based delay thresholds.

---

## Key Tradeoffs & Next Steps

- **In-memory WebSocket rooms:** Simple and fast for a single instance; scaling horizontally across multiple workers/pods would add Redis Pub/Sub fan-out so every instance receives room broadcasts.
- **Startup DDL vs Alembic:** Idempotent startup migrations keep local and evaluation deploys zero-step; moving to versioned Alembic migrations would make multi-step schema rollbacks safer in production.
- **Single-region Redis:** Running Redis Sentinel/Cluster and adding a dead-letter stream for repeatedly failing dispatch jobs would improve resilience under heavy spikes.
