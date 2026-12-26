# Tomato Live — Backend Gap Analysis Report (Updated)

## 1. Gap Analysis Checklist

| Item | Requirement | Status | File Path & Notes |
| :--- | :--- | :--- | :--- |
| **1.1** | FastAPI app with OpenAPI docs at `/docs` | **PASS** | `main.py` |
| **1.2** | Async background dispatch worker (queue/pub-sub, never in HTTP handler) | **PASS** | `service/dispatch.py` (Redis Streams worker + `dispatch_order_to_nearest_rider` + `sweep_expired_offers` wired in `main.py`) |
| **1.3** | Redis GEO rider locations + 60s TTL offline detection | **PASS** | `service/location.py` (`GEOADD`, `SETEX 60s`, `GEOSEARCH` with stale cleanup) |
| **2.1** | `POST /api/orders` (`Idempotency-Key` header, returns `id`, `status`, `total`) | **PASS** | `App/api/router.py` (`create_order_api` + partial unique index on `orders.idempotency_key`) |
| **2.2** | `POST /api/orders/{id}/status` | **PASS** | `App/api/router.py` (`update_order_status_api`) + restored `PATCH /restaurant/orders/{order_id}/status` |
| **2.3** | `POST /api/riders/{id}/location` (5s pings) | **PASS** | `App/api/router.py` (`update_rider_location_api` -> Redis GEO + 60s TTL + dynamic ETA broadcast) |
| **2.4** | `POST /api/riders/{id}/offers/{offerId}/accept` | **PASS** | `App/api/router.py` -> `service/dispatch.py:accept_dispatch_offer` (`FOR UPDATE SKIP LOCKED` + capacity check) |
| **2.5** | `GET /api/orders/{id}` | **PASS** | `App/api/router.py` (`get_order_api`) |
| **2.6** | `GET /api/orders/{id}/track` (SSE) or WebSocket | **PASS** | `App/api/router.py` (`GET /api/orders/{id}/track` SSE) + `main.py` (`WS /ws/orders/{order_id}`) |
| **2.7** | `POST /api/eval/actors` (env-gated, actor/token/capacity schema) | **PASS** | `App/api/router.py` (`EVAL_MODE=true` gated, single transaction, returns IDs + JWT tokens) |
| **2.8** | `GET /api/riders/{id}/offers` (`{"offers": [{"offer_id", "order_id"}]}`) | **PASS** | `App/api/router.py` (`get_rider_offers_api`) |
| **2.9** | `POST /api/payments/webhook` (HMAC-SHA256 `whsec_aiopen_r2_test`) | **PASS** | `App/api/router.py` (`verify_webhook_signature` + `webhook_events` replay protection + `ACCEPTED` transition) |
| **3.M1** | JWT Auth & RBAC, Pydantic, uniform error format | **PASS** | `middleware/auth.py` + global uniform exception handlers in `main.py` (`detail` + `error` envelope) |
| **3.M2** | Strict Order State Machine (`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`) + idempotency | **PASS** | `service/order_state.py` (`CANONICAL_TRANSITIONS` + legacy compatibility) + `orders.idempotency_key` |
| **3.M3** | High-frequency location storage + 60s silent rider offline filter | **PASS** | `service/location.py` + `POST /api/riders/{id}/location` |
| **3.M4** | Dispatch on `READY`, nearest free rider, 30s offer expiry & re-offer, row locking | **PASS** | `service/dispatch.py` (`dispatch_offers` table in `module/dispatch.py`, `FOR UPDATE SKIP LOCKED`, 30s TTL) |
| **3.M5** | Realtime SSE/WebSocket push for coordinates, status, dynamic ETA | **PASS** | `service/location.py` (`haversine_km`, `estimate_eta_minutes`) + `service/websoket.py` + SSE track stream |
| **3.M6** | Payment webhook HMAC verification, replay protection, `ACCEPTED` on `payment.succeeded` | **PASS** | `App/api/router.py` + `payments` & `webhook_events` tables in `module/dispatch.py` |
| **3.M7** | `POST /api/support/ask` with real DB queries + delay reason classification | **PASS** | `service/support.py` (real DB snapshot + delay classifier + optional `google-genai` when `GEMINI_API_KEY` is set) |
| **4.G1** | Integration/unit tests for concurrency/race conditions & contracts | **PASS** | `tests/test_dispatch_races.py`, `tests/test_api_contracts.py`, `tests/test_dispatch_worker.py` |
| **4.G2** | Load simulator script (200 orders & 100 moving riders) | **PASS** | `dbScript/simulate_dispatch.py` |

## 2. Environment Variables Required for Full Runtime

- `DATABASE_URL` — PostgreSQL asyncpg connection URL
- `REDIS_URL` — Redis URL (defaults to `redis://localhost:6379/0`)
- `JWT_SECRET` — at least 32 characters
- `EVAL_MODE=true` — required to enable `POST /api/eval/actors`
- `WEBHOOK_SECRET=whsec_aiopen_r2_test` — HMAC-SHA256 verification secret
- `GEMINI_API_KEY` — optional; enables Gemini 2.5 Flash grounded answers in `POST /api/support/ask`
