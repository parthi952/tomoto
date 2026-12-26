import asyncio
import json
import math
import statistics
import sys
import time
from pathlib import Path
from urllib.parse import quote

import websockets
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class StressTestSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    stress_test_ws_url: str = "ws://127.0.0.1:8000/restaurant/ws/orders"
    stress_test_token: str = ""
    stress_test_order_ids: str = ""
    stress_test_messages: int = 5000
    stress_test_concurrency: int = 10


settings = StressTestSettings()
WS_URL = settings.stress_test_ws_url
TOKEN = settings.stress_test_token
ORDER_IDS = [
    value.strip()
    for value in settings.stress_test_order_ids.split(",")
    if value.strip()
]
TOTAL_MESSAGES = settings.stress_test_messages
CONCURRENCY = settings.stress_test_concurrency
SAFE_PAYLOAD = json.dumps({"status": "not-a-real-order-status"})


def percentile(samples: list[float], value: float) -> float:
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(len(ordered) * value) - 1)]


async def ws_worker(order_id: str, count: int, stats: dict) -> None:
    url = f"{WS_URL}/{quote(order_id, safe='')}?token={quote(TOKEN or '', safe='')}"
    try:
        async with websockets.connect(url) as websocket:
            for _ in range(count):
                started = time.perf_counter()
                await websocket.send(SAFE_PAYLOAD)
                response = json.loads(await websocket.recv())
                stats["latencies_ms"].append((time.perf_counter() - started) * 1000)
                if response.get("error", {}).get("code") != "HTTP_422":
                    stats["errors"] += 1
    except Exception as exc:
        stats["errors"] += 1
        stats["failures"].append(f"order {order_id}: {type(exc).__name__}: {exc}")


async def main() -> int:
    if not TOKEN:
        print("ERROR: Set STRESS_TEST_TOKEN to a test customer's JWT.", file=sys.stderr)
        return 2
    if CONCURRENCY < 1 or TOTAL_MESSAGES < 1 or CONCURRENCY > TOTAL_MESSAGES:
        print(
            "ERROR: Set positive STRESS_TEST_CONCURRENCY and "
            "STRESS_TEST_MESSAGES, with messages >= connections.",
            file=sys.stderr,
        )
        return 2
    if len(ORDER_IDS) < CONCURRENCY or len(set(ORDER_IDS)) != len(ORDER_IDS):
        print(
            "ERROR: Provide at least one unique owned test order ID per connection "
            "in STRESS_TEST_ORDER_IDS.",
            file=sys.stderr,
        )
        return 2

    base_count, remainder = divmod(TOTAL_MESSAGES, CONCURRENCY)
    stats = {"latencies_ms": [], "errors": 0, "failures": []}
    started = time.perf_counter()
    await asyncio.gather(
        *(
            ws_worker(
                ORDER_IDS[index],
                base_count + (1 if index < remainder else 0),
                stats,
            )
            for index in range(CONCURRENCY)
        )
    )
    elapsed = time.perf_counter() - started
    completed = len(stats["latencies_ms"])
    latencies = stats["latencies_ms"]

    print(
        f"\n--- Authenticated WebSocket load test: "
        f"{completed:,}/{TOTAL_MESSAGES:,} messages, {CONCURRENCY} connections ---"
    )
    print(f"Elapsed: {elapsed:.2f}s | Throughput: {completed / elapsed:,.1f} msg/s")
    print(f"Errors: {stats['errors']}")
    if latencies:
        print(
            "Latency ms: "
            f"min={min(latencies):.2f} "
            f"avg={statistics.fmean(latencies):.2f} "
            f"p95={percentile(latencies, 0.95):.2f} "
            f"p99={percentile(latencies, 0.99):.2f} "
            f"max={max(latencies):.2f}"
        )
    for failure in stats["failures"][:10]:
        print(f"Failure: {failure}")
    return 1 if stats["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
