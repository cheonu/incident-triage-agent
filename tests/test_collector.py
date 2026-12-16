"""Unit 1 tests. Every response is fake: no test touches the network."""

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collector import assess, collect  # noqa: E402

URL = "https://cananswer.ca/healthz"

HEALTHY = {
    "status": "ok",
    "business": "ComfortLine Heating and Air",
    "timezone": "America/Toronto",
    "local_time": "2026-12-11T10:33:29",
    "uptime_seconds": 825202.9,
    "database": {"path": "/data/bookings.db", "ok": True, "bookings": 12},
    "voice": {"ready": True, "model": "int8", "voices": True},
    "sms": {"sent": 1, "failed": 0},
    "sessions": 1,
    "streams": 0,
}


class FakeResponse:
    def __init__(self, status=200, body=b""):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def opener_returning(response):
    def opener(request, timeout=None):
        return response
    return opener


def opener_raising(exc):
    def opener(request, timeout=None):
        raise exc
    return opener


def collect_payload(payload):
    body = json.dumps(payload).encode()
    return collect(URL, opener=opener_returning(FakeResponse(200, body)))


class CollectionTests(unittest.TestCase):
    def test_healthy_response_is_recorded_and_assessed_healthy(self):
        evidence = collect_payload(HEALTHY)
        self.assertEqual(evidence["http_status"], 200)
        self.assertIsNone(evidence["error"])
        self.assertIsNotNone(evidence["latency_ms"])
        self.assertTrue(evidence["collected_at"].endswith("Z"))
        self.assertEqual(evidence["fields"]["database"]["bookings"], 12)
        result = assess(evidence)
        self.assertEqual(result["state"], "healthy")
        self.assertIn("database.ok is True", result["reasons"])

    def test_internal_fields_are_not_copied_into_evidence(self):
        evidence = collect_payload(HEALTHY)
        self.assertNotIn("path", evidence["fields"]["database"])

    def test_degraded_database(self):
        payload = json.loads(json.dumps(HEALTHY))
        payload["database"]["ok"] = False
        result = assess(collect_payload(payload))
        self.assertEqual(result["state"], "degraded")
        self.assertEqual(result["reasons"], ["database.ok is False"])

    def test_voice_not_ready(self):
        payload = json.loads(json.dumps(HEALTHY))
        payload["voice"]["ready"] = False
        result = assess(collect_payload(payload))
        self.assertEqual(result["state"], "degraded")
        self.assertEqual(result["reasons"], ["voice.ready is False"])

    def test_two_problems_are_both_cited(self):
        payload = json.loads(json.dumps(HEALTHY))
        payload["database"]["ok"] = False
        payload["voice"]["ready"] = False
        result = assess(collect_payload(payload))
        self.assertEqual(result["state"], "degraded")
        self.assertEqual(len(result["reasons"]), 2)

    def test_http_500_is_down(self):
        error = urllib.error.HTTPError(
            URL, 500, "Internal Server Error", {}, io.BytesIO(b"boom"))
        evidence = collect(URL, opener=opener_raising(error))
        self.assertEqual(evidence["http_status"], 500)
        self.assertEqual(evidence["error"]["type"], "http_error")
        self.assertIsNone(evidence["fields"])
        self.assertEqual(assess(evidence)["state"], "down")

    def test_timeout_is_down_with_the_exact_error(self):
        evidence = collect(
            URL, opener=opener_raising(urllib.error.URLError("timed out")))
        self.assertIsNone(evidence["http_status"])
        self.assertEqual(evidence["error"]["type"], "network_error")
        self.assertIn("timed out", evidence["error"]["message"])
        result = assess(evidence)
        self.assertEqual(result["state"], "down")
        self.assertIn("timed out", result["reasons"][0])

    def test_connection_refused_is_down(self):
        evidence = collect(
            URL, opener=opener_raising(ConnectionRefusedError("refused")))
        self.assertEqual(evidence["error"]["type"], "network_error")
        self.assertEqual(assess(evidence)["state"], "down")

    def test_malformed_json_is_unknown_not_down(self):
        evidence = collect(
            URL, opener=opener_returning(FakeResponse(200, b"<html>oops")))
        self.assertEqual(evidence["http_status"], 200)
        self.assertEqual(evidence["error"]["type"], "malformed_json")
        self.assertEqual(assess(evidence)["state"], "unknown")

    def test_missing_critical_field_is_unknown(self):
        payload = json.loads(json.dumps(HEALTHY))
        del payload["voice"]
        result = assess(collect_payload(payload))
        self.assertEqual(result["state"], "unknown")
        self.assertIn("voice.ready", result["reasons"][0])

    def test_historical_sms_failures_do_not_degrade(self):
        # sms.failed is a cumulative counter since boot, not a live signal.
        payload = json.loads(json.dumps(HEALTHY))
        payload["sms"]["failed"] = 3
        self.assertEqual(assess(collect_payload(payload))["state"], "healthy")


if __name__ == "__main__":
    unittest.main()
