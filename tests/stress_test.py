import asyncio
import json
import time
import websockets

WS_URL = "ws://127.0.0.1:8000/ws/orders/1"
TOTAL_MESSAGES = 500_000
CONCURRENCY = 50


async def ws_worker(worker_id: int, count: int, stats: dict):
    payload = json.dumps({"status": "preparing"})
    async with websockets.connect(f"ws://127.0.0.1:8000/ws/orders/{worker_id}") as ws:
        for _ in range(count):
            start = time.perf_counter()
            try:
                await ws.send(payload)
                await ws.recv()
            except Exception:
                stats["errors"] += 1
            elapsed = (time.perf_counter() - start) * 1000
            stats["total_ms"] += elapsed
            if elapsed < stats["min_ms"]:
                stats["min_ms"] = elapsed
            if elapsed > stats["max_ms"]:
                stats["max_ms"] = elapsed


async def main():
    stats = {"errors": 0, "total_ms": 0.0, "min_ms": float("inf"), "max_ms": 0.0}
    per_worker = TOTAL_MESSAGES // CONCURRENCY

    t0 = time.perf_counter()
    await asyncio.gather(*(ws_worker(i + 1, per_worker, stats) for i in range(CONCURRENCY)))
    total_s = time.perf_counter() - t0
    done = per_worker * CONCURRENCY

    print(f"\n--- WebSocket Stress Test: {WS_URL} ({done:,} msgs, {CONCURRENCY} connections) ---")
    print(f"Total time : {total_s:.2f}s | Msg/sec: {done / total_s:,.1f}")
    print(f"Errors     : {stats['errors']}")
    print(f"Latency ms : min={stats['min_ms']:.2f} | avg={stats['total_ms'] / done:.2f} | max={stats['max_ms']:.2f}")


if __name__ == "__main__":
    asyncio.run(main())
