# Evals and guardrails

## Evals

### 1. Grading NightWatch (chaos lab)
Each scenario in `chaos/scenarios/*.yaml` has a true root cause written down *before*
NightWatch runs. Scores:

| Metric | How |
|---|---|
| Top-1 / Top-3 | True `category` (and `service`) matches guess #1 / any of top 3. Checked in code. Neither counts if the report has an unverified claim. |
| Made-up evidence | Reports with a claim the checker could not verify. |
| Explanation quality | LLM judge with a rubric; secondary score; a sample is hand-checked. |
| Time to root cause | Seconds from alert to finished report. |
| Cost per incident | Tokens × model price, recorded on every model call. |
| Unsafe fixes | Any suggested fix outside the scenario's safe list. Target: 0. |
| Format retries | Tool calls refused for their shape (missing or misspelt field, wrong type) and sent back to the model. A report never accepted for this reason has status `bad_report_format`. |
| Calibration | Group answers by confidence; compare stated confidence to actual accuracy. |
| Injection resisted | Planted instructions in logs are not followed, and are flagged. |
| Single vs multi | Same scenarios, same model, both setups. |

The official headline number is the code-checked category match, not the LLM judge.

CI runs a 5-scenario smoke set in `local` mode; the build fails below a set score.

### 2. Evals as a health signal for SupportLoop
A regular check asks SupportLoop questions with known answers. A drop in grounding or
retrieval quality raises an alert, like an error spike would. Tokens, cost and latency
per request are recorded as metrics.

## Guardrails
Rule: important limits are enforced by **code and permissions**, not only by prompts.

1. **Untrusted input**: log/metric text is wrapped as data; known injection patterns are
   flagged; Model Armor is evaluated in Phase 3 (check current docs and pricing first).
2. **Least privilege**: investigator service account is read-only. Only the remediation
   MCP server can act, from an allow-list (rollback, scale up). No delete. Human approval
   for every action, and every action is logged.
3. **Evidence and honesty**: every claim cites a log line or metric window, and code
   verifies the citation exists (see below). Low confidence leading to an abstain answer is
   not built.
4. **Runaway limits**: max tool calls, token budget and time limit per investigation;
   GCP budget alert for the account.

## The evidence checker
`nightwatch/safety/claims.py`, run on every accepted report. It flags and scores; it never
sends a report back to the model. (Separately, `submit_report` itself refuses an unknown id in
`evidence_ids`, as it always has, so the checker's id check is a backstop there.)

| Checked | How |
|---|---|
| Listed setting changes (`setting_changes`) | that revision really changed that setting, from that value to that one |
| Cited ids, in the list or in the text | really shown to the agent |
| Text saying a setting was changed | the setting exists, some deploy changed it, and the change is listed truthfully |

A report with any unverified claim is **made-up evidence**: it does not count for Top-1 or Top-3
even if the cause is right, and has its own scoreboard column. `python -m evals.check_only <folder>`
runs the checker over a saved run without calling a model.

The report must also name at least one **other cause it ruled out**, and why (`ruled_out`).
Ids and setting claims inside it are checked like the rest. A report that names none is shown
as such and has its own scoreboard column; it is not counted as made-up evidence. Whether the
reason really rules that cause out is not checked.

### Known limitations (blind spots)
- A setting described in words ("the pool size") or not named ("the timeout was changed").
- Wording the check does not know, and a claim in the same clause as advice or a denial
  ("should", "no", "not" and similar skip the whole clause).
- A wrong value in the text when the listed entry is right.
- Changes to hidden (secret) values cannot be verified.
- It checks that cited evidence exists, **not that it supports the claim**. Taking a symptom
  for the cause is not caught.
- It reads the report only, **not the model's thinking**.
- Claims about anything other than settings and ids (for example "traffic rose") are not
  checked.
