# AWS setup (run by hand)

Claude writes these files; Alphin runs the commands. IAM roles cost nothing.

## `nightwatch-lab`: the role the scenario runner sends traffic as
It can call the `transactions` and `supportloop` function URLs, and nothing else: no logs, no
metrics, no settings, no deploys. NightWatch itself never uses it.

| File | What it says |
|---|---|
| `policies/nightwatch-lab.json` | what the role may do |
| `policies/nightwatch-lab-trust.json` | who may become the role: only your own login role |

Create it (the functions do not need to exist yet):
```bash
cd ~/nightwatch/infra/aws
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
sed "s/ACCOUNT_ID/${ACCOUNT_ID:?}/g" policies/nightwatch-lab-trust.json > /tmp/lab-trust.json
sed "s/ACCOUNT_ID/${ACCOUNT_ID:?}/g" policies/nightwatch-lab.json > /tmp/lab-policy.json

aws iam create-role --role-name nightwatch-lab \
  --assume-role-policy-document file:///tmp/lab-trust.json
aws iam put-role-policy --role-name nightwatch-lab \
  --policy-name call-the-two-function-urls --policy-document file:///tmp/lab-policy.json
```
Then add the profile to `~/.aws/config`:
```bash
cat >> ~/.aws/config <<PROFILE

[profile nightwatch-lab]
role_arn = arn:aws:iam::${ACCOUNT_ID:?}:role/nightwatch-lab
source_profile = default
region = ap-southeast-2
PROFILE
aws sts get-caller-identity --profile nightwatch-lab   # should show nightwatch-lab
```

**To check at the first real call.** AWS does not document whether a URL on the alias `live`
is checked against `function:name` or `function:name:live`, so the policy lists both. The
second statement only allows calls that come through a function URL.
