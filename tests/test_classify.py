"""Unit 2a tests, step two: classify_line. Fake records only."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from log_reader import classify_line, parse_line  # noqa: E402

TS = "2026-12-11T15:33:29.123456789Z"
PREFIX = TS + " 2026-12-11 10:33:29.123 | "


def record(message, level="INFO"):
    return {"parsed": True, "timestamp": TS, "level": level,
            "source": "a:b:1", "message": message, "status": None}


def access(status):
    return {"parsed": True, "timestamp": TS, "level": "INFO",
            "source": "uvicorn.access",
            "message": f"GET /healthz {status}", "status": status}


def dropped(reason, timestamp=TS):
    return {"keep": False, "reason": reason, "timestamp": timestamp}


class ClassifyLineTests(unittest.TestCase):
    def test_caller_line_dropped(self):
        msg = "caller: my name is John and my number is 519-555-0148"
        self.assertEqual(classify_line(record(msg)), dropped("conversation"))

    def test_assistant_line_dropped(self):
        self.assertEqual(classify_line(record("assistant: XXX")),
                         dropped("conversation"))

    def test_interim_caller_line_dropped(self):
        msg = "caller (interim, unconfirmed): XXX"
        self.assertEqual(classify_line(record(msg)), dropped("conversation"))

    def test_case_and_leading_space(self):
        self.assertEqual(classify_line(record("  Caller: XXX")),
                         dropped("conversation"))

    def test_lookalikes_are_kept(self):
        for msg in ("callerid lookup failed", "assistant_ready: true"):
            result = classify_line(record(msg, "ERROR"))
            self.assertEqual(result, {"keep": True, "reason": None,
                                      "timestamp": TS})

    def test_normal_error_kept(self):
        result = classify_line(record("database connection refused", "ERROR"))
        self.assertTrue(result["keep"])

    def test_unparsed_dropped_with_timestamp(self):
        unparsed = parse_line(TS + " Traceback (most recent call last):")
        self.assertEqual(classify_line(unparsed), dropped("unparseable"))

    def test_unparsed_without_timestamp(self):
        self.assertEqual(classify_line(parse_line("junk")),
                         dropped("unparseable", None))

    def test_decision_carries_no_message_text(self):
        result = classify_line(record("caller: John 519-555-0148"))
        self.assertNotIn("John", str(result))
        self.assertNotIn("519", str(result))

    def test_shape_never_changes(self):
        for rec in (record("caller: x"), record("ok"), parse_line("")):
            self.assertEqual(set(classify_line(rec)),
                             {"keep", "reason", "timestamp"})


class AccessClassifyTests(unittest.TestCase):
    def test_2xx_dropped_as_access_ok(self):
        for status in (200, 204, 299):
            self.assertEqual(classify_line(access(status)),
                             dropped("access_ok"))

    def test_non_2xx_kept(self):
        for status in (199, 301, 403, 404, 500, 503):
            self.assertTrue(classify_line(access(status))["keep"], status)

    def test_loguru_line_without_status_unaffected(self):
        self.assertTrue(classify_line(record("GET /healthz 200"))["keep"])


if __name__ == "__main__":
    unittest.main()
