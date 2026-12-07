# Telemetry: how the agents see the world

Code: `nightwatch/common/`. Agents get three read-only questions, answered the same way in
every mode:

| Call | Answer |
|---|---|
| `get_logs(service, start, end, min_severity, text, limit)` | newest matching log lines |
| `get_metric(service, metric, start, end)` | one number per minute |
| `get_deploys(service, limit)` | latest revisions and their settings |

## Where the data comes from
| | `local` | `gcp` | `aws` |
|---|---|---|---|
| Logs | `<folder>/<service>.log` | Cloud Logging MCP server, `list_log_entries` | CloudWatch Logs, `FilterLogEvents` |
| `request_count`, `error_rate`, `latency_p95_ms` | worked out from logs | Cloud Monitoring MCP server, `list_timeseries` | CloudWatch, `GetMetricData` on the function URL metrics |
| `memory_mb`, tokens, cost, LLM latency, retrieval score | worked out from logs | worked out from logs | worked out from logs |
| `memory_utilization` | not available | Cloud Monitoring | Lambda `REPORT` log lines |
| Deploys | `<folder>/deploys.json` | Cloud Run Admin API (`revisions.list`) | Lambda `ListVersionsByFunction` and `GetAlias` |

Deploys do not use MCP because the Cloud Run MCP server has no tool that lists revisions
(checked 2026-12-03).

## The `aws` backend
- A "revision" is a published Lambda version. `transactions-00003` is version 3.
- The alias `live` says which version serves traffic. After a rollback that is not the newest
  one, so the agent is told `serving_traffic_now` for each deploy. Only `aws` mode adds this.
- It calls AWS with boto3 directly, not through the CloudWatch MCP server: that server is a
  separate local process, and boto3 can be tested offline.
- It only starts as the read-only role: `export AWS_PROFILE=nightwatch-investigator`. It asks
  AWS who it is logged in as and refuses anything else. No setting skips this. It checks the
  role's name; what the role may do is set by its policy.
- Cost: `GetMetricData` is not in the free tier ($0.01 per 1,000 metrics requested). One
  `get_metric` call asks for one metric (`error_rate` for two).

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

A throttled CloudWatch call is retried by boto3's "standard" mode, up to 8 attempts. A log
query that needs more than 50 pages is refused rather than answered from part of the data.

## Verified live on AWS
From the investigations run on AWS on 2026-12-05 and 2026-12-06 (README, "Deployed on AWS"):
- As the read-only role, the agent read real CloudWatch logs, CloudWatch metrics and Lambda
  versions, and named the right cause each time it reached a conclusion
  (`memory_leak_in_code`, `failing_dependency`, `query_timeout_too_short`).

## Not yet verified on AWS
- The `Resource` value `<function>:live` on function URL metrics, and that the metrics exist
  for exactly the dimensions `FunctionName` and `Resource`. The docs only show `$LATEST`.
- That the `p95` statistic works on `UrlRequestLatency`.
- The JSON filter pattern on our log lines.
- The exact text of the `REPORT` line when a function times out or runs out of memory, and
  whether "Max Memory Used" is per request or the highest since that copy started.
- What `CodeSha256` is for a container image. It is shown as an opaque code hash.

## Not yet verified (needs your GCP project)
- A real reply from `list_log_entries` and `list_timeseries`. The field names come from the
  tool descriptions the servers publish.
- That `roles/run.viewer` allows `run.revisions.list` for the agents' service account.
- Cost and quota of MCP calls: the MCP pages do not state them.
