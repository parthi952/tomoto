# Tomato Live — Backend Gap Analysis Report

## 1. Gap Analysis Checklist

| Item | Requirement | Status | File Path & Line Numbers |
| :--- | :--- | :--- | :--- |
| **1.1** | FastAPI app with OpenAPI docs at `/docs` | **PASS** | `main.py` (line 40) |
| **1.2** | Async background dispatch worker (queue/pub-sub, never in HTTP handler) | **PARTIAL** | `service/dispatch.py` (Redis Streams worker; the HTTP handler only enqueues READY events; rider assignment remains out of scope) |
| **1.3** | Redis GEO / PostGIS rider locations + 60s TTL offline detection | **MISSING** | — (`redis` in `requirements.txt`, unused) |
| **2.1** | `POST /api/orders` (`Idempotency-Key` header, returns `id`, `status`, `total`) | **MISSING** | Only `POST /customer/orders` exists in `App/customer/router.py` |
| **2.2** | `POST /api/orders/{id}/status` | **MISSING** | Only `PATCH /restaurant/orders/{order_id}/status` & `PATCH /rider/orders/{order_id}/status` |
| **2.3** | `POST /api/riders/{id}/location` (5s pings) | **MISSING** | Only `PATCH /rider/availability` in `App/rider/router.py` |
| **2.4** | `POST /api/riders/{id}/offers/{offerId}/accept` | **MISSING** | — |
| **2.5** | `GET /api/orders/{id}` | **MISSING** | Only `GET /customer/orders` |
| **2.6** | `GET /api/orders/{id}/track` (SSE) or WebSocket | **PARTIAL** | `WS /ws/orders/{order_id}` in `service/websoket.py` (lines 33–42; no SSE) |
| **2.7** | `POST /api/eval/actors` (env-gated, exact actor/token/capacity schema) | **MISSING** | — |
| **2.8** | `GET /api/riders/{id}/offers` (`{"offers": [{"offer_id", "order_id"}]}`) | **MISSING** | — |
| **2.9** | `POST /api/payments/webhook` (HMAC-SHA256 `whsec_aiopen_r2_test`) | **MISSING** | — |
| **3.M1** | JWT Auth & RBAC (`customer`, `restaurant`, `rider`, `admin`), Pydantic, uniform error format | **PARTIAL** | `middleware/auth.py` (lines 1–72; RBAC works, no global uniform exception handler) |
| **3.M2** | Strict Order State Machine (`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`) + idempotency | **MISSING** | Current states: `pending`, `confirmed`, `preparing`, `picked_up`, `delivered`, `cancelled` in `module/restaurant.py` |
| **3.M3** | High-frequency location storage + 60s silent rider offline filter | **MISSING** | — |
| **3.M4** | Dispatch on `READY`, nearest free rider, 30s offer expiry & re-offer, row/distributed locking | **MISSING** | — |
| **3.M5** | Realtime SSE/WebSocket push for coordinates, status, dynamic ETA | **PARTIAL** | `service/websoket.py` (lines 33–53; echoes/broadcasts rooms, no dynamic ETA) |
| **3.M6** | Payment webhook HMAC verification, replay protection, `ACCEPTED` on `payment.succeeded` | **MISSING** | — |
| **3.M7** | `POST /api/support/ask` with real DB tool calls + delay reason classification | **MISSING** | — (`google-genai` in `requirements.txt`, unused) |
| **4.G1** | Integration tests for concurrency/race conditions | **PARTIAL** | `tests/test_dispatch_races.py` (lines 1–14; tests 401 auth only, not DB row-lock/offer races) |
| **4.G2** | Load simulator script (200 orders & 100 moving riders) | **PASS** | `dbScript/simulate_dispatch.py` (lines 1–82; creates 1000 riders & 2000 orders) |

## 2. Critical Bugs & Evaluation Blockers

1. **Route Prefix & Contract Mismatch**: Existing routes are mounted under `/customer`, `/restaurant`, `/rider`, `/admin` instead of `/api/...`, so automated evaluation calls to `/api/orders`, `/api/eval/actors`, `/api/payments/webhook`, `/api/riders/{id}/offers`, and `/api/support/ask` will return `404 Not Found`.
2. **State Machine Mismatch**: `orders.status` uses `pending / confirmed / preparing` instead of `PLACED / ACCEPTED / READY / PICKED_UP / DELIVERED`, and has no transition validation.
3. **No Idempotency or Replay Protection**: `POST /customer/orders` does not check `Idempotency-Key`, and there is no `payments` / `webhook_events` table to prevent duplicate webhook processing.
4. **No Offer Expiry / Locking**: There is no `dispatch_offers` table, no 30-second TTL, and no `SELECT ... FOR UPDATE` / Redis lock to prevent double assignment or capacity overflow.

## 3. Prioritized Action Plan

1. **Add `/api` Contract Router & State Machine (`M2`)**: Update `Order.status` to `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`, add `idempotency_key` on `orders`, and expose `POST /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/status`.
2. **Add `POST /api/eval/actors` (`2.7`)**: Env-gated (`EVAL_MODE=true`) endpoint creating riders (with `capacity`), restaurants, and customers in a single transaction and returning their IDs + JWT tokens.
3. **Redis GEO + 60s TTL (`M3`) & Dispatch Worker (`M4`)**: Store rider coordinates in Redis (`GEOADD` + `SETEX` 60s key), run an `asyncio` background worker triggered on `READY` that creates 30s-expiring `dispatch_offers` and uses `SELECT ... FOR UPDATE` on `POST /api/riders/{id}/offers/{offerId}/accept`.
4. **Payment Webhook (`M6`) & AI Support (`M7`)**: Implement `POST /api/payments/webhook` with HMAC-SHA256 (`whsec_aiopen_r2_test`) + replay protection, and `POST /api/support/ask` using `google-genai` tool calls against PostgreSQL.
