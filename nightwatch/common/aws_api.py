"""The one place that makes AWS clients. Nothing here sends a request.

Who we log in as is decided outside the code, by the usual AWS settings: on a laptop
AWS_PROFILE, on Lambda the function's own role. NightWatch should run as the read-only
role nightwatch-investigator, never as a full-access login.
"""

import boto3
from botocore.config import Config

# "standard" retries wait longer after each "slow down" answer from AWS, then give up.
RETRIES = Config(retries={"mode": "standard", "max_attempts": 8})


def make_client(name: str, region: str):
    return boto3.session.Session(region_name=region).client(name, config=RETRIES)
