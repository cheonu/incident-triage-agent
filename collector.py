"""Unit 1: read-only evidence collector for the CanAnswer incident triage agent.

This module does exactly two things, kept deliberately separate:

1. Collection: fetch a health endpoint and record what was observed.
2. Assessment: turn that recorded evidence into a deterministic state.

There is no model call, no MCP server, and no write to CanAnswer here.
Those are later units. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

DEFAULT_TARGETS = [
    "https://cananswer.ca/healthz",
    "https://demo.cananswer.ca/healthz",
]

# Only these fields are copied out of a health response. An allowlist means
# a new internal field on the server (for example a filesystem path) cannot
# silently leak into evidence files.
TOP_LEVEL_FIELDS = ("status", "business", "timezone", "local_time",
                    "uptime_seconds", "sessions", "streams")
NESTED_FIELDS = {
    "database": ("ok", "bookings", "jobber_failed"),
    "voice": ("ready", "model", "voices"),
    "sms": ("sent", "failed"),
    "email": ("sent", "failed"),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _allowlisted(payload: Any) -> dict[str, Any] | None:
    """Copy only known fields from a parsed JSON object, else None."""
    if not isinstance(payload, dict):
        return None
    fields: dict[str, Any] = {}
    for key in TOP_LEVEL_FIELDS:
        if key in payload:
            fields[key] = payload[key]
    for section, keys in NESTED_FIELDS.items():
        value = payload.get(section)
        if isinstance(value, dict):
            fields[section] = {k: value[k] for k in keys if k in value}
    return fields


def collect(url: str, timeout: float = 5.0,
            opener: Callable[..., Any] = urllib.request.urlopen) -> dict[str, Any]:
    """Fetch one health endpoint and return an evidence record.

    The record always has the same shape, success or failure, so later
    units never have to guess which keys exist. `opener` is injectable so
    tests can supply fake responses without touching the network.
    """
    evidence: dict[str, Any] = {
        "url": url,
        "collected_at": _utc_now(),
        "latency_ms": None,
        "http_status": None,
        "fields": None,
        "error": None,
    }
    request = urllib.request.Request(
        url, headers={"User-Agent": "incident-triage-agent/0.1 (read-only)"})
    start = time.monotonic()
    try:
        with opener(request, timeout=timeout) as response:
            evidence["http_status"] = response.status
            body = response.read()
    except urllib.error.HTTPError as exc:
        # The server answered, with an error status. That is evidence too.
        evidence["http_status"] = exc.code
        evidence["error"] = {"type": "http_error",
                             "message": f"HTTP {exc.code} {exc.reason}"}
        evidence["latency_ms"] = round((time.monotonic() - start) * 1000, 1)
        return evidence
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        evidence["error"] = {"type": "network_error", "message": str(exc)}
        evidence["latency_ms"] = round((time.monotonic() - start) * 1000, 1)
        return evidence
    evidence["latency_ms"] = round((time.monotonic() - start) * 1000, 1)

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        evidence["error"] = {"type": "malformed_json", "message": str(exc)}
        return evidence

    fields = _allowlisted(payload)
    if fields is None:
        evidence["error"] = {"type": "malformed_json",
                             "message": "health response was not a JSON object"}
        return evidence
    evidence["fields"] = fields
    return evidence


def assess(evidence: dict[str, Any]) -> dict[str, Any]:
    """Derive a health state from evidence alone. No network, no model.

    States:
      healthy   200, status ok, database ok, voice ready
      degraded  answering, but a named subsystem reports a problem
      down      unreachable, or the server returned a 5xx
      unknown   answered in a way we cannot honestly interpret

    Every reason cites the field it came from, so a reader can check the
    conclusion against the evidence without trusting this function.
    """
    error = evidence.get("error")
    status_code = evidence.get("http_status")
    fields = evidence.get("fields")

    if error and error["type"] == "network_error":
        return {"state": "down",
                "reasons": [f"fetch failed: {error['message']}"]}
    if status_code is not None and status_code >= 500:
        return {"state": "down", "reasons": [f"http_status is {status_code}"]}
    if error and error["type"] == "malformed_json":
        return {"state": "unknown",
                "reasons": [f"http_status is {status_code} but the body "
                            f"was not usable JSON: {error['message']}"]}
    if status_code != 200 or not isinstance(fields, dict):
        return {"state": "unknown",
                "reasons": [f"http_status is {status_code}, expected 200 "
                            "with a JSON body"]}

    missing = [name for name, present in (
        ("status", "status" in fields),
        ("database.ok", "ok" in fields.get("database", {})),
        ("voice.ready", "ready" in fields.get("voice", {})),
    ) if not present]
    if missing:
        return {"state": "unknown",
                "reasons": [f"critical field missing: {name}"
                            for name in missing]}

    problems = []
    if fields["status"] != "ok":
        problems.append(f"status is {fields['status']!r}, expected 'ok'")
    if fields["database"]["ok"] is not True:
        problems.append(f"database.ok is {fields['database']['ok']!r}")
    if fields["voice"]["ready"] is not True:
        problems.append(f"voice.ready is {fields['voice']['ready']!r}")
    if problems:
        return {"state": "degraded", "reasons": problems}

    return {"state": "healthy",
            "reasons": ["http_status is 200", "status is 'ok'",
                        "database.ok is True", "voice.ready is True"]}


def run(urls: list[str], timeout: float = 5.0) -> dict[str, Any]:
    """Collect and assess each target, in order, into one document."""
    results = []
    for url in urls:
        evidence = collect(url, timeout=timeout)
        results.append({"evidence": evidence, "assessment": assess(evidence)})
    return {"schema_version": 1, "collected_at": _utc_now(), "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Collect read-only health evidence for CanAnswer.")
    parser.add_argument("--url", action="append", dest="urls",
                        help="Health endpoint to check. Repeatable. "
                             "Defaults to both CanAnswer hosts.")
    parser.add_argument("--timeout", type=float, default=5.0,
                        help="Per-request timeout in seconds (default 5).")
    parser.add_argument("--output", type=Path,
                        help="Also write the evidence JSON to this path.")
    args = parser.parse_args(argv)

    document = run(args.urls or DEFAULT_TARGETS, timeout=args.timeout)
    text = json.dumps(document, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    # Exit 0 only when every target is healthy, so a scheduler or a later
    # unit can branch on the code without parsing the JSON first.
    healthy = all(r["assessment"]["state"] == "healthy"
                  for r in document["results"])
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
