# Live demo: run it yourself (about 2 minutes)

The same loop (bad deploy, alarm, report, approved rollback) was run live once on 2026-12-06;
see the README's "Deployed on AWS" table. Do steps 10 to 17 of [the deploy guide](aws.md) first,
and one full practice run. Cost per run: about 60 requests, one published version and one real
model investigation.

## Setup (before you start presenting)
In `~/nightwatch`, with the email inbox open in a browser:
```bash
export AWS_PAGER="" AWS_REGION=ap-southeast-2 AWS_DEFAULT_REGION=ap-southeast-2
unset AWS_PROFILE
WORK=$(mktemp -d)
TRANSACTIONS_URL=$(aws lambda get-function-url-config --function-name transactions \
  --qualifier live --query FunctionUrl --output text); TRANSACTIONS_URL=${TRANSACTIONS_URL%/}
signed() ( eval "$(aws configure export-credentials --profile nightwatch-lab --format env)"
  curl -s -w "  [%{http_code}]\n" --aws-sigv4 "aws:amz:ap-southeast-2:lambda" \
    --user "$AWS_ACCESS_KEY_ID:$AWS_SECRET_ACCESS_KEY" -H "x-amz-security-token: $AWS_SESSION_TOKEN" "$@" )
ask() { signed -o /dev/null $TRANSACTIONS_URL/customers/cust-001/transactions; }
```
Paste the `deploy` function from [Changing a setting](aws.md#changing-a-setting-a-deploy-and-rolling-back).
Check the app is healthy and the alarm is quiet:
```bash
ask
aws cloudwatch describe-alarms --alarm-names transactions-errors --query 'MetricAlarms[].StateValue'
```

**Check what a rollback would go back to.** A rollback moves `live` to the version just below
it. If that version is a bad one from an earlier demo (for example `DB_TIMEOUT_MS=50`), the
rollback would land on another broken version. See which version is live:
```bash
aws lambda get-alias --function-name transactions --name live --query FunctionVersion
```
If the live version (or the one below it) is a bad one, first publish a healthy version, so the
bad deploy lands on top of a healthy one:
```bash
deploy transactions DB_TIMEOUT_MS=5000
ask                                       # [200]
```

## Talking points (if you present it live, e.g. in an interview)
| Step | What you show | Say |
|---|---|---|
| 1 | README diagram | "NightWatch is an on-call engineer for AI apps. I'll break a live app and walk away." |
| 2 | `ask` → `[200]` | "This is a transactions API on AWS Lambda, healthy." |
| 3 | the deploy command | "A bad deploy: the database timeout drops from 5 seconds to 50 milliseconds." |
| 4 | the traffic, errors | "Customers now see errors. I do nothing else." |
| 5 | alarm email | "A few minutes later, CloudWatch noticed." |
| 6 | report email | "Agents read logs, metrics and deploys with a role that cannot change the app. Plain code checked the claims." Point at cause, evidence, ruled out, flags. |
| 7 | approval command | "It cannot fix anything itself. I run this, read the exact change, and type yes." |
| 8 | `ask` → `[200]` | "Healthy again. Every number in the README is measured, and so are its limits." |

## The commands, in order
```bash
ask                                       # [200]
deploy transactions DB_TIMEOUT_MS=50
for i in $(seq 30); do ask; done          # mostly errors
```
Wait a few minutes for the alarm email, then the report email. Paste the command from the
report email. It looks like this, with the revision the report named:
```bash
AWS_PROFILE=nightwatch-remediator .venv/bin/python -m nightwatch.remediate transactions rollback --expect-revision transactions-00004
```
**Before you type `yes`:** read the change it prints. It must roll `transactions` back from the
bad version (the one with `DB_TIMEOUT_MS=50`) to the healthy version below it. If it names a
different service or a different target version, type anything else to cancel.

Type `yes`, then:
```bash
for i in $(seq 5); do ask; done           # all [200]
```

## If it goes wrong
Report what happened; do not stage a result. If the report is wrong or gives no command, roll
back without `--expect-revision` and count that run as a miss.
