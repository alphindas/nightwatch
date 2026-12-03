"""Ask the transactions service about the customer's account.

On Cloud Run the transactions service is private. Cloud Run only lets a call through if it
carries an ID token: a short-lived, Google-signed note saying "I am supportloop's service
account, and this note is meant for that service". Cloud Run itself checks it, and the
account also needs roles/run.invoker on transactions.
"""

import asyncio
from urllib.parse import urlsplit

import httpx2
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


async def auth_headers(base_url: str, auth: str) -> dict:
    """The header that proves who is calling. Nothing in local mode."""
    if auth != "id_token":
        return {}
    parts = urlsplit(base_url)
    audience = f"{parts.scheme}://{parts.netloc}"  # the receiving service's own address
    try:
        # Inside Cloud Run this asks Google's metadata server, which always hands out a
        # token that is still valid. It blocks, so it runs on another thread.
        token = await asyncio.to_thread(id_token.fetch_id_token, Request(), audience)
    except GoogleAuthError:
        raise LookupFailed("AuthError") from None
    return {"Authorization": f"Bearer {token}"}


async def account_facts(
    base_url: str, customer_id, transfer_id, auth: str = "none", transport=None
) -> str:
    """The ids are checked by the API before they get here."""
    if transfer_id:
        path = f"/transfers/{transfer_id}"
    else:
        path = f"/customers/{customer_id}/transactions"
    headers = await auth_headers(base_url, auth)
    try:
        # The caller sets the time limit, so none is set here.
        async with httpx2.AsyncClient(
            base_url=base_url, transport=transport, timeout=None
        ) as client:
            response = await client.get(path, headers=headers)
    except httpx2.HTTPError:
        raise LookupFailed("ConnectionError") from None

    if response.status_code == 404:
        return "I could not find that on your account."
    if response.status_code != 200:
        raise LookupFailed("UpstreamError", response.status_code)
    data = response.json()
    return describe_transfer(data) if transfer_id else describe_transactions(data["transactions"])
