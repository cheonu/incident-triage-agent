"""Unit 3 smoke test over real stdio.

The other MCP tests call the server in memory. This one launches
`python mcp_server.py` as a subprocess, the way a host such as Kiro would,
and talks to it through stdin and stdout. It proves the server starts,
speaks the protocol, and shuts down. It uses no cluster and no credential.
"""
import asyncio
import os
import subprocess
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mcp import Client, StdioServerParameters  # noqa: E402

SERVER = Path(__file__).resolve().parent.parent / "mcp_server.py"
TIMEOUT = 30  # seconds, so a hung subprocess fails the test and does not wedge the suite


def clean_env(**extra):
    """No TRIAGE_ variables from the shell running the tests."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("TRIAGE_")}
    env.update(extra)
    return env


def params():
    return StdioServerParameters(command=sys.executable, args=[str(SERVER)],
                                 env=clean_env())


def start(**extra):
    """Run the server with closed stdin. It exits at once on EOF."""
    return subprocess.run([sys.executable, str(SERVER)], input="",
                          capture_output=True, text=True, timeout=TIMEOUT,
                          env=clean_env(**extra))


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


class StartupTests(unittest.TestCase):
    def test_no_kubeconfig_starts_in_partial_mode(self):
        run = start()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertIn("cluster tools disabled", run.stderr)

    def test_broken_kubeconfig_refuses_to_start(self):
        run = start(TRIAGE_KUBECONFIG="/nonexistent/config-triage-reader")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stdout, "")
        self.assertIn("startup failed", run.stderr)
        self.assertIn("TRIAGE_KUBECONFIG", run.stderr)

    def test_logs_requested_without_cluster(self):
        run = start(TRIAGE_ENABLE_LOGS="1")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertIn("TRIAGE_ENABLE_LOGS", run.stderr)


if __name__ == "__main__":
    unittest.main()
