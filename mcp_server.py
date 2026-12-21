"""Unit 3: MCP server for the CanAnswer incident triage agent.

The server is a doorway. It names the tools, types their inputs, and returns
structured results. The reading rules stay in collector.py, log_reader.py,
k8s_reader.py and live_collector.py, and nothing here may run a command of
its own.

Every tool is read-only. A tool description is part of the contract: the
model reads it, so it must state the limits as well as the purpose.

Tools take a target identifier, never a URL or a host name. The identifier is
looked up in a fixed table, so a caller cannot aim a tool at anything that is
not listed here.

Needs the `mcp` package (see requirements.txt). Units 1 and 2 do not.
"""

from __future__ import annotations

from typing import Any, Callable, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from collector import assess, collect as collect_health

# Identifier to health URL. The Literal below must list the same names, and a
# test checks that the two, DEFAULT_TARGETS and live_collector.TARGETS agree.
HEALTH_URLS = {
    "production": "https://cananswer.ca/healthz",
    "demo": "https://demo.cananswer.ca/healthz",
}
Target = Literal["production", "demo"]

READ_ONLY = ToolAnnotations(read_only_hint=True)


def create_server(*, collect: Callable[[str], dict[str, Any]] = collect_health
                  ) -> MCPServer:
    """Build the server. `collect` is injected so tests never touch the network.

    collect(url) returns a Unit 1 evidence record and does not raise.
    """
    mcp = MCPServer("canswer-triage")

    @mcp.tool(annotations=READ_ONLY)
    def ping() -> str:
        """ping pong"""
        return "pong"

    @mcp.tool(annotations=READ_ONLY)
    def get_health(target: Target) -> dict[str, Any]:
        """Health of one CanAnswer target, read from its /healthz endpoint.

        Returns the target, the evidence collected (HTTP status, latency and
        allowlisted fields, or the exact error), and an assessment: healthy,
        degraded, down or unknown, with a reason citing each field used.
        unknown means the answer could not be interpreted. It is an answer,
        not a failure, and not proof that the service is down. This does not
        identify a cause, and a healthy result does not prove a phone call
        works end to end. A 403 on the site root is expected, and is never a
        health signal.
        """
        url = HEALTH_URLS[target]
        found = collect(url)
        return {"target": target, "evidence": found, "assessment": assess(found)}
    return mcp
mcp = create_server()


if __name__ == "__main__":
    mcp.run()
