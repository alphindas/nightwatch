"""The one place that makes AWS clients, and that checks who we are logged in as.

Who we log in as is decided outside the code, by the usual AWS settings: on a laptop
AWS_PROFILE, on Lambda the function's own role. In aws mode NightWatch only runs as the
read-only role nightwatch-investigator. There is deliberately no setting that skips this.
"""

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

# "standard" retries wait longer after each "slow down" answer from AWS, then give up.
RETRIES = Config(retries={"mode": "standard", "max_attempts": 8})

INVESTIGATOR_ROLE = "nightwatch-investigator"


def how_to_fix(role: str) -> str:
    return f"""
On a laptop, add this to ~/.aws/config (with your own account number):

  [profile {role}]
  role_arn = arn:aws:iam::<account-id>:role/{role}
  source_profile = default
  region = ap-southeast-2

then run:  export AWS_PROFILE={role}

The role must already exist. If your login has expired, log in again first."""


class WrongRole(Exception):
    pass


def make_client(name: str, region: str):
    return boto3.session.Session(region_name=region).client(name, config=RETRIES)


def role_name(arn: str) -> str:
    """The role in arn:aws:sts::<account>:assumed-role/<role>/<session>, or "" if the
    identity is not a role at all (an IAM user, or the root account)."""
    parts = arn.split(":", 5)
    if len(parts) != 6 or parts[2] != "sts":
        return ""
    kind, _, rest = parts[5].partition("/")
    return rest.split("/")[0] if kind == "assumed-role" else ""


def require_role(region: str, wanted: str, sts=None) -> None:
    """Stop unless AWS says we are the wanted role. sts is only passed in by tests.

    This checks the role's name, not what it is allowed to do: that is set by its policy.
    """
    try:
        sts = sts or make_client("sts", region)
        arn = sts.get_caller_identity()["Arn"]  # needs no permission
    except (BotoCoreError, ClientError) as problem:
        raise WrongRole(
            f"NightWatch could not log in to AWS as {wanted}: {problem}\n{how_to_fix(wanted)}"
        ) from None
    if role_name(arn) != wanted:
        who = role_name(arn) or arn.rsplit(":", 1)[-1]
        raise WrongRole(
            f"This only runs as the role {wanted}, "
            f"but it is logged in as {who}.\n{how_to_fix(wanted)}"
        )


def require_investigator_role(region: str, sts=None) -> None:
    """Reading in aws mode is only ever done as the read-only role."""
    require_role(region, INVESTIGATOR_ROLE, sts)
