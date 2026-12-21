"""Unit 3 smoke test over real stdio.

The other MCP tests call the server in memory. This one launches
`python mcp_server.py` as a subprocess, the way a host such as Kiro would,
and talks to it through stdin and stdout. It proves the server starts,
speaks the protocol, and shuts down. It uses no cluster and no credential.
"""
import asyncio
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mcp import Client, StdioServerParameters  # noqa: E402

SERVER = Path(__file__).resolve().parent.parent / "mcp_server.py"
TIMEOUT = 30  # seconds, so a hung subprocess fails the test and does not wedge the suite


def params():
    return StdioServerParameters(command=sys.executable, args=[str(SERVER)])


class StdioSmokeTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_starts_lists_tools_and_answers_ping(self):
        async with asyncio.timeout(TIMEOUT):
            async with Client(params()) as client:
                tools = await client.list_tools()
                result = await client.call_tool("ping", {})
        self.assertIn("ping", [t.name for t in tools.tools])
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].text, "pong")

    async def test_stdio_and_in_memory_agree_on_the_tool_list(self):
        from mcp_server import mcp
        async with asyncio.timeout(TIMEOUT):
            async with Client(params()) as over_stdio:
                stdio_names = sorted(t.name for t in (await over_stdio.list_tools()).tools)
            async with Client(mcp) as in_memory:
                memory_names = sorted(t.name for t in (await in_memory.list_tools()).tools)
        self.assertEqual(stdio_names, memory_names)


if __name__ == "__main__":
    unittest.main()
