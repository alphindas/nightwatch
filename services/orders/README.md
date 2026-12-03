# orders service

A small orders API that NightWatch watches. Orders are kept in memory.

## Run it locally (from the repo root)
```bash
uv venv .venv                                   # first time only
source .venv/bin/activate
uv pip install -e ".[dev,orders]"               # first time only
CHAOS_TOKEN=local-test uvicorn services.orders.main:app --port 8080 --no-access-log
```
In a second terminal:
```bash
curl -X POST localhost:8080/orders -H 'Content-Type: application/json' \
  -d '{"item":"keyboard","quantity":2,"unit_price":25.5}'
```

## Failure switches
| Failure | At startup (like a bad deploy) | While running (no deploy) | What the logs show |
|---|---|---|---|
| Slow | `CHAOS_SLOW_MS=2000` | `{"slow_ms": 2000}` | `slow database query`, high `latency_ms` |
| Errors | `CHAOS_ERROR_RATE=0.5` | `{"error_rate": 0.5}` | `database connection failed`, status 503 |
| Memory leak | `CHAOS_LEAK_KB=1024` | `{"leak_kb": 1024}` | rising `memory_mb`, `high memory usage` |
| Bad config | `ORDER_CURRENCY=USDD` | not possible | `unsupported currency`, status 500 |

Change switches while running (needs `CHAOS_TOKEN`; without it the endpoint returns 404):
```bash
curl -X POST localhost:8080/admin/chaos -H 'X-Chaos-Token: local-test' \
  -H 'Content-Type: application/json' -d '{"error_rate": 0.5}'
curl -X DELETE localhost:8080/admin/chaos -H 'X-Chaos-Token: local-test'   # back to normal
```
Switches only take effect when requests arrive on `/orders`.

## Rule for NightWatch: do not let it see the answer
The app's own logs never mention chaos. Two other places could still give it away, so the
telemetry layer (Phase 1, item 3) must hide them from the agents:
- `CHAOS_*` environment variables in a revision's settings
- calls to `/admin/chaos` in Cloud Run's own request logs
