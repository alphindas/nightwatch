"""A small MCP server with exactly three tools. Started by nightwatch.remediate over stdio.

python -m nightwatch.remediation_mcp.server

It refuses to start unless the AWS role is nightwatch-remediator. It has no delete tool and
no general "run this" tool. The investigator agents are never connected to it.
"""

import os

from botocore.exceptions import BotoCoreError, ClientError
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from nightwatch.common.masking import mask_text

from .actions import Refused, Remediator


def explained(action, *arguments) -> dict:
    """MCP hides the text of other errors; the person approving needs to read why."""
    try:
        return action(*arguments)
    except (Refused, BotoCoreError, ClientError) as problem:
        raise ToolError(mask_text(str(problem))[:400]) from problem


def build_server(remediator: Remediator) -> MCPServer:
    server = MCPServer("nightwatch-remediation", log_level="WARNING")

    @server.tool()
    def list_versions(service: str) -> dict:
        """The published versions of transactions or supportloop, and which one is live."""
        return explained(remediator.list_versions, service)

    @server.tool()
    def rollback_to_previous(service: str, from_version: str, to_version: str) -> dict:
        """Move the alias "live" from from_version to the version published just before it."""
        return explained(remediator.rollback_to_previous, service, from_version, to_version)

    @server.tool()
    def scale_up(service: str, from_version: str, to_memory_mb: int) -> dict:
        """Publish the live version with one step more memory and move "live" to it."""
        return explained(remediator.scale_up, service, from_version, to_memory_mb)

    return server


def main() -> None:
    build_server(Remediator(os.environ["AWS_REGION"])).run("stdio")


if __name__ == "__main__":
    main()
