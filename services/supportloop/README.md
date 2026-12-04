# supportloop (stand-in)

A banking support chatbot NightWatch watches. It finds help articles, then "asks a model" to
answer. For questions about the customer's own account ("where is my transfer?", "why was I
charged twice?") it first asks the [transactions service](../transactions/README.md). The
bank, the articles and the account data are all made up.

**This is a stand-in, not the real SupportLoop.** The search is word matching, the model is
a fake that runs in-process, and the model names and prices are invented. It needs no API
key and costs nothing. Its token, cost and latency numbers are simulated.

- `standin.py`: the pretend app. To plug in the real one, provide `search()`, `generate()`,
  `get_prompt()` and `account_lookup_needed()`.
- `transactions_client.py`: the call to the transactions service.
- `wrapper.py`: the thin layer that adds failure switches and AI metrics.

## Run it locally (from the repo root)
Start the transactions service on port 8080 first (see its README), then:
```bash
source .venv/bin/activate
ADMIN_TOKEN=local-test uvicorn services.supportloop.main:app --port 8081 --no-access-log
```
In a second terminal:
```bash
curl -X POST localhost:8081/chat -H 'Content-Type: application/json' \
  -d '{"question":"Why was I charged twice?","customer_id":"cust-002"}'
```

## Calling the private transactions service
In the cloud `transactions` only accepts calls that prove who sent them. Locally there is
nothing to do.

| Setting | Local | Cloud Run | AWS Lambda |
|---|---|---|---|
| `TRANSACTIONS_URL` | `http://localhost:8080` | its `https://...run.app` address | its function URL, `https://....lambda-url.<region>.on.aws` |
| `TRANSACTIONS_AUTH` | `none` (default) | `id_token` | `sigv4` |

With `id_token`, each call carries a Google ID token for supportloop's own service account,
fetched inside Cloud Run, with the `transactions` address as its audience. That account needs
`roles/run.invoker` on the `transactions` service. If the token cannot be fetched the log
says `transactions request failed` with `error_type` `AuthError`; if the role is missing it
shows `upstream_status` 403.

With `sigv4`, each request is signed with supportloop's own role (AWS Signature Version 4,
service `lambda`). *Simply put:* we send a fingerprint of the request made with the role's
secret key; AWS works it out again and refuses the call if it differs. The function URL must
use `AuthType=AWS_IAM`, and supportloop's role needs **both** `lambda:InvokeFunctionUrl` and
`lambda:InvokeFunction` on `transactions` ([AWS docs][urls]). Missing credentials show as
`AuthError`; a missing permission shows as `upstream_status` 403. Lambda sets `AWS_REGION`
itself. Not yet tried against a real function URL.

[urls]: https://docs.aws.amazon.com/lambda/latest/dg/urls-auth.html

On AWS it also takes `ADMIN_TOKEN_PARAMETER` and `RUNTIME_FLAGS_PARAMETER`, as described for
[transactions](../transactions/README.md). The image carries the AWS Lambda Web Adapter.

## AI metrics in the logs
| Log message | Fields |
|---|---|
| `documents retrieved` | `retrieval_score`, `documents_used`, `search_index`, `retrieval_latency_ms` |
| `transactions call finished` | `transactions_latency_ms` |
| `llm call finished` | `input_tokens`, `output_tokens`, `cost_usd`, `llm_latency_ms`, `model`, `prompt_version` |

## Failures
### Caused by a deploy: an ordinary setting with a bad value
| Failure | Setting | Healthy default | What the logs show |
|---|---|---|---|
| Cost spike | `RETRIEVAL_TOP_K=12` | 3 | higher `input_tokens`, `documents_used` |
| Cost spike | `LLM_MODEL=standin-large` | standin-small | higher `cost_usd`, same tokens |
| Made-up answers | `PROMPT_VERSION=v2` | v1 | only `prompt_version` changes (see below) |
| Poor retrieval | `SEARCH_INDEX=support-v1` | support-v3 | `low retrieval score` |
| Provider timeouts | `LLM_TIMEOUT_MS=100` | 10000 | `llm request timed out`, status 504 (some requests) |
| Account lookups fail | `TRANSACTIONS_URL` pointing nowhere, or `TRANSACTIONS_TIMEOUT_MS=20` | 3000 ms | `transactions request failed` / `timed out`, status 502 / 504 |
| Bad config | a name that does not exist, e.g. `LLM_MODEL=standin-smal` | | `... not found`, status 500 |

Made-up answers raise no error and no warning. Catching them needs the known-answer check
planned for Phase 2.

### With no deploy: switches changed while running
| Failure | Switch | What the logs show |
|---|---|---|
| Slow provider | `{"llm_slow_ms": 3000}` | `slow llm response` |
| Provider outage | `{"llm_error_rate": 0.5}` | `llm request failed`, status 502 |
| Retrieval drop | `{"retrieval_score_factor": 0.2}` | `low retrieval score` |
| Cost spike | `{"history_tokens": 5000}` | higher `input_tokens` and `cost_usd` |

Send them to `/admin/chaos` with the `X-Chaos-Token` header, the same way as for the
[transactions service](../transactions/README.md). `DELETE /admin/chaos` turns everything off.
