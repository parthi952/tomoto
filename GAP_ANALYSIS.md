# Tomato Live — Gap Analysis and Implementation Status

## 1. Requirements checklist

Status reflects the current source and focused tests. Production PostgreSQL/Redis integration has not been run in this workspace.

| Item | Requirement | Status | Implementation |
| --- | --- | --- | --- |
| 1.1 | FastAPI app and OpenAPI docs at `/docs` | PASS | FastAPI/OpenAPI setup in `main.py`; `/docs` remains enabled. |
| 1.2 | Asynchronous dispatch worker; HTTP handlers only enqueue | PASS | Redis Streams worker in `service/dispatch.py`; READY-status handlers enqueue jobs. Worker creates offers outside the request. |
| 1.3 | Redis GEO rider locations and 60-second offline detection | PASS | GEO locations and expiring heartbeat keys; stale GEO members are removed during lookup. |
| 2.1 | `POST /api/orders`, `Idempotency-Key`, `{id,status,total}` | PASS | Validates menu items and customer, stores request hash/key, and resolves duplicate requests. |
| 2.2 | `POST /api/orders/{id}/status` | PASS | Authenticated state-machine transition endpoint with rider availability and dispatch handling. |
| 2.3 | `POST /api/riders/{id}/location` | PASS | Validates coordinates, updates the database and Redis, refreshes the 60-second heartbeat, and publishes tracking updates. |
| 2.4 | `POST /api/riders/{id}/offers/{offerId}/accept` | PASS | Checks ownership, expiry, order/rider locks, and capacity before atomically accepting an offer. |
| 2.5 | `GET /api/orders/{id}` | PASS | Supports internal numeric IDs and public UUIDs, with role-based access checks. |
| 2.6 | Order tracking by SSE or WebSocket | PASS | `GET /api/orders/{id}/track` emits SSE; existing WebSocket routes remain available. SSE listener queues are bounded. |
| 2.7 | Environment-gated `POST /api/eval/actors` | PASS | `EVAL_MODE` gates actor creation; customer, restaurant, and rider actors receive IDs and JWTs, with rider capacity returned. |
| 2.8 | `GET /api/riders/{id}/offers` response contract | PASS | Returns pending, unexpired offers in the requested `{offers: [...]}` shape. |
| 2.9 | Signed `POST /api/payments/webhook` | PASS | HMAC-SHA256 over raw request bytes with the `sha256=<hex>` header format; event IDs prevent replay, and successful payment advances eligible orders to `ACCEPTED`. |
| 3.M1 | JWT auth/RBAC, Pydantic validation, uniform error envelope | PASS | Shared auth dependencies, request models, and application-level HTTP/validation error envelopes. |
| 3.M2 | Canonical order state machine and idempotency | PASS | Canonical states, legacy-state normalization, role-specific transitions, persisted idempotency key/hash, and concurrent duplicate handling. |
| 3.M3 | High-frequency locations and 60-second silent-rider filter | PASS | Location updates refresh Redis GEO and heartbeat data; dispatch filters expired heartbeats. |
| 3.M4 | READY dispatch, nearest rider, 30-second offer expiry/re-offer, locking | PASS | Redis worker finds nearby candidates, checks active capacity, creates expiring offers, expires/retries jobs, and uses database row locks on assignment/acceptance. Expired riders can be offered again. |
| 3.M5 | Realtime coordinates, status, and ETA | PASS | WebSocket/SSE updates carry status, rider location, and distance-based ETA when location/destination data is available. |
| 3.M6 | Payment signature validation and replay protection | PASS | Constant-time HMAC comparison, unique webhook event IDs, persisted payment, and guarded state transition. |
| 3.M7 | Support endpoint with database tools and delay classification | PASS | Gemini function tools read authorized order status and classify stage delays; endpoint fails explicitly when AI is not configured or errors. |
| 4.G1 | Tests for concurrency/race behavior | PARTIAL | Focused tests cover state/idempotency behavior, queueing, location filtering, API contracts, and webhook signatures. Real PostgreSQL lock/race integration tests still need to run against configured services. |
| 4.G2 | Simulator for 200 orders and 100 moving riders | PASS | `dbScript/simulate_dispatch.py` creates 100 riders and 200 READY orders and runs repeated location movement ticks. |

## 2. Operational configuration and limits

- PostgreSQL and Redis must be reachable for application startup; startup creates tables, applies compatibility DDL, creates the dispatch indexes, backfills READY/unassigned orders in bounded pages, and starts the worker.
- Configure `PAYMENT_WEBHOOK_SECRET` to a production secret. The development default is `whsec_aiopen_r2_test`; do not use it in production.
- Set `EVAL_MODE=false` outside evaluation environments.
- Configure `GEMINI_API_KEY` and `GEMINI_MODEL` to enable AI support. Without the key, `/api/support/ask` responds with `503`.
- Dispatch and offer acceptance use PostgreSQL locks, but end-to-end behavior still needs verification with a live PostgreSQL/Redis pair. The in-process SSE/WebSocket manager is per application process; multi-instance deployments need shared pub/sub for cross-process broadcasts.
- ETA is an estimate based on straight-line distance and a fixed 25 km/h speed; it is not route-aware.
- The simulator uses the seeded first customer and restaurant and persists test records. Run it only against a disposable/test database.

## 3. Verification status

- Full pytest suite: **39 passed**. The VS Code test controller did not discover pytest tests, so the suite was run with the workspace-selected Python interpreter.
- Run each test module separately and print per-module results with `.\venv\Scripts\python.exe run_module_tests.py`.
- Optional WebSocket load test defaults to 5,000 messages over 10 connections; configure test-only `STRESS_TEST_TOKEN` and 10 unique orders owned by that customer in `STRESS_TEST_ORDER_IDS` before running `.\venv\Scripts\python.exe tests\stress_test.py`. The payload uses an invalid status so it exercises authenticated handling without changing order state.
- Pylance syntax checks passed for the recently modified Python files; no errors were reported. Existing unused-variable/import hints remain in `App/rider/router.py` and `main.py`.
- PostgreSQL/Redis startup migrations, database concurrency, live dispatch, payment provider integration, and Gemini connectivity remain unverified end-to-end.

## 4. Follow-up before production

1. Run `pytest` in the project environment and add/run PostgreSQL-backed concurrency tests for order idempotency, offer expiry, and capacity limits.
2. Run the app against disposable PostgreSQL and Redis instances; verify startup DDL/backfill, rider location expiry, offer acceptance/re-offer, and graceful shutdown.
3. Configure production secrets and Gemini credentials; send signed webhook and support requests from their respective clients.
4. Use shared pub/sub if deploying more than one API process so SSE/WebSocket broadcasts reach subscribers on every instance.
