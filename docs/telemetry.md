# Telemetry: how the agents see the world

Code: `nightwatch/common/`. Agents get three read-only questions, answered the same way in
both modes:

| Call | Answer |
|---|---|
| `get_logs(service, start, end, min_severity, text, limit)` | newest matching log lines |
| `get_metric(service, metric, start, end)` | one number per minute |
| `get_deploys(service, limit)` | latest revisions and their settings |

## Where the data comes from
| | `local` | `gcp` |
|---|---|---|
| Logs | `<folder>/<service>.log` | Cloud Logging MCP server, `list_log_entries` |
| `request_count`, `error_rate`, `latency_p95_ms` | worked out from logs | Cloud Monitoring MCP server, `list_timeseries` |
| `memory_mb`, tokens, cost, LLM latency, retrieval score | worked out from logs | worked out from logs |
| `memory_utilization` | not available | Cloud Monitoring |
| Deploys | `<folder>/deploys.json` | Cloud Run Admin API (`revisions.list`) |

Deploys do not use MCP because the Cloud Run MCP server has no tool that lists revisions
(checked 2026-12-03).

## What is always removed
The three calls live in one base class, so no backend can skip these:
- any log line, revision or setting that mentions `chaos` in any letter case, which covers
  `/admin/chaos` and `CHAOS_`
- the values of settings whose names end in `TOKEN`, `KEY`, `SECRET` or `PASSWORD`
- secret names, and (in `gcp` mode) caller IP and browser from request logs

Service names are checked before they go into a cloud query, and search text is never sent
to the cloud. Log text is still untrusted: wrapping it against prompt injection is Phase 3.

## Nothing disappears silently
Every hidden line is remembered and counted (`removed_line_count`). The scenario runner calls
`audit_removed` and fails a scenario if any of its expected evidence was hidden, so a planted
injection line cannot be quietly filtered out. Agents have no tool for either.

## Rate limits
Cloud Logging allows 60 `entries.list` requests a minute per project. A rate-limited log query
waits 2, 5, 10, 20, then 30 seconds before giving up. Each page of 500 entries is one request.

## Not yet verified (needs your GCP project)
- A real reply from `list_log_entries` and `list_timeseries`. The field names come from the
  tool descriptions the servers publish.
- That `roles/run.viewer` allows `run.revisions.list` for the agents' service account.
- Cost and quota of MCP calls: the MCP pages do not state them.
