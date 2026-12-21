"""Unit 3 tests. The server is called in memory: no subprocess, no port.

Each test opens its own client with `async with`. The SDK's connection uses
anyio cancel scopes, which must be entered and exited in the same task, so
a shared asyncSetUp and asyncTearDown pair does not work.
"""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mcp import Client  # noqa: E402
from mcp_server import mcp  # noqa: E402


def connect():
    return Client(mcp, raise_exceptions=True)


async def tools_by_name(client):
    return {t.name: t for t in (await client.list_tools()).tools}


class PingTests(unittest.IsolatedAsyncioTestCase):
    async def test_ping_is_listed_with_a_description(self):
        async with connect() as client:
            tools = await tools_by_name(client)
        self.assertIn("ping", tools)
        self.assertTrue(tools["ping"].description.strip())

    async def test_ping_takes_no_arguments(self):
        async with connect() as client:
            schema = (await tools_by_name(client))["ping"].input_schema
        self.assertEqual(schema.get("properties"), {})
        self.assertFalse(schema.get("required"))

    async def test_ping_returns_pong(self):
        async with connect() as client:
            result = await client.call_tool("ping", {})
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].text, "pong")
        self.assertEqual(result.structured_content, {"result": "pong"})

    async def test_unknown_tool_is_an_error_result(self):
        async with connect() as client:
            result = await client.call_tool("restart_pod", {})
        self.assertTrue(result.is_error)


class SurfaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_expected_tools_are_exposed(self):
        # Update this list on purpose, with a reason, whenever a tool is added.
        async with connect() as client:
            names = sorted(await tools_by_name(client))
        self.assertEqual(names, ["get_health", "ping"])

    async def test_no_tool_name_suggests_a_write(self):
        banned = ("restart", "delete", "scale", "apply", "patch", "exec",
                  "deploy", "create", "update", "write", "send")
        async with connect() as client:
            names = list(await tools_by_name(client))
        for name in names:
            for word in banned:
                self.assertNotIn(word, name.lower())

    async def test_every_tool_declares_read_only(self):
        # A hint, not enforcement. The credential and run_kubectl enforce it.
        # This test keeps the hint honest and present on every tool.
        async with connect() as client:
            tools = await tools_by_name(client)
        for name, tool in tools.items():
            self.assertIsNotNone(tool.annotations, name)
            self.assertTrue(tool.annotations.read_only_hint, name)


if __name__ == "__main__":
    unittest.main()
