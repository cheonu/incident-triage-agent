"""Triage loop tests with a scripted fake AI. No provider, no network."""
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from k8s_reader import read_deployment, read_pods  # noqa: E402
from triage import triage  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = "2026-12-16T16:00:00Z"
ENV = {"production": "prod", "demo": "demo"}


def fake_tools(calls):
    def get_health(target):
        calls.append(("get_health", target))
        return {"target": target,
                "evidence": {"http_status": 200, "fields": {
                    "status": "ok", "business": "ComfortLine Heating and Air",
                    "uptime_seconds": 100.0, "database": {"ok": True},
                    "new_field_from_the_server": "something sensitive"}},
                "assessment": {"state": "healthy", "reasons": ["x"]}}

    def get_deployment(target):
        calls.append(("get_deployment", target))
        raw = json.loads((FIXTURES / ENV[target] / "deployment.json").read_text())
        return {"target": target, "source": "deployment", "error": None,
                "result": read_deployment(raw, collected_at=NOW,
                                          container_name="receptionist")}

    def get_pods(target):
        calls.append(("get_pods", target))
        raw = json.loads((FIXTURES / ENV[target] / "pods.json").read_text())
        return {"target": target, "source": "pods", "error": None,
                "result": read_pods(raw, collected_at=NOW,
                                    container_name="receptionist")}

    return {"get_health": get_health, "get_deployment": get_deployment,
            "get_pods": get_pods}


class FakeAI:
    """Gives scripted replies in order, and records what it was shown."""

    def __init__(self, *replies, repeat=None):
        self.replies = list(replies)
        self.repeat = repeat
        self.seen = []

    def __call__(self, request):
        self.seen.append(request)
        if self.replies:
            reply = self.replies.pop(0)
        else:
            reply = self.repeat
        if isinstance(reply, Exception):
            raise reply
        return reply


def answer(*claims, next_action="check logs", confidence="medium"):
    return {"answer": {"claims": list(claims), "next_action": next_action,
                       "confidence": confidence}}


def run(ai, target="demo", calls=None, **kw):
    calls = [] if calls is None else calls
    return triage("demo looks down", target, model=ai,
                  tools=fake_tools(calls), **kw)


class BaselineTests(unittest.TestCase):
    def test_first_look_before_the_ai(self):
        calls = []
        ai = FakeAI(answer())
        run(ai, calls=calls)
        self.assertEqual(calls, [("get_health", "demo"),
                                 ("get_deployment", "demo"),
                                 ("get_pods", "demo")])
        self.assertEqual([e["id"] for e in ai.seen[0]["evidence"]],
                         ["E1", "E2", "E3"])

    def test_state_comes_from_the_rules(self):
        r = run(FakeAI(answer({"text": "it is down", "cites": ["E1"]})))
        self.assertEqual(r["state"]["health"], "healthy")
        self.assertEqual(r["state"]["cluster"]["state"], "healthy")

    def test_unknown_target_raises_before_anything(self):
        calls = []
        with self.assertRaises(ValueError):
            run(FakeAI(answer()), target="staging", calls=calls)
        self.assertEqual(calls, [])


class AnswerTests(unittest.TestCase):
    def test_claims_are_checked(self):
        r = run(FakeAI(answer({"text": "restarted once", "cites": ["E3"]},
                              {"text": "a deploy did it", "cites": []},
                              {"text": "made up", "cites": ["E9"]})))
        self.assertEqual([c["text"] for c in r["claims"]], ["restarted once"])
        self.assertEqual(len(r["dropped_claims"]), 2)
        self.assertEqual(r["stopped_because"], "answered")
        self.assertEqual(r["next_action"], "check logs")
        self.assertEqual(r["ai_confidence"], "medium")

    def test_a_call_then_an_answer(self):
        calls = []
        r = run(FakeAI({"call": {"tool": "get_health", "target": "production"}},
                       answer({"text": "prod fine", "cites": ["E4"]})),
                calls=calls)
        self.assertEqual(calls[-1], ("get_health", "production"))
        self.assertEqual(r["tool_calls"], 1)
        self.assertEqual([c["text"] for c in r["claims"]], ["prod fine"])


class LimitTests(unittest.TestCase):
    def test_an_ai_that_never_stops(self):
        calls = []
        r = run(FakeAI(repeat={"call": {"tool": "get_pods", "target": "demo"}}),
                calls=calls)
        self.assertEqual(r["tool_calls"], 8)
        self.assertEqual(len(calls), 3 + 8)
        self.assertEqual(r["stopped_because"], "step_limit")
        self.assertEqual(r["claims"], [])

    def test_limit_can_be_set(self):
        r = run(FakeAI(repeat={"call": {"tool": "get_pods", "target": "demo"}}),
                max_steps=2)
        self.assertEqual(r["tool_calls"], 2)

    def test_garbage_replies_cannot_loop_forever(self):
        ai = FakeAI(repeat="nonsense")
        r = run(ai)
        self.assertEqual(len(ai.seen), 9)
        self.assertEqual(r["stopped_because"], "step_limit")


class BadCallTests(unittest.TestCase):
    def test_unknown_tool_is_rejected_and_not_run(self):
        calls = []
        r = run(FakeAI({"call": {"tool": "restart_pod", "target": "demo"}},
                       answer()), calls=calls)
        self.assertEqual(len(calls), 3)
        self.assertEqual(r["tool_calls"], 0)
        self.assertEqual(len(r["rejected_calls"]), 1)
        self.assertIn("restart_pod", r["rejected_calls"][0])

    def test_unknown_target_in_a_call_is_rejected(self):
        calls = []
        r = run(FakeAI({"call": {"tool": "get_pods", "target": "kube-system"}},
                       answer()), calls=calls)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(r["rejected_calls"]), 1)

    def test_ai_failure_stops_with_the_reason(self):
        r = run(FakeAI(RuntimeError("provider down")))
        self.assertEqual(r["stopped_because"], "model_error: RuntimeError")
        self.assertEqual(len(r["evidence"]), 3)

    def test_a_failing_tool_becomes_evidence(self):
        tools = fake_tools([])

        def broken(target):
            raise TimeoutError("slow")

        tools["get_pods"] = broken
        r = triage("x", "demo", model=FakeAI(answer()), tools=tools)
        self.assertEqual(r["evidence"][2]["result"], {"error": "TimeoutError"})
        self.assertEqual(r["state"]["cluster"]["state"], "unknown")


class WhatTheAISeesTests(unittest.TestCase):
    def test_business_name_never_reaches_the_ai(self):
        ai = FakeAI({"call": {"tool": "get_health", "target": "production"}},
                    answer())
        run(ai)
        for request in ai.seen:
            self.assertNotIn("ComfortLine", json.dumps(request))

    def test_unlisted_fields_are_hidden_too(self):
        ai = FakeAI(answer())
        run(ai)
        self.assertNotIn("new_field_from_the_server", json.dumps(ai.seen[0]))

    def test_useful_fields_still_reach_the_ai(self):
        ai = FakeAI(answer())
        run(ai)
        fields = ai.seen[0]["evidence"][0]["result"]["evidence"]["fields"]
        self.assertEqual(fields, {"status": "ok", "uptime_seconds": 100.0,
                                  "database": {"ok": True}})

    def test_the_local_report_keeps_everything(self):
        r = run(FakeAI(answer()))
        fields = r["evidence"][0]["result"]["evidence"]["fields"]
        self.assertEqual(fields["business"], "ComfortLine Heating and Air")

    def test_hiding_does_not_change_ids(self):
        ai = FakeAI(answer())
        run(ai)
        self.assertEqual([e["id"] for e in ai.seen[0]["evidence"]],
                         ["E1", "E2", "E3"])


if __name__ == "__main__":
    unittest.main()
