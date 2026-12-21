"""Unit 2a tests, step one: parse_line. Every line is fake: no cluster."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from log_reader import parse_line  # noqa: E402

KEYS = {"parsed", "timestamp", "level", "source", "message", "status"}
PREFIX = "2026-12-11T15:33:29.123456789Z 2026-12-11 10:33:29.123 | "


def unparsed(timestamp):
    return {"parsed": False, "timestamp": timestamp, "level": None,
            "source": None, "message": None, "status": None}


class ParseLineTests(unittest.TestCase):
    def test_good_line(self):
        line = PREFIX + "INFO     | app.main:startup:42 - server ready"
        self.assertEqual(parse_line(line), {
            "parsed": True,
            "timestamp": "2026-12-11T15:33:29.123456789Z",
            "level": "INFO",
            "source": "app.main:startup:42",
            "message": "server ready",
            "status": None})

    def test_message_keeps_its_own_separators(self):
        line = PREFIX + "ERROR    | app.main:x:7 - a | b - c"
        result = parse_line(line)
        self.assertEqual(result["message"], "a | b - c")
        self.assertEqual(result["source"], "app.main:x:7")

    def test_conversation_line_still_parses(self):
        # Parsing does not judge content. Classification is the next step.
        line = PREFIX + "INFO     | pipeline.llm_brain:run:96 - caller: XXX"
        self.assertTrue(parse_line(line)["parsed"])

    def test_empty_line(self):
        self.assertEqual(parse_line(""), unparsed(None))

    def test_no_kubectl_timestamp(self):
        line = "2026-12-11 10:33:29.123 | INFO     | a:b:1 - hello"
        self.assertEqual(parse_line(line), unparsed(None))

    def test_no_z(self):
        line = "2026-12-11T15:33:29.12345 2026-12-11 10:33:29.123 | INFO     | a:b:1 - hello"

        result = parse_line(line)
        self.assertEqual(
            result,
            {
                "parsed": False,
                "timestamp": None,
                "level": None,
                "source": None,
                "message": None,
                "status": None,
            },
        )

    def test_traceback_continuation_keeps_only_timestamp(self):
        line = "2026-12-11T15:33:29Z Traceback (most recent call last):"
        result = parse_line(line)
        self.assertEqual(result, unparsed("2026-12-11T15:33:29Z"))
        self.assertNotIn("Traceback", str(result))

    def test_unknown_level(self):
        line = PREFIX + "LOUD     | a:b:1 - hello"
        self.assertFalse(parse_line(line)["parsed"])

    def test_missing_message_separator(self):
        line = PREFIX + "INFO     | a:b:1 hello"
        self.assertFalse(parse_line(line)["parsed"])

    def test_timestamp_not_utc(self):
        line = "2026-12-11T10:33:29-05:00 2026-12-11 10:33:29.123 | " \
               "INFO     | a:b:1 - hello"
        self.assertEqual(parse_line(line), unparsed(None))

    def test_shape_never_changes(self):
        for line in ("", "junk", PREFIX + "INFO     | a:b:1 - ok"):
            self.assertEqual(set(parse_line(line)), KEYS)


ACCESS = "2026-12-16T15:59:01.123456789Z INFO:     10.42.0.1:54321 - "


class AccessLineTests(unittest.TestCase):
    """uvicorn access lines: method, path, status kept; client never."""

    def test_access_line_parses(self):
        line = ACCESS + '"GET /healthz HTTP/1.1" 200 OK'
        self.assertEqual(parse_line(line), {
            "parsed": True,
            "timestamp": "2026-12-16T15:59:01.123456789Z",
            "level": "INFO",
            "source": "uvicorn.access",
            "message": "GET /healthz 200",
            "status": 200})

    def test_status_is_an_int(self):
        line = ACCESS + '"HEAD /healthz HTTP/1.1" 503 Service Unavailable'
        r = parse_line(line)
        self.assertEqual((r["status"], r["message"]),
                         (503, "HEAD /healthz 503"))

    def test_client_address_never_stored(self):
        r = parse_line(ACCESS + '"GET /healthz HTTP/1.1" 200 OK')
        self.assertNotIn("10.42", str(r))
        self.assertNotIn("54321", str(r))

    def test_query_string_cut(self):
        r = parse_line(ACCESS + '"POST /voice?From=%2B15195550148 HTTP/1.1" '
                       '403 Forbidden')
        self.assertEqual(r["message"], "POST /voice 403")
        self.assertNotIn("5195550148", str(r))

    def test_warning_level_kept(self):
        line = ("2026-12-16T15:59:01Z WARNING:  10.42.0.1:1 - "
                '"GET / HTTP/1.1" 404 Not Found')
        self.assertEqual(parse_line(line)["level"], "WARNING")

    def test_malformed_access_lines_unparsed(self):
        for rest in ('"GET /healthz HTTP/1.1"',          # no status
                     '"GET /healthz HTTP/1.1" 20000 OK',  # not 3 digits
                     '"GET /healthz HTTP/1.1" abc OK',
                     'GET /healthz HTTP/1.1 200 OK'):     # no quotes
            r = parse_line(ACCESS + rest)
            self.assertFalse(r["parsed"], rest)
            self.assertEqual(r["timestamp"], "2026-12-16T15:59:01.123456789Z")

    def test_loguru_status_stays_none(self):
        # A number that looks like a status inside a loguru message is not
        # a status. Nobody infers it.
        r = parse_line(PREFIX + "ERROR    | app.main:x:7 - upstream gave 503")
        self.assertTrue(r["parsed"])
        self.assertIsNone(r["status"])


if __name__ == "__main__":
    unittest.main()
