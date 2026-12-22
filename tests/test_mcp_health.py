"""Unit 3 tests: get_health. A fake collector replaces the network."""
import sys
import unittest
from pathlib import Path
from urllib.parse import urlparse
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mcp import Client  # noqa: E402
import live_collector  # noqa: E402
from collector import DEFAULT_TARGETS, assess  # noqa: E402
import mcp_server  # noqa: E402
from mcp_server import create_server  # noqa: E402
from targets import TARGETS  # noqa: E402
import typing  # noqa: E402

PROD_URL = "https://cananswer.ca/healthz"
DEMO_URL = "https://demo.cananswer.ca/healthz"
HEALTHY_FIELDS = {"status": "ok", "database": {"ok": True, "bookings": 12},
                  "voice": {"ready": True, "model": "int8", "voices": True}}


def evidence(url, *, status=200, fields=None, error=None):
    return {"url": url, "collected_at": "2026-12-21T16:00:00Z",
            "latency_ms": 12.3, "http_status": status,
            "fields": fields, "error": error}


class FakeCollect:
    """Records every URL it is asked for and answers from a table."""

    def __init__(self, answers=None, raises=None):
        self.calls = []
        self.answers = answers or {}
        self.raises = raises

    def __call__(self, url, *args, **kwargs):
        self.calls.append(url)
        if self.raises:
            raise self.raises
        return self.answers.get(url) or evidence(url, fields=HEALTHY_FIELDS)


async def call(fake, arguments):
    async with Client(create_server(collect=fake), raise_exceptions=True) as c:
        return await c.call_tool("get_health", arguments)


async def tool_definition(fake=None):
    async with Client(create_server(collect=fake or FakeCollect()),
                      raise_exceptions=True) as c:
        return {t.name: t for t in (await c.list_tools()).tools}["get_health"]


class ContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_listed_read_only_with_a_description(self):
        tool = await tool_definition()
        self.assertTrue(tool.description.strip())
        self.assertTrue(tool.annotations.read_only_hint)

    async def test_input_is_an_enum_of_identifiers_only(self):
        schema = (await tool_definition()).input_schema
        self.assertEqual(sorted(schema["properties"]["target"]["enum"]),
                         ["demo", "production"])
        self.assertEqual(schema["required"], ["target"])
        self.assertEqual(list(schema["properties"]), ["target"])

    async def test_description_states_the_limits(self):
        text = (await tool_definition()).description.casefold()
        self.assertIn("healthz", text)
        for limit in ("cause", "unknown", "403"):
            self.assertIn(limit, text, f"description should mention {limit!r}")


class ResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_production_shape_and_exact_url(self):
        fake = FakeCollect()
        result = await call(fake, {"target": "production"})
        self.assertFalse(result.is_error)
        self.assertEqual(fake.calls, [PROD_URL])
        data = result.structured_content
        self.assertEqual(set(data), {"target", "evidence", "assessment"})
        self.assertEqual(data["target"], "production")
        self.assertEqual(data["evidence"], evidence(PROD_URL, fields=HEALTHY_FIELDS))
        self.assertEqual(data["assessment"]["state"], "healthy")

    async def test_demo_uses_the_demo_url(self):
        fake = FakeCollect()
        result = await call(fake, {"target": "demo"})
        self.assertEqual(fake.calls, [DEMO_URL])
        self.assertEqual(result.structured_content["target"], "demo")

    async def test_assessment_is_computed_from_the_evidence_returned(self):
        ev = evidence(DEMO_URL, fields={**HEALTHY_FIELDS,
                                        "database": {"ok": False}})
        result = await call(FakeCollect({DEMO_URL: ev}), {"target": "demo"})
        data = result.structured_content
        self.assertEqual(data["assessment"], assess(data["evidence"]))
        self.assertEqual(data["assessment"]["state"], "degraded")
        self.assertIn("database.ok", " ".join(data["assessment"]["reasons"]))

    async def test_unreachable_host_is_down_not_an_error(self):
        ev = evidence(PROD_URL, status=None,
                      error={"type": "network_error", "message": "refused"})
        result = await call(FakeCollect({PROD_URL: ev}), {"target": "production"})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["assessment"]["state"], "down")

    async def test_unknown_is_an_answer_not_an_error(self):
        ev = evidence(PROD_URL, status=200, fields=None,
                      error={"type": "malformed_json", "message": "bad"})
        result = await call(FakeCollect({PROD_URL: ev}), {"target": "production"})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["assessment"]["state"],
                         "unknown")

    async def test_a_403_is_never_called_down(self):
        # The webhook root returns 403 by design. Health comes from /healthz.
        ev = evidence(PROD_URL, status=403)
        result = await call(FakeCollect({PROD_URL: ev}), {"target": "production"})
        self.assertNotEqual(result.structured_content["assessment"]["state"],
                            "down")

    async def test_only_healthz_is_ever_requested(self):
        fake = FakeCollect()
        for target in ("production", "demo"):
            await call(fake, {"target": target})
        for url in fake.calls:
            self.assertEqual(urlparse(url).path, "/healthz")


class InputSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_anything_but_an_identifier_is_refused_without_a_request(self):
        for bad in ("https://evil.example/healthz", "cananswer.ca", "staging",
                    "Production", "", " production", "production\n",
                    "http://169.254.169.254/latest/meta-data", None, 7):
            fake = FakeCollect()
            result = await call(fake, {"target": bad})
            self.assertTrue(result.is_error, repr(bad))
            self.assertEqual(fake.calls, [], repr(bad))

    async def test_missing_target_is_refused(self):
        fake = FakeCollect()
        result = await call(fake, {})
        self.assertTrue(result.is_error)
        self.assertEqual(fake.calls, [])

    async def test_extra_arguments_cannot_redirect_the_request(self):
        fake = FakeCollect()
        await call(fake, {"target": "demo", "url": "https://evil.example/x",
                          "host": "evil.example", "timeout": 999})
        self.assertEqual(fake.calls, [DEMO_URL])

    async def test_refusal_does_not_echo_the_input(self):
        result = await call(FakeCollect(), {"target": "SECRET-LOOKING-VALUE-123"})
        self.assertTrue(result.is_error)
        self.assertNotIn("SECRET-LOOKING", result.content[0].text)

    async def test_a_failing_collector_becomes_an_error_result(self):
        result = await call(FakeCollect(raises=RuntimeError("boom")),
                            {"target": "demo"})
        self.assertTrue(result.is_error)


class ConfigAgreementTests(unittest.TestCase):
    """The server reads targets.py. It keeps no table of its own."""

    def test_no_url_table_in_the_server(self):
        self.assertFalse(hasattr(mcp_server, "HEALTH_URLS"))

    def test_literal_lists_exactly_the_configured_identifiers(self):
        # The Literal is what the model sees as the enum. It must match the
        # table the tool looks values up in, or a listed choice would fail.
        self.assertEqual(sorted(typing.get_args(mcp_server.Target)),
                         sorted(TARGETS))

    def test_urls_match_unit_1_default_targets(self):
        self.assertEqual(sorted(c.health_url for c in TARGETS.values()),
                         sorted(DEFAULT_TARGETS))

    def test_all_urls_are_https_healthz(self):
        for config in TARGETS.values():
            parts = urlparse(config.health_url)
            self.assertEqual((parts.scheme, parts.path), ("https", "/healthz"))


class HealthUrlFromConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_url_comes_from_the_target_config(self):
        import dataclasses
        changed = dataclasses.replace(
            TARGETS["demo"], host="status.example.com",
            health_url="https://status.example.com/healthz")
        fake = FakeCollect()
        original = dict(TARGETS)
        TARGETS["demo"] = changed
        try:
            await call(fake, {"target": "demo"})
        finally:
            TARGETS.clear()
            TARGETS.update(original)
        self.assertEqual(fake.calls, ["https://status.example.com/healthz"])


if __name__ == "__main__":
    unittest.main()
