"""Unit 2a tests, step three: mask_message. Fake text only."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from log_reader import mask_message  # noqa: E402

SID = "SM" + "0123456789abcdef" * 2
DIGIT_SID = "AC" + "12345678901234567890123456789012"


def masked(text, count):
    return {"text": text, "masks": count}


class MaskMessageTests(unittest.TestCase):
    def test_number_in_error_line(self):
        self.assertEqual(mask_message("SMS to +15195550148 failed"),
                         masked("SMS to *** failed", 1))

    def test_formatted_numbers(self):
        for number in ("(519) 555-0148", "519-555-0148", "+1 519 555 0148"):
            self.assertEqual(mask_message("call " + number + " dropped"),
                             masked("call *** dropped", 1))

    def test_two_numbers_both_replaced(self):
        self.assertEqual(
            mask_message("SMS to 5195550148 and 4165550199 failed"),
            masked("SMS to *** and *** failed", 2))

    def test_small_numbers_left_alone(self):
        for text in ("active=2", "port 8080", "latency 182.4 ms",
                     "stream closed, active=2"):
            self.assertEqual(mask_message(text), masked(text, 0))

    def test_sid_masked(self):
        self.assertEqual(mask_message(f"SMS sent, sid {SID}"),
                         masked("SMS sent, sid ***", 1))

    def test_sid_with_long_digit_run_is_one_mask(self):
        self.assertEqual(mask_message(f"sid {DIGIT_SID} ok"),
                         masked("sid *** ok", 1))

    def test_already_masked_number_loses_last_four(self):
        self.assertEqual(mask_message("SMS to ***0148 sent"),
                         masked("SMS to *** sent", 1))

    def test_git_sha_is_not_a_sid(self):
        text = "image tag " + "a" * 40
        self.assertEqual(mask_message(text), masked(text, 0))

    def test_over_masking_is_accepted_and_documented(self):
        # Dates and eight-digit IPs match the loose rule. The original is
        # recoverable from the pod log by timestamp.
        self.assertEqual(mask_message("booked 2026-12-11"),
                         masked("booked ***", 1))
        self.assertEqual(mask_message("pod ip 10.42.0.123"),
                         masked("pod ip ***", 1))

    def test_empty_and_plain_text(self):
        self.assertEqual(mask_message(""), masked("", 0))
        self.assertEqual(mask_message("database connection refused"),
                         masked("database connection refused", 0))

    def test_shape_never_changes(self):
        for text in ("", "plain", "to 5195550148"):
            self.assertEqual(set(mask_message(text)), {"text", "masks"})


if __name__ == "__main__":
    unittest.main()
