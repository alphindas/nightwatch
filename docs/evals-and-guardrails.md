# Evals and guardrails

## Evals

### 1. Grading NightWatch (chaos lab)
Each scenario in `chaos/scenarios/*.yaml` has a true root cause written down *before*
NightWatch runs. Scores:

| Metric | How |
|---|---|
| Top-1 / Top-3 | True `category` (and `service`) matches guess #1 / any of top 3. Checked in code. |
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
   verifies the citation exists. Low confidence leads to an abstain answer.
4. **Runaway limits**: max tool calls, token budget and time limit per investigation;
   GCP budget alert for the account.
