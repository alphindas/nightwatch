# Demo video: 2 minutes

**Not yet recorded.** The same loop (bad deploy, alarm, report, approved rollback) was run live
once on 2026-12-06; see the README's "Deployed on AWS" table. Do steps 10 to 17 of [the deploy guide](aws.md) first, and
one full rehearsal. Cost per take: about 60 requests, one published version and one real model
investigation.

## Before recording (not on camera)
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

## The script
| Time | On screen | Say |
|---|---|---|
| 0:00 | README diagram | "NightWatch is an on-call engineer for AI apps. I'll break a live app and walk away." |
| 0:15 | `ask` → `[200]` | "This is a transactions API on AWS Lambda, healthy." |
| 0:25 | the deploy command | "A bad deploy: the database timeout drops from 5 seconds to 50 milliseconds." |
| 0:40 | the traffic, errors | "Customers now see errors. I do nothing else." |
| 0:55 | cut; alarm email | "A few minutes later, cut here: CloudWatch noticed." |
| 1:05 | report email | "Agents read logs, metrics and deploys with a read-only role. Plain code checked the claims." Point at cause, evidence, ruled out, flags. |
| 1:30 | approval command | "It cannot fix anything itself. I run this, read the exact change, and type yes." |
| 1:45 | `ask` → `[200]` | "Healthy again. Every number in the README is measured, and so are its limits." |

## The commands, in order
```bash
ask                                       # [200]
deploy transactions DB_TIMEOUT_MS=50
for i in $(seq 30); do ask; done          # mostly errors
```
Stop recording. Wait for the report email. Start again, show it, then paste the command from the
email. It looks like this, with the revision the report named:
```bash
AWS_PROFILE=nightwatch-remediator .venv/bin/python -m nightwatch.remediate transactions rollback --expect-revision transactions-00004
```
Type `yes`, then:
```bash
for i in $(seq 5); do ask; done           # all [200]
```

## If it goes wrong on camera
Report what happened; do not stage a result. If the report is wrong or gives no command, roll
back without `--expect-revision` and record that run as a miss.
