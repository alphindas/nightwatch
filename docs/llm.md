# Which language model NightWatch uses

Code: `nightwatch/agents/llm.py`. One setting, `LLM_PROVIDER`:

| `LLM_PROVIDER` | Default model | Needs |
|---|---|---|
| `vertex` (default) | `gemini-3.8-flash` | `GCP_PROJECT_ID`, Google login; `VERTEX_LOCATION` defaults to `global` |
| `gemini_api` | `gemini-3.8-flash` | `GEMINI_API_KEY` |
| `groq` | `openai/gpt-oss-120b` | `GROQ_API_KEY`, and `uv pip install -e ".[groq]"` |

`NIGHTWATCH_LLM_MODEL` overrides the model (for Groq, e.g. `openai/gpt-oss-20b`). The older
name `NIGHTWATCH_MODEL` still works if the new one is not set. `LLM_MODEL` is SupportLoop's
setting and NightWatch ignores it.

**Do not give NightWatch the same provider as SupportLoop.** SupportLoop uses Groq. If both
did, a Groq outage would break the app and the investigator at the same moment.

## For now: `LLM_PROVIDER=groq` for real runs (decided 2026-12-04)
Amazon Bedrock is waiting on a quota increase. Until it is approved, real NightWatch runs use
`LLM_PROVIDER=groq`. There is no clash yet, because the SupportLoop stand-in uses a fake model
and calls no provider.

**NightWatch must switch off Groq before the real SupportLoop is plugged in.**

NightWatch still logs its "would share Groq" warning on every Groq run. Results measured on
Groq must be labelled with the model, and not mixed with results from another model.

## Groq and the model's reasoning
The first real run (2026-12-04) failed on its second call with HTTP 400, `property
'reasoning_content' is unsupported`. `gpt-oss` returns its reasoning and ADK sends it back in
the chat history; Groq does not accept it. `make_model` now gives ADK a client that removes
that one field for Groq. Tested offline; not yet confirmed by a real call.

## Tool calls with the wrong shape
The second real run (2026-12-04) got past that, then failed with HTTP 400 `tool_use_failed`:
`gpt-oss` called `submit_report` with `cause` instead of `category`, and without `service` and
`explanation`. Groq checks tool arguments itself and refuses the whole request, so the call
never reaches the agent.

What happens now (`nightwatch/agents/format_errors.py`):
- The reason goes back to the model as that tool's error, with an example of the right shape,
  and it tries again. Every try counts against the cap of 10 model calls.
- The same applies when a provider lets a wrong shape through: our own check refuses it. A
  wrong field name is never accepted or silently dropped in `submit_report`.
- If the report's shape is never accepted, the status is `bad_report_format` and the scenario
  is scored as having no answer.
- LiteLLM no longer resends a refused request (HTTP 400) by itself. Rate limits are still
  retried.

Limits of this:
- A refused request reports no token usage, so its tokens are missing from the token count,
  the cost and the token cap. The call cap still holds.
- The model's own wrong arguments are not put back in the chat, only the reason.
- Tested against a fake Groq server on this machine, not yet by a real call.

## Rate limits (Groq free plan)
Groq's [rate limit page](https://console.groq.com/docs/rate-limits), read 2026-12-04, lists
for `openai/gpt-oss-120b`: 30 requests and 8,000 tokens a minute, 1,000 requests and 200,000
tokens a day. The first full run failed on the per-minute limit.

- On HTTP 429 NightWatch waits as long as Groq says (message or `retry-after`, the longer),
  plus 1 second, and sends the same request again. This is not a new model call.
- At most 180 seconds of such waiting per scenario; then the status is `rate_limited`, and the
  scenario is not scored.
- `NIGHTWATCH_TPM_BUDGET` paces requests beforehand. Sizes are estimated (4 characters a
  token). Pacing waits do not count towards the 180 seconds.
- All waiting is recorded apart from "time to report" and does not use up the time limit.
- `--pause-between 60` waits between scenarios. `--rerun-failed <folder>` runs only what was
  not scored, with the same provider and model, into a new folder.
- Only Groq is handled this way.

## Open question: can Bedrock cross-region profiles be used on this account?
The pending quota request is for **cross-region** tokens per minute for Nova Lite, which is
used through the `apac.amazon.nova-lite-v1:0` profile. It may not work even if approved.
AWS's page for this kind of account ([supported services for the new sign-up][new], read
2026-12-04) says: "Multi-Region or cross-Region features are not supported for any services."
It does not name Bedrock inference profiles, and no call has been tried.

If that rule covers them, only the in-region model (`amazon.nova-lite-v1:0`) can be used, and
its quotas are 0 and marked not adjustable. A Bedrock support case is being opened to ask.

[new]: https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html

## Checked on 2026-12-03
- `gemini-3.8-flash`: listed as stable, Vertex retirement "September 2, 2027 or later". Read
  from the docs pages only; no call has confirmed the name works.
- Price per million tokens (input / output): `gemini-3.8-flash` $0.75 / $3.75 until
  2026-12-31, then $1.50 / $7.50.
- LiteLLM 1.82.7 and 1.82.8 were compromised. Pinned `1.106.2`: the newest release Google ADK
  accepts (`<1.106.3`), with no vulnerabilities listed on PyPI.

## Not verified
- Vertex AI prices (the page could not be read). Costs use Gemini API prices.
- That a model finishes an investigation: both real runs so far (Groq, 2026-12-04) failed, as
  described above. The other providers have not been called at all.
- That Groq accepts the chat history after a refused call (it holds an empty stand-in call).
- That `roles/aiplatform.user` is the role ID behind "Agent Platform User".
