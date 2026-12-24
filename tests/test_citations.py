"""Citation checker tests. No model, no network."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from citations import check_citations  # noqa: E402

IDS = ["E1", "E2"]


class CitationTests(unittest.TestCase):
    def test_the_example(self):
        result = check_citations([
            {"text": "Demo restarted once, on 1 December.", "cites": ["E2"]},
            {"text": "The database is fine.", "cites": ["E1"]},
            {"text": "A deploy caused the restart.", "cites": []},
        ], IDS)
        self.assertEqual([c["text"] for c in result["kept"]],
                         ["Demo restarted once, on 1 December.",
                          "The database is fine."])
        self.assertEqual(result["dropped"],
                         [{"text": "A deploy caused the restart.",
                           "reason": "no citation"}])

    def test_unknown_id_is_dropped(self):
        result = check_citations([{"text": "x", "cites": ["E1", "E9"]}], IDS)
        self.assertEqual(result["kept"], [])
        self.assertIn("E9", result["dropped"][0]["reason"])

    def test_missing_cites_key(self):
        result = check_citations([{"text": "x"}], IDS)
        self.assertEqual(result["dropped"][0]["reason"], "no citation")

    def test_malformed_claims(self):
        for bad in ("just text", 7, None, {"cites": ["E1"]},
                    {"text": 5, "cites": ["E1"]}):
            result = check_citations([bad], IDS)
            self.assertEqual(result["kept"], [], repr(bad))
            self.assertEqual(result["dropped"][0]["reason"], "malformed claim")

    def test_answer_not_a_list(self):
        result = check_citations("everything is fine", IDS)
        self.assertEqual(result["kept"], [])

    def test_no_evidence_means_nothing_kept(self):
        result = check_citations([{"text": "x", "cites": ["E1"]}], [])
        self.assertEqual(result["kept"], [])

    def test_empty_text_is_dropped(self):
        # Your change: a claim with nothing in it says nothing.
        for text in ("", "   "):
            result = check_citations([{"text": text, "cites": ["E1"]}], IDS)
            self.assertEqual(result["kept"], [], repr(text))
            self.assertEqual(result["dropped"][0]["reason"], "empty claim")


if __name__ == "__main__":
    unittest.main()
