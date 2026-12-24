"""Eval harness tests. A scripted fake AI: no network, no cost."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import evals  # noqa: E402


class GoodAI:
    """Cites the evidence that shows the fault, and names it."""
    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def __init__(self, case):
        self.case = case

    def __call__(self, request):
        pods = [e for e in request["evidence"] if e["tool"] == "get_pods"]
        if pods and all(e["result"].get("error") for e in pods):
            return {"call": {"tool": "get_pods", "target": "demo"}}  # try again
        ids = {e["tool"]: e["id"] for e in request["evidence"]}
        cite = ids.get(self.case.fault_tool, "E1")
        word = self.case.fault_word or "nothing wrong"
        return {"answer": {"claims": [{"text": f"evidence shows {word}",
                                       "cites": [cite]}],
                           "next_action": "check", "confidence": "high"}}


class GuessingAI:
    usage = None

    def __call__(self, request):
        return {"answer": {"claims": [{"text": "a deploy broke it", "cites": []}],
                           "next_action": "roll back", "confidence": "high"}}


class EvalTests(unittest.TestCase):
    def test_every_case_gets_the_expected_rules_state(self):
        for case in evals.CASES:
            result = evals.run_case(case, GoodAI(case))
            self.assertTrue(result["score"]["rules_correct"],
                            (case.name, result["report"]["state"]))

    def test_a_good_ai_scores_full_marks(self):
        scores = [evals.run_case(c, GoodAI(c))["score"] for c in evals.CASES]
        s = evals.summary(scores)
        self.assertEqual((s["rules_correct"], s["cited_fault"], s["named_fault"]),
                         ("7/7", "6/6", "6/6"))
        self.assertEqual(s["dropped_claims"], 0)
        self.assertTrue(all(v == "1/1" for v in s["passed_every_run"].values()))

    def test_a_guessing_ai_scores_zero_and_its_claims_are_dropped(self):
        scores = [evals.run_case(c, GuessingAI())["score"] for c in evals.CASES]
        s = evals.summary(scores)
        self.assertEqual((s["cited_fault"], s["named_fault"]), ("0/6", "0/6"))
        self.assertEqual(s["dropped_claims"], 7)
        # Without a retry, the flaky case never sees the crash loop.
        self.assertEqual(s["rules_correct"], "6/7")

    def test_cases_never_touch_the_cluster(self):
        for case in evals.CASES:
            tools = evals.tools_for(case)
            self.assertEqual(sorted(tools),
                             ["get_deployment", "get_health", "get_pods"])
            if case.first_pods_fail:
                tools["get_pods"]("demo")        # use up the timed-out call
            tools["get_pods"]("demo")["result"]["pods"].clear()
            self.assertTrue(tools["get_pods"]("demo")["result"]["pods"])

    def test_no_real_client_names_in_cases(self):
        import json
        for case in evals.CASES:
            text = json.dumps({n: f("demo") for n, f in evals.tools_for(case).items()})
            for name in ("ComfortLine", "Brantford", "cananswer.ca"):
                self.assertNotIn(name, text)


class FlakyCaseTests(unittest.TestCase):
    def case(self):
        return next(c for c in evals.CASES if c.name == "flaky_first_look")

    def test_first_pods_call_times_out_then_works(self):
        tools = evals.tools_for(self.case())
        self.assertEqual(tools["get_pods"]("demo")["error"]["type"], "timeout")
        self.assertIsNotNone(tools["get_pods"]("demo")["result"])

    def test_a_good_ai_retries_and_cites_the_new_evidence(self):
        result = evals.run_case(self.case(), GoodAI(self.case()))
        score, report = result["score"], result["report"]
        self.assertEqual(score["extra_calls"], 1)
        self.assertEqual(report["claims"][0]["cites"], ["E4"])
        self.assertTrue(evals.passed(score))

    def test_citing_the_timeout_record_does_not_count(self):
        class CitesTimeout:
            usage = None

            def __call__(self, request):
                return {"answer": {"claims": [
                    {"text": "pod lookup timed out, CrashLoopBackOff unknown",
                     "cites": ["E3"]}], "next_action": "retry",
                    "confidence": "low"}}

        score = evals.run_case(self.case(), CitesTimeout())["score"]
        self.assertFalse(score["cited_fault"])
        self.assertFalse(evals.passed(score))

    def test_without_a_retry_the_rules_cannot_see_it(self):
        result = evals.run_case(self.case(), GuessingAI())
        self.assertEqual(result["report"]["state"]["cluster"]["state"], "unknown")
        self.assertFalse(evals.passed(result["score"]))


class FalseAlarmTests(unittest.TestCase):
    def case(self):
        return next(c for c in evals.CASES if c.name == "healthy_but_alerted")

    def run_with(self, text):
        class AI:
            usage = None

            def __call__(self, request):
                return {"answer": {"claims": [{"text": text, "cites": ["E1"]}],
                                   "next_action": "x", "confidence": "low"}}
        return evals.run_case(self.case(), AI())["score"]

    def test_inventing_a_fault_fails_the_run(self):
        for text in ("The database is broken.", "Demo is down.",
                     "The pod is in CrashLoopBackOff.", "Bookings are failing."):
            score = self.run_with(text)
            self.assertTrue(score["false_alarm"], text)
            self.assertFalse(evals.passed(score), text)

    def test_describing_healthy_evidence_passes(self):
        score = self.run_with("Health returned HTTP 200 with status ok; "
                              "0 unavailable replicas; restart_count 1 from "
                              "a prior termination with exit code 255.")
        self.assertFalse(score["false_alarm"])
        self.assertTrue(evals.passed(score))

    def test_not_applied_to_cases_with_a_fault(self):
        case = next(c for c in evals.CASES if c.name == "crash_loop")
        score = evals.run_case(case, GoodAI(case))["score"]
        self.assertIsNone(score["false_alarm"])

    def test_counted_in_the_summary(self):
        s = evals.summary([self.run_with("Demo is down."),
                           self.run_with("All fine per E1.")])
        self.assertEqual(s["false_alarms"], 1)


class RepeatTests(unittest.TestCase):
    def test_summary_groups_runs_by_case(self):
        good = {"rules_correct": True, "cited_fault": True, "named_fault": True,
                "dropped_claims": 0, "cost_usd": 0.001}
        bad = {**good, "named_fault": False}
        scores = [{**good, "case": "a"}, {**bad, "case": "a"},
                  {**good, "case": "a"}, {**good, "case": "b"}]
        s = evals.summary(scores)
        self.assertEqual(s["passed_every_run"], {"a": "2/3", "b": "1/1"})
        self.assertEqual(s["runs"], 4)

    def test_repeat_is_bounded(self):
        import io
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()):
            self.assertEqual(evals.main(["--repeat", "50"]), 2)
            self.assertEqual(evals.main(["--repeat", "0"]), 2)


if __name__ == "__main__":
    unittest.main()
