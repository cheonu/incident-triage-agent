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
                         ("6/6", "5/5", "5/5"))
        self.assertEqual(s["dropped_claims"], 0)

    def test_a_guessing_ai_scores_zero_and_its_claims_are_dropped(self):
        scores = [evals.run_case(c, GuessingAI())["score"] for c in evals.CASES]
        s = evals.summary(scores)
        self.assertEqual((s["cited_fault"], s["named_fault"]), ("0/5", "0/5"))
        self.assertEqual(s["dropped_claims"], 6)
        self.assertEqual(s["rules_correct"], "6/6")

    def test_cases_never_touch_the_cluster(self):
        for case in evals.CASES:
            tools = evals.tools_for(case)
            self.assertEqual(sorted(tools),
                             ["get_deployment", "get_health", "get_pods"])
            tools["get_pods"]("demo")["result"]["pods"].clear()
            self.assertTrue(tools["get_pods"]("demo")["result"]["pods"])

    def test_no_real_client_names_in_cases(self):
        import json
        for case in evals.CASES:
            text = json.dumps({n: f("demo") for n, f in evals.tools_for(case).items()})
            for name in ("ComfortLine", "Brantford", "cananswer.ca"):
                self.assertNotIn(name, text)


if __name__ == "__main__":
    unittest.main()
