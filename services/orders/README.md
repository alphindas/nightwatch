# orders service

A small orders API that NightWatch watches. Orders are kept in memory.

## Run it locally (from the repo root)
```bash
uv venv .venv                                   # first time only
source .venv/bin/activate
uv pip install -e ".[dev,orders]"               # first time only
ADMIN_TOKEN=local-test uvicorn services.orders.main:app --port 8080 --no-access-log
```
In a second terminal:
```bash
curl -X POST localhost:8080/orders -H 'Content-Type: application/json' \
  -d '{"item":"keyboard","quantity":2,"unit_price":25.5}'
```

## Failures
There are two kinds, so that "roll back" is not always the right answer.

### Caused by a deploy: an ordinary setting with a bad value
| Failure | Setting | Healthy default | What the logs show |
|---|---|---|---|
| Slow | `DB_POOL_SIZE=1` | 10 | `waited for a database connection` (only with concurrent requests) |
| Errors | `DB_TIMEOUT_MS=50` | 5000 | `database query timed out`, status 503 (most requests, not all) |
| Memory leak | `QUERY_CACHE_MAX_ENTRIES=0` (no limit) | 50 | rising `memory_mb`, `high memory usage` |
| Bad config | `ORDER_CURRENCY=USDD` | USD | `unsupported currency`, status 500 on new orders |

The `service started` log line records the values of these four settings.

### With no deploy: switches changed while running
| Failure | Switch | What the logs show |
|---|---|---|
| Slow | `{"slow_ms": 2000}` | `slow database query`, high `latency_ms` |
| Errors | `{"error_rate": 0.5}` | `database connection failed`, status 503 |
| Memory leak | `{"leak_kb": 1024}` | rising `memory_mb`, `high memory usage` |

These need `ADMIN_TOKEN` (in the cloud, from Secret Manager); without it the endpoint
returns 404.
```bash
curl -X POST localhost:8080/admin/chaos -H 'X-Chaos-Token: local-test' \
  -H 'Content-Type: application/json' -d '{"error_rate": 0.5}'
curl -X DELETE localhost:8080/admin/chaos -H 'X-Chaos-Token: local-test'   # back to normal
```
Failures only show when requests arrive on `/orders`.

## Rule for NightWatch: do not let it see the answer
The app's own logs never mention chaos, and no service setting is named after it. The
telemetry layer (Phase 1, item 3) must also keep calls to `/admin/chaos`, which appear in
Cloud Run's own request logs, away from the agents.

In the cloud, `ADMIN_TOKEN` comes from Secret Manager. Give the secret a neutral name too,
such as `orders-admin-token`, because the name is visible in the service's settings.
