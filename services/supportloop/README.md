# supportloop (stand-in)

A support chatbot NightWatch watches. It finds help articles, then "asks a model" to answer.

**This is a stand-in, not the real SupportLoop.** The search is word matching, the model is
a fake that runs in-process, and the model names and prices are invented. It needs no API
key and costs nothing. Its token, cost and latency numbers are simulated.

- `standin.py`: the pretend app. To plug in the real one, provide `search()`, `generate()`
  and `get_prompt()`.
- `wrapper.py`: the thin layer that adds failure switches and AI metrics.

## Run it locally (from the repo root)
```bash
source .venv/bin/activate
ADMIN_TOKEN=local-test uvicorn services.supportloop.main:app --port 8081 --no-access-log
```
In a second terminal:
```bash
curl -X POST localhost:8081/chat -H 'Content-Type: application/json' \
  -d '{"question":"How do I reset my password?"}'
```

## AI metrics in the logs
| Log message | Fields |
|---|---|
| `documents retrieved` | `retrieval_score`, `documents_used`, `search_index`, `retrieval_latency_ms` |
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
[orders service](../orders/README.md). `DELETE /admin/chaos` turns everything off.
