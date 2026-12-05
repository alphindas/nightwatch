# NightWatch build plan: 3 phases

> **Changed 2026-12-04: the cloud is now AWS**, because GCP billing could not be activated.
> Where this plan says GCP, read: Cloud Run -> Lambda, Cloud Logging and Monitoring ->
> CloudWatch, Pub/Sub -> SNS, Firestore -> DynamoDB, Secret Manager -> Parameter Store.
> The deploy steps are in [aws.md](aws.md). The GCP code is kept but not deployed.

> **2026-12-05:** v1 stops at the single agent with its checks. What is left is listed in the
> [README roadmap](../README.md#roadmap).

**Who does what**
- **Claude Code** writes all the code, tests, chaos scenarios, evals and docs.
- **Alphin** does every GCP deployment by hand, to learn it. Claude explains each step
  but does not run deploy commands.

**Which model**
- **Sonnet** (default): writing code, tests, scenarios, docs, small fixes.
- **Opus** (switch with `/model opus`, back with `/model sonnet`) only for:
  - designing the orchestrator and how agents talk to each other (A2A)
  - the safety and prompt-injection design, and a review of it
  - a bug that Sonnet has failed to fix after 2 tries
  - the final review before each checkpoint

**Key design decision: local-first.** Every agent reads logs and metrics through one small
interface with two backends:
- `local`: reads log and metric files written by the chaos lab. Free, fast, runs in CI.
- `gcp`: reads real Cloud Logging and Cloud Monitoring through the managed MCP servers.

*Simply put:* we can build and test the whole brain today on your laptop for almost no
cost. GCP is then just "plug it into the real cloud", which is the part you'll do by hand.

---

## Phase 1: foundation + single agent

**Claude builds** (Sonnet)
1. `services/transactions/`: small FastAPI banking "transactions" API (recent transactions,
   transfer status; fake data only) with chaos switches (slow, errors, bad config, memory
   leak), structured JSON logs, and a Dockerfile.
2. `services/supportloop/`: a thin wrapper that adds chaos switches and AI metrics
   (tokens, cost, latency, retrieval score) to SupportLoop, a banking support chatbot that
   calls `transactions` for account questions. Until SupportLoop is checked, use a small
   stand-in with the same interface.
3. `nightwatch/common/telemetry.py`: the logs/metrics/deploys interface, with `local` and
   `gcp` backends.
   - Must hide the chaos lab from the agents. Add a test that fails if `/admin/chaos` or
     `CHAOS_` ever reaches agent input.
4. `chaos/`: switch runner plus the first **10 scenarios** (YAML), each with its true root
   cause, expected evidence, and safe/unsafe fixes.
5. `nightwatch/agents/single_agent.py`: one ADK agent with Gemini. It investigates and
   writes a report (cause, evidence, confidence, fix).
   - Its tools may only read through `Telemetry`. Extend the leak test to the full text sent
     to the model, including the alert and prompt.
6. `evals/runner.py` + `evals/scoreboard.py`: run the scenarios and score them (top-1,
   top-3, time, cost, unsafe fixes).
7. Unit tests for all of the above.

**Alphin deploys** (Claude explains each command)
- Run `infra/01_setup_project.sh` (project, budget alert, APIs, read-only service account).
- Build the `transactions` image, push it to Artifact Registry, deploy it to Cloud Run as
  service `transactions`, **private** (`--no-allow-unauthenticated`), with runtime service
  account `transactions-runtime` and `ADMIN_TOKEN` from the secret
  `transactions-admin-token`.
- Create a log-based metric + an alert policy that sends to a Pub/Sub topic.

**CHECKPOINT 1:** you trigger a chaos switch on Cloud Run and see the alert land in
Pub/Sub; the single agent has a local scoreboard.

---

## Phase 2: multi-agent + AI features

**Claude builds**
1. *(Opus: design)* `nightwatch/orchestrator/`: gets the alert, starts the logs, metrics
   and "what changed?" agents **in parallel** over A2A, then a report writer combines them.
2. Confidence score on every conclusion; "not sure, here's what I checked" below the
   threshold. Calibration chart in the scoreboard.
3. AI-app health checks: hallucination/grounding check with known Q&A, cost spike,
   slow LLM, provider timeout, retrieval drop.
4. `nightwatch/memory/`: past incidents with vector search (Firestore in `gcp` mode, a
   local file in `local` mode).
5. Grow the chaos lab to **25–30 scenarios**.
6. Run single-agent vs multi-agent on the same scenarios with the same model. Report
   honestly.
7. Cheap model for sorting logs, strong model for final reasoning; cost per incident.

> **Before the real SupportLoop is plugged in:** choose NightWatch's model provider. It must
> not be Groq, which SupportLoop uses. Not decided yet: see [llm.md](llm.md).

**Alphin deploys**
- Deploy SupportLoop (or its stand-in) to Cloud Run, with the Groq key in Secret Manager.
  Give its service account `roles/run.invoker` on `transactions` and set
  `TRANSACTIONS_AUTH=id_token`.
- Create the Firestore database and the vector index.
- Deploy the orchestrator to Cloud Run; connect it to Pub/Sub with a push subscription.

**CHECKPOINT 2:** an alert automatically starts a multi-agent investigation in the
cloud; comparison table single vs multi.

---

## Phase 3: safety, UI, CI, polish

**Claude builds**
1. *(Opus: design + review)* `nightwatch/remediation_mcp/`: an MCP server with only
   `list_revisions`, `rollback_to_previous`, `scale_up`. Allow-list + human approval.
   No delete.
2. *(Opus: review)* Log-injection defenses: wrap untrusted text, flag injection
   patterns, planted-injection scenarios, evidence-citation checker.
3. Fix as a GitHub pull request through the GitHub MCP server, with evidence in the
   description.
4. `ui/`: "show your thinking" page: each agent's tool calls, findings, ruled-out
   hypotheses, approve/reject button.
5. `.github/workflows/`: lint, tests, eval smoke test (5 scenarios, local mode); build
   fails if the score drops.
6. README: architecture diagram, real results table, limitations; 1-minute demo script.

**Alphin deploys**
- Remediation service account (only allowed to change Cloud Run revisions and scaling).
- Workload Identity Federation so GitHub Actions can deploy without JSON keys.
- Deploy the remediation server and the UI; run the full eval in `gcp` mode; record
  the demo GIF.

**CHECKPOINT 3:** end-to-end demo: break → alert → investigate → approve fix → recovered
→ report + PR. Final scoreboard in the README.

---

## Honest note on "today"
All the **code** can be written today. The **real scoreboard numbers** need two things
that take extra time: your GCP deploys, and actual eval runs (each scenario run costs
some Gemini tokens and minutes). Local-mode numbers can come today; cloud numbers
come once your deploys are done. The README only shows numbers that were actually measured.
