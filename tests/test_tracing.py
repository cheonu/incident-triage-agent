"""Tracing tests. In-memory spans: no file, no network, no AI."""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (  # noqa: E402
    InMemorySpanExporter)
import evals  # noqa: E402
from tracing import file_tracer_provider, open_private  # noqa: E402
from triage import triage  # noqa: E402
from tests.test_triage import FakeAI, answer, fake_tools  # noqa: E402


def traced(ai, target="demo", tools=None):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    report = triage("demo looks down", target, model=ai,
                    tools=tools or fake_tools([]),
                    tracer=provider.get_tracer("test"))
    return report, {s.name: s for s in exporter.get_finished_spans()}, \
        exporter.get_finished_spans()


class SpanTests(unittest.TestCase):
    def test_one_span_per_step_under_one_trace(self):
        report, by_name, spans = traced(FakeAI(
            {"call": {"tool": "get_pods", "target": "demo"}}, answer()))
        names = [s.name for s in spans]
        self.assertEqual(names, ["tool get_health", "tool get_deployment",
                                 "tool get_pods", "ai turn 1", "tool get_pods",
                                 "ai turn 2", "triage"])
        self.assertEqual(len({s.context.trace_id for s in spans}), 1)
        root = by_name["triage"]
        for s in spans:
            if s is not root:
                self.assertEqual(s.parent.span_id, root.context.span_id, s.name)

    def test_tool_span_records_the_evidence_id(self):
        _, _, spans = traced(FakeAI(answer()))
        ids = [s.attributes.get("evidence.id") for s in spans
               if s.name.startswith("tool ")]
        self.assertEqual(ids, ["E1", "E2", "E3"])

    def test_tool_span_content_is_what_the_ai_saw(self):
        _, by_name, _ = traced(FakeAI(answer()))
        content = by_name["tool get_health"].attributes["tool.content"]
        self.assertNotIn("ComfortLine", content)
        self.assertIn('"status": "ok"', content)

    def test_no_span_ever_holds_the_business_name(self):
        _, _, spans = traced(FakeAI(answer()))
        for s in spans:
            self.assertNotIn("ComfortLine", json.dumps(dict(s.attributes)), s.name)

    def test_ai_turn_records_request_reply_and_outcome(self):
        _, by_name, _ = traced(FakeAI(answer()))
        turn = by_name["ai turn 1"]
        self.assertEqual(turn.attributes["ai.outcome"], "answer")
        self.assertIn("calls_left", turn.attributes["ai.request"])
        self.assertIn("next_action", turn.attributes["ai.reply"])

    def test_ai_error_is_recorded(self):
        _, by_name, _ = traced(FakeAI(RuntimeError("down")))
        turn = by_name["ai turn 1"]
        self.assertEqual((turn.attributes["ai.outcome"], turn.attributes["ai.error"]),
                         ("error", "RuntimeError"))

    def test_failing_tool_is_an_error_span(self):
        tools = fake_tools([])
        tools["get_pods"] = lambda target: (_ for _ in ()).throw(TimeoutError())
        _, by_name, _ = traced(FakeAI(answer()), tools=tools)
        self.assertEqual(by_name["tool get_pods"].attributes["tool.outcome"], "error")

    def test_root_span_summarises_the_run(self):
        report, by_name, _ = traced(FakeAI(answer(
            {"text": "fine", "cites": ["E1"]}, {"text": "guess", "cites": []})))
        root = by_name["triage"].attributes
        self.assertEqual((root["triage.stopped_because"], root["triage.claims_kept"],
                          root["triage.claims_dropped"]), ("answered", 1, 1))
        self.assertEqual(json.loads(root["triage.state"]), report["state"])

    def test_tokens_per_turn(self):
        class Counting:
            def __init__(self):
                self.usage = {"prompt_tokens": 0, "completion_tokens": 0}

            def __call__(self, request):
                self.usage["prompt_tokens"] += 1000
                self.usage["completion_tokens"] += 50
                return answer()

        _, by_name, _ = traced(Counting())
        turn = by_name["ai turn 1"].attributes
        self.assertEqual((turn["ai.prompt_tokens"], turn["ai.completion_tokens"]),
                         (1000, 50))

    def test_no_tracer_means_no_tracing_and_same_report(self):
        with_trace, _, _ = traced(FakeAI(answer({"text": "a", "cites": ["E1"]})))
        without = triage("demo looks down", "demo",
                         model=FakeAI(answer({"text": "a", "cites": ["E1"]})),
                         tools=fake_tools([]))
        self.assertEqual(with_trace["claims"], without["claims"])
        self.assertEqual(with_trace["state"], without["state"])


class FileTests(unittest.TestCase):
    def test_writes_one_json_line_per_span_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "traces" / "2026-12-23.jsonl"
            stream = open_private(path)
            provider = file_tracer_provider(stream)
            triage("x", "demo", model=FakeAI(answer()), tools=fake_tools([]),
                   tracer=provider.get_tracer("t"))
            provider.shutdown()
            stream.close()
            lines = path.read_text().splitlines()
            self.assertEqual(len(lines), 5)
            names = [json.loads(line)["name"] for line in lines]
            self.assertEqual(names[-1], "triage")
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)
            self.assertEqual(json.loads(lines[-1])["resource"]["attributes"]
                             ["service.name"], "canswer-triage")


if __name__ == "__main__":
    unittest.main()
