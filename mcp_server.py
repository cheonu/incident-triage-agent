"""Unit 3: MCP server for the CanAnswer incident triage agent.

The server is a doorway. It names the tools, types their inputs, and returns
structured results. The reading rules stay in log_reader.py, k8s_reader.py
and live_collector.py, and nothing here may run a command of its own.

Every tool is read-only. A tool description is part of the contract: the
model reads it, so it must state the limits as well as the purpose.

Needs the `mcp` package (see requirements.txt). Units 1 and 2 do not.
"""

from __future__ import annotations
from mcp.server import MCPServer
from mcp.types import ToolAnnotations


mcp = MCPServer("canswer-triage")

@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def ping() -> str:
    """ping pong"""
    return "pong"

if __name__ == "__main__":
    mcp.run()
