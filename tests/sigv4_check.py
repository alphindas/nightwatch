"""Checks a signed request without using boto's signer."""

import hashlib
import hmac


def expected_signature(request, secret, region):
    """AWS Signature Version 4, worked out again by hand from the request that was SENT."""
    sent = dict(
        part.split("=", 1)
        for part in request.headers["authorization"].removeprefix("AWS4-HMAC-SHA256 ").split(", ")
    )
    names = sent["SignedHeaders"].split(";")
    date = request.headers["x-amz-date"]
    scope = f"{date[:8]}/{region}/lambda/aws4_request"
    canonical = "\n".join(
        [
            request.method,
            request.url.raw_path.decode(),
            "",  # no query string
            "".join(f"{name}:{request.headers[name]}\n" for name in names),
            sent["SignedHeaders"],
            hashlib.sha256(request.content).hexdigest(),
        ]
    )
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = f"AWS4{secret}".encode()
    for part in scope.split("/"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest(), sent
