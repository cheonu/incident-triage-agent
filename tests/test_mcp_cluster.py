"""Unit 3 step 5: cluster tools and their registration. Fake kubectl only."""
import dataclasses
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mcp import Client  # noqa: E402
from live_collector import KubectlError  # noqa: E402
from mcp_server import create_server  # noqa: E402
from targets import TARGETS  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LOG_TEXT = (
    "2026-12-16T15:59:01Z 2026-12-16 10:59:01.123 | ERROR    | "
    "app.db:connect:58 - connection refused\n"
    "2026-12-16T15:59:02Z 2026-12-16 10:59:02.123 | INFO     | "
    "pipeline.llm_brain:run:96 - caller: my name is John, 519-555-0148\n"
    "2026-12-16T15:59:03Z 2026-12-16 10:59:03.123 | ERROR    | "
    "app.main:sms:639 - SMS to 5195550148 rejected\n")
BANNED_INPUTS = {"namespace": "kube-system", "selector": "app=evil",
                 "kubeconfig": "/root/.kube/config", "container": "evil",
                 "workload": "evil", "args": ["delete", "pod", "x"]}


class FakeKubectl:
    """Serves fixtures by namespace. Records every call."""

    def __init__(self, failures=None):
        self.calls = []
        self.failures = failures or {}

    def __call__(self, args):
        self.calls.append(list(args))
        namespace, verb = args[1], args[2]
        env = {"default": "prod", "client-demo": "demo"}.get(namespace, "prod")
        kind = ("deployment" if verb == "get" and args[3].startswith("deployment/")
                else "pods" if verb == "get" else "logs")
        if kind in self.failures:
            raise self.failures[kind]
        if kind == "logs":
            return LOG_TEXT
        return (FIXTURES / env / f"{kind}.json").read_text()


class Clock:
    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return f"2026-12-21T16:00:{self.n:02d}Z"


def server(fake=None, enable_logs=False, kubectl=True):
    return create_server(kubectl=(fake or FakeKubectl()) if kubectl else None,
                         enable_logs=enable_logs, clock=Clock(),
                         collect=lambda url: {"url": url})


async def tool_names(srv):
    async with Client(srv, raise_exceptions=True) as c:
        return sorted(t.name for t in (await c.list_tools()).tools)


async def call(srv, name, arguments):
    async with Client(srv, raise_exceptions=True) as c:
        return await c.call_tool(name, arguments)


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_runner_means_no_cluster_tools(self):
        for enable_logs in (False, True):
            self.assertEqual(await tool_names(server(kubectl=False,
                                                     enable_logs=enable_logs)),
                             ["get_health", "ping"])

    async def test_runner_without_logs_switch(self):
        self.assertEqual(await tool_names(server()),
                         ["get_deployment", "get_health", "get_pods", "ping"])

    async def test_runner_with_logs_switch(self):
        self.assertEqual(await tool_names(server(enable_logs=True)),
                         ["get_deployment", "get_health", "get_logs",
                          "get_pods", "ping"])

    async def test_every_tool_is_read_only_and_described(self):
        async with Client(server(enable_logs=True), raise_exceptions=True) as c:
            tools = (await c.list_tools()).tools
        for tool in tools:
            self.assertTrue(tool.annotations.read_only_hint, tool.name)
            self.assertTrue(tool.description.strip(), tool.name)

    async def test_cluster_tools_take_only_a_target_identifier(self):
        async with Client(server(enable_logs=True), raise_exceptions=True) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
        for name in ("get_deployment", "get_pods", "get_logs"):
            schema = tools[name].input_schema
            self.assertEqual(list(schema["properties"]), ["target"], name)
            self.assertEqual(sorted(schema["properties"]["target"]["enum"]),
                             sorted(TARGETS), name)
            self.assertEqual(schema["required"], ["target"], name)

    async def test_descriptions_state_their_limits(self):
        async with Client(server(enable_logs=True), raise_exceptions=True) as c:
            # Collapse line breaks: a phrase may wrap across docstring lines.
            tools = {t.name: " ".join(t.description.casefold().split())
                     for t in (await c.list_tools()).tools}
        required = {
            "get_deployment": ("get_pods", "not evidence"),
            "get_pods": ("selector", "skipped", "not evidence"),
            "get_logs": ("untrusted", "instructions", "names",
                         "does not mean there were no errors"),
        }
        for name, phrases in required.items():
            for phrase in phrases:
                self.assertIn(phrase, tools[name], f"{name}: {phrase!r}")


class InputSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_target_runs_no_kubectl(self):
        for name in ("get_deployment", "get_pods", "get_logs"):
            for bad in ("staging", "default", "cananswer.ca", "", None):
                fake = FakeKubectl()
                result = await call(server(fake, enable_logs=True), name,
                                    {"target": bad})
                self.assertTrue(result.is_error, (name, bad))
                self.assertEqual(fake.calls, [], (name, bad))

    async def test_extra_arguments_cannot_steer_kubectl(self):
        for name in ("get_deployment", "get_pods", "get_logs"):
            fake = FakeKubectl()
            await call(server(fake, enable_logs=True), name,
                       {"target": "demo", **BANNED_INPUTS})
            for args in fake.calls:
                self.assertEqual(args[:2], ["-n", "client-demo"], name)
                joined = " ".join(args)
                for word in ("evil", "kube-system", "delete", "/root"):
                    self.assertNotIn(word, joined, (name, word))


class GetDeploymentTests(unittest.IsolatedAsyncioTestCase):
    async def test_production(self):
        fake = FakeKubectl()
        result = await call(server(fake), "get_deployment",
                            {"target": "production"})
        self.assertFalse(result.is_error)
        data = result.structured_content
        self.assertEqual(set(data), {"target", "source", "result", "error"})
        self.assertEqual((data["target"], data["source"], data["error"]),
                         ("production", "deployment", None))
        self.assertEqual(data["result"]["revision"], 80)
        self.assertEqual(data["result"]["collected_at"], "2026-12-21T16:00:01Z")
        self.assertEqual(fake.calls, [["-n", "default", "get",
                                       "deployment/receptionist", "-o", "json"]])

    async def test_failure_is_an_error_record_not_a_tool_error(self):
        fake = FakeKubectl({"deployment": KubectlError("timeout", "slow")})
        result = await call(server(fake), "get_deployment", {"target": "demo"})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["result"], None)
        self.assertEqual(result.structured_content["error"],
                         {"source": "deployment", "type": "timeout",
                          "message": "slow"})

    async def test_values_come_from_target_config(self):
        original = dict(TARGETS)
        TARGETS["demo"] = dataclasses.replace(
            TARGETS["demo"], workload="api-server", container_name="api")
        try:
            fake = FakeKubectl()
            result = await call(server(fake), "get_deployment",
                                {"target": "demo"})
        finally:
            TARGETS.clear()
            TARGETS.update(original)
        self.assertEqual(fake.calls[0][3], "deployment/api-server")
        self.assertEqual(result.structured_content["result"]["container_name"],
                         "api")


class GetPodsTests(unittest.IsolatedAsyncioTestCase):
    async def test_demo_uses_the_deployment_selector(self):
        fake = FakeKubectl()
        result = await call(server(fake), "get_pods", {"target": "demo"})
        data = result.structured_content
        self.assertEqual(data["selector"], "app=receptionist-demo,client=demo")
        self.assertEqual(fake.calls[1][3:5], ["pods", "-l"])
        self.assertEqual(fake.calls[1][5], "app=receptionist-demo,client=demo")
        self.assertEqual(data["result"]["pods"][0]["restart_count"], 1)
        self.assertEqual((data["source"], data["error"]), ("pods", None))

    async def test_no_deployment_means_skipped_and_no_pod_query(self):
        fake = FakeKubectl({"deployment": KubectlError("kubectl_error", "no")})
        result = await call(server(fake), "get_pods", {"target": "production"})
        data = result.structured_content
        self.assertFalse(result.is_error)
        self.assertIsNone(data["result"])
        self.assertIsNone(data["selector"])
        self.assertEqual(data["error"]["type"], "skipped")
        self.assertEqual(len(fake.calls), 1)


class GetLogsTests(unittest.IsolatedAsyncioTestCase):
    async def test_caller_text_never_reaches_the_model(self):
        fake = FakeKubectl()
        result = await call(server(fake, enable_logs=True), "get_logs",
                            {"target": "production"})
        dumped = json.dumps(result.structured_content) + result.content[0].text
        for secret in ("John", "519-555", "5195550148"):
            self.assertNotIn(secret, dumped)
        kept = [k["message"] for k in result.structured_content["result"]["kept"]]
        self.assertEqual(kept, ["connection refused", "SMS to *** rejected"])

    async def test_container_comes_from_config(self):
        fake = FakeKubectl()
        await call(server(fake, enable_logs=True), "get_logs", {"target": "demo"})
        self.assertEqual(fake.calls[0][3:6],
                         ["deployment/receptionist", "-c", "receptionist"])

    async def test_failure_is_an_error_record(self):
        fake = FakeKubectl({"logs": KubectlError("kubectl_error", "denied")})
        result = await call(server(fake, enable_logs=True), "get_logs",
                            {"target": "demo"})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["error"]["type"],
                         "kubectl_error")


if __name__ == "__main__":
    unittest.main()
