"""Ask the transactions service about the customer's account."""

import httpx2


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


async def account_facts(base_url: str, customer_id, transfer_id, transport=None) -> str:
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
            response = await client.get(path)
    except httpx2.HTTPError:
        raise LookupFailed("ConnectionError") from None

    if response.status_code == 404:
        return "I could not find that on your account."
    if response.status_code != 200:
        raise LookupFailed("UpstreamError", response.status_code)
    data = response.json()
    return describe_transfer(data) if transfer_id else describe_transactions(data["transactions"])
