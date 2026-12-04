# Deploying on AWS, by hand

You run every command. Claude only ever reads your account. **Nothing here has been run yet**,
so expect a surprise or two; send me the exact error.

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
`nightwatch-remediator.json` is for Phase 3. **Do not create it now.** It can change function
settings, and IAM cannot limit which ones, so the code and your approval will have to.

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

## Stopping all cost
Idle functions cost nothing. What keeps costing is stored images and logs; logs expire after 7
days. To remove images: `aws ecr delete-repository --repository-name transactions --force` (the
function then stops working until you push again).

## Not verified until you run it
- The Lambda Web Adapter inside real Lambda.
- Which ARN form a URL on `live` checks.
- That a role profile works on top of an `aws login` session.
- That Parameter Store decrypts with these policies alone (AWS's own key should allow it).
- That the account's rules allow every command here.
- That the URL metrics appear with the names the code asks for.
