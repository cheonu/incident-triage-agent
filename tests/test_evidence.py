"""Evidence log tests."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from citations import check_citations  # noqa: E402
from evidence import EvidenceLog  # noqa: E402


class EvidenceLogTests(unittest.TestCase):
    def test_ids_go_up_in_order(self):
        log = EvidenceLog()
        self.assertEqual(log.add("get_health", "demo", {"state": "healthy"}), "E1")
        self.assertEqual(log.add("get_pods", "demo", {"pod_count": 1}), "E2")
        self.assertEqual(log.add("get_health", "production", {}), "E3")
        self.assertEqual(log.ids(), ["E1", "E2", "E3"])

    def test_starts_empty(self):
        self.assertEqual(EvidenceLog().ids(), [])

    def test_stores_what_was_given(self):
        log = EvidenceLog()
        log.add("get_pods", "demo", {"pod_count": 1})
        self.assertEqual(log.items(), [{"id": "E1", "tool": "get_pods",
                                        "target": "demo",
                                        "result": {"pod_count": 1}}])

    def test_no_way_to_remove(self):
        log = EvidenceLog()
        for name in ("remove", "pop", "delete", "clear"):
            self.assertFalse(hasattr(log, name), name)

    def test_changing_a_copy_does_not_change_the_log(self):
        log = EvidenceLog()
        result = {"pod_count": 1}
        log.add("get_pods", "demo", result)
        result["pod_count"] = 99                 # the caller's dict
        log.items()[0]["result"]["pod_count"] = 7  # a copy handed out
        self.assertEqual(log.items()[0]["result"], {"pod_count": 1})

    def test_works_with_the_citation_checker(self):
        log = EvidenceLog()
        log.add("get_health", "demo", {})
        log.add("get_pods", "demo", {})
        result = check_citations([{"text": "a", "cites": ["E2"]},
                                  {"text": "b", "cites": ["E3"]}], log.ids())
        self.assertEqual([c["text"] for c in result["kept"]], ["a"])


if __name__ == "__main__":
    unittest.main()
