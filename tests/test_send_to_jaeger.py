"""send_to_jaeger tests: a real trace file, a fake Jaeger. No network."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import send_to_jaeger as sj  # noqa: E402
from tracing import file_tracer_provider, open_private  # noqa: E402
from triage import triage  # noqa: E402
from tests.test_triage import FakeAI, answer, fake_tools  # noqa: E402


class FakeJaeger:
    def __init__(self):
        self.payloads = []

    def __call__(self, request, timeout):
        self.payloads.append(json.loads(request.data))
        self.url = request.full_url
        outer = self

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False
        return Response()


class SendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        stream = open_private(self.dir / "2026-12-25.jsonl")
        provider = file_tracer_provider(stream)
        triage("demo looks down", "demo", model=FakeAI(answer()),
               tools=fake_tools([]), tracer=provider.get_tracer("t"))
        provider.shutdown()
        stream.close()

    def tearDown(self):
        self.tmp.cleanup()

    def send(self):
        jaeger = FakeJaeger()
        with redirect_stdout(io.StringIO()):
            code = sj.main([], trace_dir=self.dir, opener=jaeger)
        return code, jaeger

    def test_posts_to_localhost_only(self):
        code, jaeger = self.send()
        self.assertEqual(code, 0)
        self.assertEqual(jaeger.url, "http://127.0.0.1:4318/v1/traces")

    def test_every_span_is_sent_with_its_links(self):
        _, jaeger = self.send()
        spans = jaeger.payloads[0]["resourceSpans"][0]["scopeSpans"][0]["spans"]
        self.assertEqual(len(spans), 5)
        root = next(s for s in spans if s["name"] == "triage")
        self.assertNotIn("parentSpanId", root)
        for s in spans:
            self.assertEqual(len(s["traceId"]), 32)
            self.assertEqual(len(s["spanId"]), 16)
            self.assertFalse(s["traceId"].startswith("0x"))
            if s is not root:
                self.assertEqual(s["parentSpanId"], root["spanId"])

    def test_attributes_keep_their_types(self):
        _, jaeger = self.send()
        spans = jaeger.payloads[0]["resourceSpans"][0]["scopeSpans"][0]["spans"]
        tool = next(s for s in spans if s["name"] == "tool get_pods")
        attrs = {a["key"]: a["value"] for a in tool["attributes"]}
        self.assertEqual(attrs["evidence.id"], {"stringValue": "E3"})
        root = next(s for s in spans if s["name"] == "triage")
        rattrs = {a["key"]: a["value"] for a in root["attributes"]}
        self.assertEqual(rattrs["triage.tool_calls"], {"intValue": "0"})

    def test_service_name_is_sent(self):
        _, jaeger = self.send()
        resource = jaeger.payloads[0]["resourceSpans"][0]["resource"]["attributes"]
        self.assertIn({"key": "service.name",
                       "value": {"stringValue": "canswer-triage"}}, resource)

    def test_times_become_nanoseconds(self):
        self.assertEqual(sj.nanos("1970-01-01T00:00:01.000002Z"), "1000002000")

    def test_jaeger_not_running(self):
        def refused(request, timeout):
            raise sj.urllib.error.URLError("refused")
        import contextlib
        with redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sj.main([], trace_dir=self.dir, opener=refused), 2)


if __name__ == "__main__":
    unittest.main()
