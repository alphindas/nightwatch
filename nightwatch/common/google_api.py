"""The two ways we talk to Google: MCP tool calls, and plain REST for revisions.

Both log in with Application Default Credentials: your own login on a laptop, or the
service account when running on Google Cloud. No keys are stored anywhere.
"""

import json
import re

import google.auth
import httpx2
from google.auth.transport.requests import Request
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

LOGGING_MCP = "https://logging.googleapis.com/mcp"
MONITORING_MCP = "https://monitoring.googleapis.com/mcp"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
TIMEOUT_SECONDS = 30
RATE_LIMIT_TEXT = re.compile(r"\b429\b|RESOURCE_EXHAUSTED|rate limit|quota exceeded", re.IGNORECASE)


class RateLimited(Exception):
    """Google says we are asking too often. Waiting and asking again is the fix."""


def auth_headers(project: str) -> dict:
    credentials, _ = google.auth.default(scopes=[SCOPE])
    credentials.refresh(Request())
    return {"Authorization": f"Bearer {credentials.token}", "x-goog-user-project": project}


async def call_tool_on(server, tool: str, arguments: dict) -> dict:
    """Call one MCP tool and return its result as a dictionary."""
    async with Client(server) as client:
        result = await client.call_tool(tool, arguments)
    text = " ".join(block.text for block in result.content if block.type == "text")
    if result.is_error:
        if RATE_LIMIT_TEXT.search(text):
            raise RateLimited(tool)
        raise RuntimeError(f"{tool} failed: {text[:500]}")
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(text)


async def call_mcp_tool(url: str, tool: str, arguments: dict, project: str, transport=None) -> dict:
    # The MCP library turns an HTTP 429 into a vague "server returned an error", so the status
    # codes are noted here as the responses arrive.
    statuses: list[int] = []

    async def note_status(response):
        statuses.append(response.status_code)

    async with httpx2.AsyncClient(
        headers=auth_headers(project),
        timeout=TIMEOUT_SECONDS,
        event_hooks={"response": [note_status]},
        transport=transport,  # only used by tests
    ) as http:
        try:
            return await call_tool_on(
                streamable_http_client(url, http_client=http), tool, arguments
            )
        except Exception:
            if 429 in statuses:
                raise RateLimited(tool) from None
            raise


async def get_json(url: str, project: str, transport=None) -> dict:
    async with httpx2.AsyncClient(
        headers=auth_headers(project), timeout=TIMEOUT_SECONDS, transport=transport
    ) as http:
        response = await http.get(url)
        response.raise_for_status()
        return response.json()
