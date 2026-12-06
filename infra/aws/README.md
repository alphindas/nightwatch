# AWS setup (run by hand)

Claude writes these files; Alphin runs the commands, following
[the deploy guide](../../docs/aws.md). IAM roles cost nothing.

| Role | Policy | May |
|---|---|---|
| `nightwatch-investigator` | `nightwatch-investigator.json` | read the two log groups, metrics and function versions. As the `nightwatch` Lambda also: write its own logs, read `/nightwatch/*` parameters, publish to `nightwatch-reports` |
| `nightwatch-lab` | `nightwatch-lab.json` | call the two function URLs |
| `transactions-runtime` | `transactions-runtime.json` | write its logs; read its parameters; write its switches |
| `supportloop-runtime` | `supportloop-runtime.json` | the same for itself, and call the transactions URL |
| `nightwatch-remediator` | `nightwatch-remediator.json` | move `live`, change size and publish a version of the two apps, and call `/health`. Used only by you, through `nightwatch.remediate` |

## `nightwatch-lab`: the role the scenario runner sends traffic as
It can call the `transactions` and `supportloop` function URLs, and nothing else: no logs, no
metrics, no settings, no deploys. NightWatch itself never uses it.

| File | What it says |
|---|---|
| `policies/nightwatch-lab.json` | what the role may do |
| `policies/nightwatch-lab-trust.json` | who may become the role: only your own login role |

Create it with step 2 of [the deploy guide](../../docs/aws.md).

**To check at the first real call.** AWS does not document whether a URL on the alias `live`
is checked against `function:name` or `function:name:live`, so the policy lists both. The
second statement only allows calls that come through a function URL.

## `nightwatch/Dockerfile`: the image of the `nightwatch` function
The function runs as `nightwatch-investigator`, so the check "am I the read-only role?" is the
same on a laptop and on Lambda.

## `nightwatch-remediator`: the only role that can change an app
IAM cannot limit *which* settings `UpdateFunctionConfiguration` changes, so the code does: it
only raises memory one step and copies the live settings. It has no `iam:PassRole`, so it
cannot give a function another role, and no delete permission.
