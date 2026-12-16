"""Unit 2a tests, step four: read_logs. Fake lines only, no cluster."""
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from log_reader import read_logs  # noqa: E402

NOW = "2026-12-11T16:00:00Z"
KEYS = {"collected_at", "tail_cap", "byte_cap", "lines_read",
        "lines_beyond_cap", "kept", "dropped", "dropped_by_reason",
        "masks_applied", "lines_cut_by_byte_cap"}


def ts(i):
    return f"2026-12-11T15:33:{i:02d}Z"


def line(i, message, level="INFO"):
    return f"{ts(i)} 2026-12-11 10:33:{i:02d}.123 | {level:<8} | a:b:1 - {message}"


def run(lines, **kw):
    return read_logs(lines, collected_at=NOW, **kw)


def invariant(record):
    return record["lines_read"] == (
        record["lines_beyond_cap"] + len(record["kept"])
        + len(record["dropped"]) + record["lines_cut_by_byte_cap"])


class ReadLogsTests(unittest.TestCase):
    def test_empty_input(self):
        r = run([])
        self.assertEqual(set(r), KEYS)
        self.assertEqual((r["kept"], r["dropped"], r["dropped_by_reason"]),
                         ([], [], {}))
        self.assertEqual((r["lines_read"], r["masks_applied"]), (0, 0))

    def test_echoes_inputs(self):
        r = run([line(1, "ok")], tail_cap=7, byte_cap=99)
        self.assertEqual((r["collected_at"], r["tail_cap"], r["byte_cap"]),
                         (NOW, 7, 99))

    def test_fewer_lines_than_cap(self):
        r = run([line(1, "a"), line(2, "b")])
        self.assertEqual((r["lines_read"], r["lines_beyond_cap"]), (2, 0))
        self.assertEqual([k["message"] for k in r["kept"]], ["a", "b"])

    def test_tail_cap_keeps_newest(self):
        r = run([line(i, f"m{i}") for i in range(1, 6)], tail_cap=3)
        self.assertEqual(r["lines_read"], 5)
        self.assertEqual(r["lines_beyond_cap"], 2)
        self.assertEqual([k["timestamp"] for k in r["kept"]],
                         [ts(3), ts(4), ts(5)])

    def test_tail_cap_zero_reads_nothing(self):
        r = run([line(1, "a"), line(2, "b")], tail_cap=0)
        self.assertEqual((r["kept"], r["lines_beyond_cap"]), ([], 2))

    def test_negative_caps_raise(self):
        with self.assertRaises(ValueError):
            run([], tail_cap=-1)
        with self.assertRaises(ValueError):
            run([], byte_cap=-1)

    def test_kept_entries_have_only_four_keys(self):
        r = run([line(1, "ok")])
        self.assertEqual(set(r["kept"][0]),
                         {"timestamp", "level", "source", "message"})

    def test_dropped_entries_have_only_reason_and_timestamp(self):
        r = run([line(1, "caller: XXX"), "junk"])
        for d in r["dropped"]:
            self.assertEqual(set(d), {"reason", "timestamp"})
        self.assertEqual(r["dropped"][1], {"reason": "unparseable",
                                           "timestamp": None})

    def test_all_dropped(self):
        r = run([line(1, "caller: XXX"), line(2, "assistant: XXX")])
        self.assertEqual(r["kept"], [])
        self.assertEqual(r["dropped_by_reason"], {"conversation": 2})
        self.assertEqual(r["masks_applied"], 0)

    def test_caller_line_leaves_nothing_behind(self):
        text = "caller: my name is John and my number is 519-555-0148"
        dumped = json.dumps(run([line(1, text)]))
        for secret in ("John", "519", "0148", "my name"):
            self.assertNotIn(secret, dumped)

    def test_masked_line_stored_without_digits(self):
        r = run([line(1, "SMS to 5195550148 failed", "ERROR")])
        self.assertEqual(r["kept"][0]["message"], "SMS to *** failed")
        self.assertEqual(r["masks_applied"], 1)
        self.assertNotIn("5195550148", json.dumps(r))

    def test_dropped_lines_are_never_masked(self):
        r = run([line(1, "caller: 5195550148")])
        self.assertEqual(r["masks_applied"], 0)

    def test_byte_cap_cuts_oldest_first(self):
        lines = [line(1, "a" * 10), line(2, "b" * 10), line(3, "c" * 10)]
        r = run(lines, byte_cap=25)
        self.assertEqual([k["message"][0] for k in r["kept"]], ["b", "c"])
        self.assertEqual(r["lines_cut_by_byte_cap"], 1)

    def test_byte_cap_boundary_is_inclusive(self):
        lines = [line(1, "a" * 10), line(2, "b" * 10)]
        r = run(lines, byte_cap=20)
        self.assertEqual((len(r["kept"]), r["lines_cut_by_byte_cap"]), (2, 0))

    def test_byte_cap_counts_bytes_not_characters(self):
        r = run([line(1, "\u00e9" * 10)], byte_cap=15)  # 10 chars, 20 bytes
        self.assertEqual((r["kept"], r["lines_cut_by_byte_cap"]), ([], 1))

    def test_byte_cap_smaller_than_any_message(self):
        r = run([line(1, "hello"), line(2, "world")], byte_cap=2)
        self.assertEqual((r["kept"], r["lines_cut_by_byte_cap"]), ([], 2))

    def test_mask_on_cut_line_is_not_counted(self):
        lines = [line(1, "SMS to 5195550148 failed"), line(2, "ok")]
        r = run(lines, byte_cap=10)
        self.assertEqual([k["message"] for k in r["kept"]], ["ok"])
        self.assertEqual(r["masks_applied"], 0)

    def test_mask_on_surviving_line_is_counted(self):
        lines = [line(1, "ok"), line(2, "SMS to 5195550148 failed")]
        r = run(lines, byte_cap=20)
        self.assertEqual(r["masks_applied"], 1)

    def test_dropped_by_reason_sums_to_dropped(self):
        r = run([line(1, "caller: x"), line(2, "assistant: y"), "junk",
                 line(3, "ok")])
        self.assertEqual(r["dropped_by_reason"],
                         {"conversation": 2, "unparseable": 1})
        self.assertEqual(sum(r["dropped_by_reason"].values()),
                         len(r["dropped"]))

    def test_invariant_on_mixed_run(self):
        lines = [line(1, "old " + "x" * 30), line(2, "caller: John"),
                 "junk", line(3, "SMS to 5195550148 failed"),
                 line(4, "database refused"), line(5, "ok")]
        for tail_cap in (0, 2, 4, 100):
            for byte_cap in (0, 10, 40, 32_768):
                r = run(lines, tail_cap=tail_cap, byte_cap=byte_cap)
                self.assertTrue(invariant(r), (tail_cap, byte_cap, r))

    def test_output_is_json_serializable(self):
        json.dumps(run([line(1, "ok"), line(2, "caller: x")]))


if __name__ == "__main__":
    unittest.main()
