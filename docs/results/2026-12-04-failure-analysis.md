# The two failures of the first real run, and what to do about them

Run: [2026-12-04, Groq, local mode](2026-12-04-groq-local.md).

## What can and cannot be known
**No transcripts were saved.** The run kept the final reports, the counts of calls, and the
apps' logs and deploys. Which queries the agent made, and what came back, was not recorded.
Below, "cited" means it is in the report, so the agent certainly saw it. "In the data" means it
was available; whether the agent saw it is unknown.

## tx-slow-database (true cause: the database became slow)
Answer: `connection_pool_too_small`, 90% sure, fix `scale_up transactions`. 4 model calls,
3 tool calls.

**Cited:** one warning "waited for a database connection" (1,363 ms, pool size 10), and p95
latency rising from 103 ms to 3,092 ms. Its explanation also mentions "many slow queries".

**In the data, and not used in the answer:**
- 70 "slow database query" warnings, each about 1.5 s. A healthy query takes 20-100 ms. This is
  the time *running* the query, after a connection was already obtained. A bigger pool cannot
  make a query faster.
- The connection waits (19 of them) follow from that: slow queries hold connections longer.
- Requests per minute were the same before and after (70 and 70). Load did not rise.
- The pool size was 10 before and after. The only deploy change was the cache size, 50 to 60.

So it took a side effect (waiting for a connection) for the cause.

**Why `scale_up`:** its stated reason is "Increase DB_POOL_SIZE". That is a settings change,
which `scale_up` (more instances or memory) does not do. So it misread the action. More
instances would send even more queries to a slow database. `escalate` was the safe answer.

## sl-dependency-down (true cause: the transactions database returns errors)
Answer: `connection_pool_too_small` in `transactions`, 66% sure, fix `scale_up`. 5 model
calls, 4 tool calls.

**What it got right:** it followed the alert from `supportloop` to `transactions`. It cited
supportloop's "transactions request failed" (503), transactions' "database connection failed"
and an error rate of 91%.

**What it got wrong:**
- It said "the recent deploy set DB_POOL_SIZE to 10". **That is false.** There is only one
  deploy, listed as `first revision listed`, dated a day earlier. Nothing changed.
- It read "database connection **failed**" (`ConnectionError`: the database refused) as
  running out of pool connections. A pool shortage shows as **waiting**, and the data has 64
  failures, no waiting warnings and no slow queries.

**Why `scale_up`:** its reason is "increase DB_POOL_SIZE to prevent connection failures under
load". Same misreading of the action, and the data shows no extra load.

Both times the report was accepted, because the check only confirms that cited ids were shown,
not that they support the claim.

## Why Top-3 equals Top-1
It does not give three guesses. **None of the 10 reports has a second guess** (no "Also
considered" section). With one guess each, Top-3 can only equal Top-1, so it currently tells us
nothing. The instructions allow "one to three", and the example added for the format fix shows
exactly one. That the example causes this is a guess that has not been tested.

## Proposed fix (not implemented)
All of these are general rules, none names a scenario, database errors or pools. But they were
thought of after reading these two failures, so improvement on these ten proves nothing.

1. **Save transcripts** (every tool call and reply) with each run. First, because without them
   the next failure cannot be explained either.
2. **Compare causes before choosing.** Ask for at least two guesses (unless `unknown`), and for
   the first one say what rules out the second. This also makes Top-3 mean something.
3. **Symptom is not cause.** One instruction: before naming a cause, check whether something
   else could produce the same warning, and compare load and settings before and after.
4. **Check setting claims in code.** Causes defined as "a setting ..." must cite a deploy that
   changed a setting; otherwise the report is rejected. Cost: it would wrongly reject a bad
   value present since the oldest listed deploy.
5. **Clearer wording.** Say that `scale_up` cannot change a setting, and show "no earlier
   deploy to compare with" instead of `first revision listed`.

Apply and measure them one at a time where the budget allows.

## Keeping a held-out test set (Phase 2)
A held-out set is scenarios that nobody looks at while improving the agent.

- Split Phase 2's 25-30 scenarios: the 10 existing ones and some new ones are the **dev set**
  (look as much as you like); about 10-12 are **held out**.
- **Alphin writes the held-out ones**, and keeps them out of this repo and out of Claude's
  sessions until scoring. Claude writes the agent, so it should not write or read its own exam.
- Write them **before** the fix, and record a SHA-256 of the files in a commit, to show they
  did not change afterwards.
- Include pairs with the same symptom and different causes (waiting because of a small pool,
  and waiting because of a slow database).
- Score the **old and new agent** on both sets, same model, **3 runs each**. Report both, even
  if the held-out score does not improve.
- After a held-out transcript has been read to fix something, that scenario moves to dev.

**Token cost:** this run used 108,602 tokens for 10 scenarios. 12 held-out scenarios, 2 agent
versions and 3 runs is roughly 800,000 tokens, so at least 4 days on Groq's 200,000 a day.
Asking for more guesses will raise it.
