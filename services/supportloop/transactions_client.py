"""Ask the transactions service about the customer's account.

In the cloud the transactions service is private: the platform itself refuses a call that
does not prove who sent it, before our code runs.

  id_token  Cloud Run. Each call carries an ID token: a short-lived, Google-signed note
            saying "I am supportloop's service account, and this note is for that service".
  sigv4     Lambda function URL. Each call is signed with supportloop's own role: AWS
            recomputes the signature from the request it received and compares.
"""

import asyncio
import functools
from urllib.parse import urlsplit

import botocore.session
import httpx2
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2 import id_token


class LookupFailed(Exception):
    def __init__(self, kind: str, status: int | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.status = status


def describe_transfer(transfer: dict) -> str:
    return (
        f"Transfer {transfer['id']} of {transfer['amount']:.2f} {transfer['currency']} is "
        f"{transfer['status']}. {transfer['note']}"
    )


def describe_transactions(transactions: list[dict]) -> str:
    lines = [
        f"{item['date']}: {item.get('merchant', item['type'])} "
        f"{item['amount']:.2f} {item['currency']} ({item['status']})"
        for item in transactions[:3]
    ]
    return "Your recent transactions: " + "; ".join(lines) + "."


@functools.cache
def aws_session():
    """Kept between calls, so the role's credentials are only fetched when they run out."""
    return botocore.session.get_session()


def sign_aws_request(method: str, url: str, region: str) -> dict:
    """The headers that sign one request (AWS Signature Version 4) for a function URL."""
    credentials = aws_session().get_credentials()
    if credentials is None:
        raise LookupFailed("AuthError")
    request = AWSRequest(method=method, url=url)  # our calls are reads, with no body
    SigV4Auth(credentials.get_frozen_credentials(), "lambda", region).add_auth(request)
    return dict(request.headers)


async def auth_headers(method: str, url: str, auth: str, region: str = "") -> dict:
    """The headers that prove who is calling. Nothing in local mode."""
    if auth == "id_token":
        parts = urlsplit(url)
        audience = f"{parts.scheme}://{parts.netloc}"  # the receiving service's own address
        try:
            # Inside Cloud Run this asks Google's metadata server, which always hands out a
            # token that is still valid. It blocks, so it runs on another thread.
            token = await asyncio.to_thread(id_token.fetch_id_token, Request(), audience)
        except GoogleAuthError:
            raise LookupFailed("AuthError") from None
        return {"Authorization": f"Bearer {token}"}
    if auth == "sigv4":
        try:
            # Fetching credentials can block, so it runs on another thread.
            return await asyncio.to_thread(sign_aws_request, method, url, region)
        except (BotoCoreError, ClientError):
            raise LookupFailed("AuthError") from None
    return {}


async def account_facts(
    base_url: str,
    customer_id,
    transfer_id,
    auth: str = "none",
    transport=None,
    region: str = "",
) -> str:
    """The ids are checked by the API before they get here."""
    if transfer_id:
        path = f"/transfers/{transfer_id}"
    else:
        path = f"/customers/{customer_id}/transactions"
    try:
        # The caller sets the time limit, so none is set here.
        async with httpx2.AsyncClient(
            base_url=base_url, transport=transport, timeout=None
        ) as client:
            # Built first, so that what gets signed is exactly what gets sent.
            request = client.build_request("GET", path)
            request.headers.update(
                await auth_headers(request.method, str(request.url), auth, region)
            )
            response = await client.send(request)
    except httpx2.HTTPError:
        raise LookupFailed("ConnectionError") from None

    if response.status_code == 404:
        return "I could not find that on your account."
    if response.status_code != 200:
        raise LookupFailed("UpstreamError", response.status_code)
    data = response.json()
    return describe_transfer(data) if transfer_id else describe_transactions(data["transactions"])
