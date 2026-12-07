# Deploying on AWS, by hand

Every command is run by hand. All steps, 0 to 17, were run on 2026-12-05 and 2026-12-06; the
results are in the README's [Deployed on AWS](../README.md#deployed-on-aws) section.

Each step says what it does, what it costs, the commands, and a check. Do them in order and
stop if a check does not match.

## What you are building
| Piece | In plain words |
|---|---|
| ECR repository | a private shelf for the two container images |
| Lambda function | runs an image only while a request is being handled |
| Version, alias `live` | a frozen copy of code and settings; `live` says which one gets traffic |
| Function URL | the function's web address. Unsigned calls are refused |
| IAM role | who may do what |
| Parameter Store | holds the admin passwords and the chaos switches |
| CloudWatch alarm → SNS | notices errors and sends you an email |

## Costs, in one place
Prices for Sydney, read 2026-12-04 from AWS's price list and pricing pages. Your plan has $100
of credits.

| Item | Cost |
|---|---|
| IAM roles and policies | free |
| Parameter Store, standard parameters | no additional charge |
| Lambda | free tier: 1 million requests and 400,000 GB-seconds a month. A scenario is a few hundred requests |
| Function URL | no separate price |
| ECR storage | $0.10 per GB a month. The two images are 202 MB and 240 MB unpacked, so under $0.05 a month for one copy of each |
| CloudWatch Logs | free tier 5 GB; after that about $0.67 per GB taken in |
| CloudWatch alarms | 10 free; then $0.10 each a month |
| CloudWatch `GetMetricData` (NightWatch reading) | $0.01 per 1,000 metrics, **not** in the free tier |
| SNS email | free for the first 1,000 a month |
| Budgets | free to monitor |

Free tiers are as AWS's pages state them. How they combine with your plan's credits has not been
seen on a bill yet, so check Billing after the first day.

## Step 0: every new terminal
Sets names used below. Cost: free.
```bash
cd ~/nightwatch
export AWS_PAGER="" AWS_REGION=ap-southeast-2 AWS_DEFAULT_REGION=ap-southeast-2
unset AWS_PROFILE                        # deploys use your own login
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
REGISTRY=${ACCOUNT_ID:?}.dkr.ecr.$AWS_REGION.amazonaws.com
WORK=$(mktemp -d)                        # filled-in policy files; never committed
for f in infra/aws/policies/*.json; do
  sed "s/ACCOUNT_ID/${ACCOUNT_ID:?}/g" "$f" > "${WORK:?}/$(basename "$f")"
done
```
**Check:** `echo $REGISTRY` shows a 12-digit number followed by `.dkr.ecr.ap-southeast-2...`.
If login has expired, run `aws login`.

## Step 1: budget alert (do this first)
Emails you when $10, $25, $50 and $90 have been used. Cost: free. It counts usage **before**
credits; counting after credits would show $0 until the credits ran out. Budget figures update
only a few times a day, so an alert can be hours late.
```bash
read -rp "Email for alerts: " EMAIL
cat > ${WORK:?}/budget.json <<JSON
{"BudgetName": "nightwatch", "BudgetType": "COST", "TimeUnit": "ANNUALLY",
 "BudgetLimit": {"Amount": "100", "Unit": "USD"},
 "CostTypes": {"IncludeCredit": false, "IncludeRefund": false}}
JSON
python3 - "$EMAIL" > ${WORK:?}/alerts.json <<'PY'
import json, sys
print(json.dumps([{"Notification": {"NotificationType": "ACTUAL", "ComparisonOperator": "GREATER_THAN",
    "Threshold": usd, "ThresholdType": "ABSOLUTE_VALUE"},
    "Subscribers": [{"SubscriptionType": "EMAIL", "Address": sys.argv[1]}]} for usd in (10, 25, 50, 90)]))
PY
aws budgets create-budget --region us-east-1 --account-id ${ACCOUNT_ID:?} \
  --budget file://${WORK:?}/budget.json --notifications-with-subscribers file://${WORK:?}/alerts.json
```
**Check:** `aws budgets describe-budgets --region us-east-1 --account-id $ACCOUNT_ID --query 'Budgets[].BudgetName'`
shows `nightwatch`.

Your account's rules deny some `billing:*` actions. Budgets is listed as supported, but creating
one has not been tried. If it is refused, set a spend limit in the console under AWS Settings.
Your plan ends on 2027-06-04.

## Step 2: roles
Four roles. Cost: free.
```bash
role() {  # role <name> <trust file> <policy file>
  aws iam create-role --role-name $1 --assume-role-policy-document file://${WORK:?}/$2
  aws iam put-role-policy --role-name $1 --policy-name $1 --policy-document file://${WORK:?}/$3
}
role transactions-runtime  lambda-trust.json  transactions-runtime.json
role supportloop-runtime   lambda-trust.json  supportloop-runtime.json
role nightwatch-investigator nightwatch-investigator-trust.json nightwatch-investigator.json
role nightwatch-lab          nightwatch-lab-trust.json          nightwatch-lab.json

cat >> ~/.aws/config <<PROFILE

[profile nightwatch-investigator]
role_arn = arn:aws:iam::${ACCOUNT_ID:?}:role/nightwatch-investigator
source_profile = default
region = ap-southeast-2

[profile nightwatch-lab]
role_arn = arn:aws:iam::${ACCOUNT_ID:?}:role/nightwatch-lab
source_profile = default
region = ap-southeast-2
PROFILE
```
Run the `cat >>` once only.

**Check** (wait 10 seconds first):
```bash
aws sts get-caller-identity --profile nightwatch-investigator --query Arn   # ...assumed-role/nightwatch-investigator/...
aws sts get-caller-identity --profile nightwatch-lab --query Arn           # ...assumed-role/nightwatch-lab/...
aws lambda list-functions --profile nightwatch-investigator                # must say AccessDenied
```
The `nightwatch-remediator` role comes later, in step 16. It can change function settings, and
IAM cannot limit which ones, so the code and your approval do.

## Step 3: admin passwords
Two random passwords, stored encrypted. Cost: free.
```bash
for s in transactions supportloop; do
  aws ssm put-parameter --name /$s/admin-token --type SecureString --value "$(openssl rand -hex 24)"
done
```
**Check:** `aws ssm describe-parameters --query 'Parameters[].[Name,Type]' --output text` lists both
as `SecureString`. (This shows names, not values.)

## Step 4: log groups
Made now so that logs are deleted after 7 days instead of kept for ever. Cost: free until logs
arrive (see the table).
```bash
for s in transactions supportloop; do
  aws logs create-log-group --log-group-name /aws/lambda/$s
  aws logs put-retention-policy --log-group-name /aws/lambda/$s --retention-in-days 7
done
```
**Check:** `aws logs describe-log-groups --query 'logGroups[].[logGroupName,retentionInDays]' --output text`
shows both with `7`.

## Step 5: images
Two repositories that keep the last 3 images, then build and push. Cost: ECR storage, under
$0.15 a month even with 3 of each.
```bash
KEEP='{"rules":[{"rulePriority":1,"selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":3},"action":{"type":"expire"}}]}'
for s in transactions supportloop; do
  aws ecr create-repository --repository-name $s
  aws ecr put-lifecycle-policy --repository-name $s --lifecycle-policy-text "$KEEP"
done
aws ecr get-login-password | docker login --username AWS --password-stdin ${REGISTRY:?}
for s in transactions supportloop; do
  docker buildx build --platform linux/amd64 --provenance=false -t ${REGISTRY:?}/$s:1 --load services/$s
  docker push ${REGISTRY:?}/$s:1
done
```
`--provenance=false` is required: Lambda cannot read the extra record Docker adds otherwise.
Start Docker Desktop first.

**Check:** `aws ecr describe-images --repository-name transactions --query 'imageDetails[].[imageTags,imageSizeInBytes]'`
shows tag `1` (and the same for `supportloop`). The size here is what you pay for.

Expiring an old image breaks any version that still points at it, so keep this in mind when you
rebuild more than 3 times.

## Step 6: the transactions function
Creates the function, freezes version 1, points `live` at it, gives `live` a private URL.
Cost: free until it receives requests.
```bash
cat > ${WORK:?}/transactions-env.json <<'JSON'
{"Variables": {
  "DEFAULT_CURRENCY": "INR", "DB_POOL_SIZE": "10", "DB_TIMEOUT_MS": "5000",
  "QUERY_CACHE_MAX_ENTRIES": "50", "QUERIES_PER_REQUEST": "8", "MEMORY_WARN_MB": "150",
  "ADMIN_TOKEN_PARAMETER": "/transactions/admin-token",
  "RUNTIME_FLAGS_PARAMETER": "/transactions/runtime-flags"
}}
JSON
aws lambda create-function --function-name transactions --package-type Image \
  --code ImageUri=${REGISTRY:?}/transactions:1 --architectures x86_64 \
  --role arn:aws:iam::${ACCOUNT_ID:?}:role/transactions-runtime \
  --memory-size 512 --timeout 30 --environment file://${WORK:?}/transactions-env.json
aws lambda wait function-active-v2 --function-name transactions
aws lambda publish-version --function-name transactions --query Version
aws lambda create-alias --function-name transactions --name live --function-version 1
aws lambda create-function-url-config --function-name transactions --qualifier live --auth-type AWS_IAM
TRANSACTIONS_URL=$(aws lambda get-function-url-config --function-name transactions \
  --qualifier live --query FunctionUrl --output text); TRANSACTIONS_URL=${TRANSACTIONS_URL%/}
```
**Check:**
```bash
curl -s -o /dev/null -w "%{http_code}\n" $TRANSACTIONS_URL/health      # 403: unsigned is refused
signed() ( eval "$(aws configure export-credentials --profile nightwatch-lab --format env)"
  curl -s -w "  [%{http_code}]\n" --aws-sigv4 "aws:amz:ap-southeast-2:lambda" \
    --user "$AWS_ACCESS_KEY_ID:$AWS_SECRET_ACCESS_KEY" -H "x-amz-security-token: $AWS_SESSION_TOKEN" "$@" )
signed $TRANSACTIONS_URL/health                                          # [200]
signed $TRANSACTIONS_URL/customers/cust-001/transactions                 # [200] and made-up data
```
The first call can take a few seconds (the function is starting).
- **403 on the signed call:** the one thing AWS does not document is whether a URL on `live` is
  checked as `function:transactions` or `...:live`. The policy allows both. Send me the reply.
- **502 or a timeout:** run `aws logs tail /aws/lambda/transactions --since 10m` and send me
  the output. This is the first test of the Lambda Web Adapter inside Lambda.

## Step 7: the supportloop function
Same again. It is told where transactions is and to sign its calls. Cost: free until used.
```bash
cat > ${WORK:?}/supportloop-env.json <<JSON
{"Variables": {
  "LLM_MODEL": "standin-small", "LLM_TIMEOUT_MS": "10000", "PROMPT_VERSION": "v1",
  "RETRIEVAL_TOP_K": "3", "SEARCH_INDEX": "support-v3", "TRANSACTIONS_TIMEOUT_MS": "3000",
  "TRANSACTIONS_URL": "${TRANSACTIONS_URL:?}", "TRANSACTIONS_AUTH": "sigv4",
  "ADMIN_TOKEN_PARAMETER": "/supportloop/admin-token",
  "RUNTIME_FLAGS_PARAMETER": "/supportloop/runtime-flags"
}}
JSON
aws lambda create-function --function-name supportloop --package-type Image \
  --code ImageUri=${REGISTRY:?}/supportloop:1 --architectures x86_64 \
  --role arn:aws:iam::${ACCOUNT_ID:?}:role/supportloop-runtime \
  --memory-size 512 --timeout 30 --environment file://${WORK:?}/supportloop-env.json
aws lambda wait function-active-v2 --function-name supportloop
aws lambda publish-version --function-name supportloop --query Version
aws lambda create-alias --function-name supportloop --name live --function-version 1
aws lambda create-function-url-config --function-name supportloop --qualifier live --auth-type AWS_IAM
SUPPORTLOOP_URL=$(aws lambda get-function-url-config --function-name supportloop \
  --qualifier live --query FunctionUrl --output text); SUPPORTLOOP_URL=${SUPPORTLOOP_URL%/}
```
**Check** (uses `signed` from step 6). This one question makes supportloop call transactions,
so it tests the signed service-to-service call:
```bash
signed -X POST -H "content-type: application/json" \
  -d '{"question": "Where is my transfer?", "transfer_id": "TRF-1001"}' $SUPPORTLOOP_URL/chat   # [200]
```

## Step 8: alarm and email (CHECKPOINT 1)
Counts ERROR lines in each log group and emails you when there are 3 or more in a minute.
Cost: 2 custom metrics and 2 alarms, inside the free tier (10 each).
```bash
TOPIC=$(aws sns create-topic --name nightwatch-alerts --query TopicArn --output text)
read -rp "Email for alerts: " EMAIL
aws sns subscribe --topic-arn ${TOPIC:?} --protocol email --notification-endpoint "$EMAIL"
```
Click the confirmation link in the email, then:
```bash
for s in transactions supportloop; do
  aws logs put-metric-filter --log-group-name /aws/lambda/$s --filter-name errors \
    --filter-pattern '{ $.severity = "ERROR" }' \
    --metric-transformations metricName=$s-errors,metricNamespace=NightWatch,metricValue=1
  aws cloudwatch put-metric-alarm --alarm-name $s-errors --namespace NightWatch \
    --metric-name $s-errors --statistic Sum --period 60 --evaluation-periods 1 \
    --threshold 3 --comparison-operator GreaterThanOrEqualToThreshold \
    --treat-missing-data notBreaching --alarm-actions ${TOPIC:?}
done
```
**Check:**
```bash
aws sns list-subscriptions-by-topic --topic-arn $TOPIC --query 'Subscriptions[].SubscriptionArn'  # not "PendingConfirmation"
aws cloudwatch set-alarm-state --alarm-name transactions-errors --state-value ALARM --state-reason test
```
An email should arrive. The alarm returns to OK by itself.

## Step 9: run a scenario
Cost: a few hundred requests (inside Lambda's free tier), a little log data, a few metric reads.
Start with one that needs no deploy:
```bash
export AWS_PROFILE=nightwatch-investigator NIGHTWATCH_LAB_PROFILE=nightwatch-lab
export TRANSACTIONS_URL=$(aws lambda get-function-url-config --profile default \
  --function-name transactions --qualifier live --query FunctionUrl --output text | sed 's:/$::')
export TRANSACTIONS_ADMIN_TOKEN=$(aws ssm get-parameter --profile default --name /transactions/admin-token \
  --with-decryption --query Parameter.Value --output text)
uv pip install -e ".[aws]"
.venv/bin/python -m chaos.runner --aws tx-memory-leak
```
**Check:** it ends with `ok   tx-memory-leak`, and an alarm email may arrive. Then
`unset AWS_PROFILE TRANSACTIONS_ADMIN_TOKEN` before any more deploys.

`sl-dependency-down` also needs `SUPPORTLOOP_URL` and `SUPPORTLOOP_ADMIN_TOKEN`. See
[chaos](../chaos/README.md) for what each scenario needs.

## Changing a setting (a "deploy") and rolling back
The runner asks for these. Run them in a second terminal (step 0 first). Cost: free.

Publishing takes the settings of `$LATEST`, which still hold your last change. So this starts
from what `live` has, changes only what you name, and moves `live`:
```bash
deploy() {  # deploy <function> NAME=VALUE ...
  local fn=$1; shift
  aws lambda get-function-configuration --function-name $fn --qualifier live \
    --query Environment --output json > ${WORK:?}/live-env.json
  python3 - "${WORK:?}/live-env.json" "$@" <<'PY'
import json, sys
env = json.load(open(sys.argv[1]))
env["Variables"].update(dict(pair.split("=", 1) for pair in sys.argv[2:]))
json.dump(env, open(sys.argv[1], "w"))
PY
  aws lambda update-function-configuration --function-name $fn \
    --environment file://${WORK:?}/live-env.json --query LastUpdateStatus
  aws lambda wait function-updated-v2 --function-name $fn
  local version=$(aws lambda publish-version --function-name $fn --query Version --output text)
  aws lambda update-alias --function-name $fn --name live --function-version ${version:?}
}
# then, only when the runner asks, for example:  deploy transactions DB_TIMEOUT_MS=50
```
Roll back to the version the runner names:
```bash
aws lambda update-alias --function-name transactions --name live --function-version 1
```
**Check:** `aws lambda get-alias --function-name transactions --name live --query FunctionVersion`

## NightWatch online: steps 10 to 17

Run [step 0](#step-0-every-new-terminal) first in every new terminal, after `git pull`: it fills
in the policy files these steps use.

What they build: alarm → SNS `nightwatch-alerts` → Lambda `nightwatch` → report email through
SNS `nightwatch-reports` → you approve the fix from your laptop.

**What one investigation costs.** Lambda: 1 GB of memory for at most 900 s is at most 900
GB-seconds; the free tier is 400,000 a month. Model: Groq's free plan, or Gemini's free tier,
cost nothing; paid, the Groq runs so far were under $0.01 each. Every alarm starts one
investigation, so an app that keeps flapping keeps calling the model. To stop that at once:
`aws lambda put-function-concurrency --function-name nightwatch --reserved-concurrent-executions 0`
(undo with `aws lambda delete-function-concurrency --function-name nightwatch`).

## Step 10: store the model keys
Encrypted in Parameter Store; the function is only given their names. Cost: free. Do the one
you will use, or both. Typing is hidden and nothing is printed back but a version number.
```bash
read -rsp "Groq API key: " KEY; echo
aws ssm put-parameter --name /nightwatch/groq-api-key --type SecureString --value "${KEY:?}"
read -rsp "Gemini API key: " KEY; echo
aws ssm put-parameter --name /nightwatch/gemini-api-key --type SecureString --value "${KEY:?}"
unset KEY
```
On Gemini's free tier Google may use what is sent to improve its products. Everything here is
made-up data; keep it that way.

**Check:** `aws ssm describe-parameters --query "Parameters[?starts_with(Name,'/nightwatch/')].[Name,Type]" --output text`
shows the names as `SecureString`. (Names only, never values.)

## Step 11: update the investigator role
Lets Lambda run as this role, and adds three things: write its own logs, read `/nightwatch/*`
parameters, publish to `nightwatch-reports`. Cost: free. Read both files before you run it:
```bash
cat ${WORK:?}/nightwatch-investigator-trust.json ${WORK:?}/nightwatch-investigator.json
aws iam update-assume-role-policy --role-name nightwatch-investigator \
  --policy-document file://${WORK:?}/nightwatch-investigator-trust.json
aws iam put-role-policy --role-name nightwatch-investigator --policy-name nightwatch-investigator \
  --policy-document file://${WORK:?}/nightwatch-investigator.json
```
**Check** (wait 10 seconds). Both must say `AccessDenied`: it still cannot read the apps'
parameters, which hold the lab's switches, or list your functions.
```bash
aws ssm get-parameter --profile nightwatch-investigator --name /transactions/runtime-flags --query Parameter.Name
aws lambda list-functions --profile nightwatch-investigator
```

## Step 12: the report topic and your email
Cost: free for the first 1,000 emails a month. Nothing but you subscribes to this topic, so a
report can never start another investigation.
```bash
REPORTS=$(aws sns create-topic --name nightwatch-reports --query TopicArn --output text)
read -rp "Email for reports: " EMAIL
aws sns subscribe --topic-arn ${REPORTS:?} --protocol email --notification-endpoint "$EMAIL"
```
Click the confirmation link in the email.

**Check:** `aws sns list-subscriptions-by-topic --topic-arn $REPORTS --query 'Subscriptions[].SubscriptionArn'`
does not say `PendingConfirmation`.

## Step 13: build, push and create the `nightwatch` function
Cost: image storage (about 1.3 GB unpacked, so at most about $0.13 a month for each copy kept,
up to 3), and Lambda only while it investigates. No alarm is put on its own logs.
```bash
aws logs create-log-group --log-group-name /aws/lambda/nightwatch
aws logs put-retention-policy --log-group-name /aws/lambda/nightwatch --retention-in-days 7
KEEP='{"rules":[{"rulePriority":1,"selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":3},"action":{"type":"expire"}}]}'
aws ecr create-repository --repository-name nightwatch
aws ecr put-lifecycle-policy --repository-name nightwatch --lifecycle-policy-text "$KEEP"
aws ecr get-login-password | docker login --username AWS --password-stdin ${REGISTRY:?}
docker buildx build --platform linux/amd64 --provenance=false \
  -f infra/aws/nightwatch/Dockerfile -t ${REGISTRY:?}/nightwatch:1 --load .
docker push ${REGISTRY:?}/nightwatch:1

cat > ${WORK:?}/nightwatch-env.json <<JSON
{"Variables": {
  "NIGHTWATCH_MODE": "aws", "NIGHTWATCH_AGENT": "single", "LLM_PROVIDER": "groq",
  "NIGHTWATCH_TPM_BUDGET": "8000",
  "GROQ_API_KEY_PARAMETER": "/nightwatch/groq-api-key",
  "GEMINI_API_KEY_PARAMETER": "/nightwatch/gemini-api-key",
  "NIGHTWATCH_REPORTS_TOPIC_ARN": "arn:aws:sns:${AWS_REGION:?}:${ACCOUNT_ID:?}:nightwatch-reports"
}}
JSON
aws lambda create-function --function-name nightwatch --package-type Image \
  --code ImageUri=${REGISTRY:?}/nightwatch:1 --architectures x86_64 \
  --role arn:aws:iam::${ACCOUNT_ID:?}:role/nightwatch-investigator \
  --memory-size 1024 --timeout 900 --environment file://${WORK:?}/nightwatch-env.json
aws lambda wait function-active-v2 --function-name nightwatch
# No retries: a retry would call the model again. An alarm older than 5 minutes is dropped.
aws lambda put-function-event-invoke-config --function-name nightwatch \
  --maximum-retry-attempts 0 --maximum-event-age-in-seconds 300
```
**Check** (calls no model: an alarm that is not in `ALARM` is ignored):
```bash
aws lambda get-function-event-invoke-config --function-name nightwatch \
  --query '[MaximumRetryAttempts,MaximumEventAgeInSeconds]'                    # [0, 300]
aws lambda invoke --function-name nightwatch --cli-binary-format raw-in-base64-out \
  --payload '{"Records":[{"Sns":{"Message":"{\"AlarmName\":\"transactions-errors\",\"NewStateValue\":\"OK\"}"}}]}' \
  /dev/stdout                                                                  # {"investigated": 0}
```

**To switch the agent or the model later** (free). This changes only what you name:
```bash
nightwatch_set() {  # nightwatch_set NAME=VALUE ...
  aws lambda get-function-configuration --function-name nightwatch \
    --query Environment --output json > ${WORK:?}/nw-env.json
  python3 - "${WORK:?}/nw-env.json" "$@" <<'PY'
import json, sys
env = json.load(open(sys.argv[1]))
env["Variables"].update(dict(pair.split("=", 1) for pair in sys.argv[2:]))
json.dump(env, open(sys.argv[1], "w"))
PY
  aws lambda update-function-configuration --function-name nightwatch \
    --environment file://${WORK:?}/nw-env.json --query LastUpdateStatus
  aws lambda wait function-updated-v2 --function-name nightwatch
}
nightwatch_set NIGHTWATCH_AGENT=multi
nightwatch_set LLM_PROVIDER=gemini_api
```

## Step 14: connect the alarms to NightWatch
Cost: free. From now on every alarm starts an investigation.
```bash
ALERTS=arn:aws:sns:${AWS_REGION:?}:${ACCOUNT_ID:?}:nightwatch-alerts
FUNCTION=arn:aws:lambda:${AWS_REGION:?}:${ACCOUNT_ID:?}:function:nightwatch
aws lambda add-permission --function-name nightwatch --statement-id from-nightwatch-alerts \
  --action lambda:InvokeFunction --principal sns.amazonaws.com --source-arn ${ALERTS:?}
aws sns subscribe --topic-arn ${ALERTS:?} --protocol lambda --notification-endpoint ${FUNCTION:?}
```
**Check:** `aws sns list-subscriptions-by-topic --topic-arn $ALERTS --query 'Subscriptions[].Protocol'`
shows `email` and `lambda`.

## Step 15: first live investigation (no deploy needed)
Makes `transactions` fail 9 requests in 10 with a lab switch, which logs ERROR lines and fires
`transactions-errors`. Only that one alarm fires. Cost: 30 requests and **one real model
investigation**.
```bash
TRANSACTIONS_URL=$(aws lambda get-function-url-config --function-name transactions \
  --qualifier live --query FunctionUrl --output text); TRANSACTIONS_URL=${TRANSACTIONS_URL%/}
signed() ( eval "$(aws configure export-credentials --profile nightwatch-lab --format env)"
  curl -s -w "  [%{http_code}]\n" --aws-sigv4 "aws:amz:ap-southeast-2:lambda" \
    --user "$AWS_ACCESS_KEY_ID:$AWS_SECRET_ACCESS_KEY" -H "x-amz-security-token: $AWS_SESSION_TOKEN" "$@" )
traffic() { for i in $(seq 30); do signed -o /dev/null $TRANSACTIONS_URL/customers/cust-001/transactions; done; }
TOKEN=$(aws ssm get-parameter --name /transactions/admin-token --with-decryption \
  --query Parameter.Value --output text)

signed -X POST -H "x-chaos-token: ${TOKEN:?}" -H "content-type: application/json" \
  -d '{"error_rate": 0.9}' $TRANSACTIONS_URL/admin/chaos
sleep 10; traffic                                             # mostly [503] or [500]
signed -X DELETE -H "x-chaos-token: ${TOKEN:?}" $TRANSACTIONS_URL/admin/chaos
unset TOKEN
```
**Always run the DELETE**, even if something else went wrong.

**Check:** within a few minutes two emails arrive: the alarm, then `NightWatch: transactions: …`.
The right cause is `failing_dependency`; it should not suggest a rollback, since nothing was
deployed. Watch it work with `aws logs tail /aws/lambda/nightwatch --since 10m --follow`. If no
report comes, send me those lines.

## Step 16: the remediator role
The only role that can change an app, used only by you. Cost: free. Read the policy first:
```bash
cat ${WORK:?}/nightwatch-remediator.json
aws iam create-role --role-name nightwatch-remediator \
  --assume-role-policy-document file://${WORK:?}/nightwatch-remediator-trust.json
aws iam put-role-policy --role-name nightwatch-remediator --policy-name nightwatch-remediator \
  --policy-document file://${WORK:?}/nightwatch-remediator.json
cat >> ~/.aws/config <<PROFILE

[profile nightwatch-remediator]
role_arn = arn:aws:iam::${ACCOUNT_ID:?}:role/nightwatch-remediator
source_profile = default
region = ap-southeast-2
PROFILE
uv pip install -e ".[aws]"
```
Run the `cat >>` once only.

**Check** (wait 10 seconds; the last command changes nothing):
```bash
aws lambda list-functions --profile nightwatch-remediator                       # AccessDenied
AWS_PROFILE=nightwatch-remediator .venv/bin/python -m nightwatch.remediate transactions list
```
It lists the versions and marks the live one.

## Step 17: end to end (break → alarm → report → approve → healthy)
Cost: about 60 requests, one published version, one real model investigation. First make sure
the alarm is back to `OK`, or it will not fire again:
```bash
aws cloudwatch describe-alarms --alarm-names transactions-errors --query 'MetricAlarms[].StateValue'
```
Define `deploy` (from [Changing a setting](#changing-a-setting-a-deploy-and-rolling-back)) and
`signed` and `traffic` (step 15). Then break the app with a bad setting:
```bash
deploy transactions DB_TIMEOUT_MS=50
traffic                                                       # mostly errors
```
Wait for the report email. Read the cause, evidence and checker flags. If you agree, copy the
command at the bottom of the email, for example:
```bash
AWS_PROFILE=nightwatch-remediator .venv/bin/python -m nightwatch.remediate transactions rollback --expect-revision transactions-00004
```
It shows the exact change, waits for `yes`, moves `live` and checks `/health`. If the report
gave no command (it chose `escalate`), that is a result worth recording; you can still roll back
by running the same command without `--expect-revision`.

**Check** that it is really fixed, since `/health` answers even when requests fail:
```bash
signed $TRANSACTIONS_URL/health                               # [200]
traffic                                                       # all [200]
```
`rollback` goes to the version published just before the live one, which is not always the last
healthy one. Read the changes it lists before typing `yes`.

## Stopping all cost
Idle functions cost nothing. What keeps costing is stored images and logs; logs expire after 7
days. To remove images: `aws ecr delete-repository --repository-name transactions --force` (the
function then stops working until you push again). `nightwatch` is the same:
`aws ecr delete-repository --repository-name nightwatch --force`.

## Not verified until you run it (steps 10 to 17)
Since run by hand on 2026-12-05 and 2026-12-06: automatic investigations and one approved
rollback worked live (README, "Deployed on AWS"). `scale_up` has not been run live, so the
remediator policy is only shown to be enough for rollback.

- The `nightwatch` image inside real Lambda (it builds and imports locally).
- The shape of a real alarm message, including how `StateChangeTime` is written.
- That the Lambda's role passes the "am I the investigator?" check.
- That LiteLLM and Google ADK need nothing writable but `/tmp` there.
- That the policies are enough, for both roles.
- That `remediate` works with a role profile on top of an `aws login` session.
