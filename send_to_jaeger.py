"""Send recorded trace files to a local Jaeger, so they show in its web page.

  python3 send_to_jaeger.py                 # every file in runs/traces
  python3 send_to_jaeger.py --file runs/traces/2026-12-25.jsonl

Jaeger takes traces in OTLP, OpenTelemetry's network format. Our files hold
the same spans in the file format, so this script rearranges each span into
OTLP's layout and posts it to Jaeger's OTLP door on this Mac only.
Standard library only. Read-only for the trace files.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

TRACE_DIR = Path(__file__).resolve().parent / "runs" / "traces"
JAEGER_OTLP = "http://127.0.0.1:4318/v1/traces"


def nanos(iso: str) -> str:
    """'2026-12-24T23:29:11.736849Z' as nanoseconds since 1970, as text."""
    moment = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return str(int(moment.timestamp() * 1_000_000) * 1000)


def otlp_value(value: Any) -> dict[str, Any]:
    """One attribute value in OTLP's tagged form."""
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": str(value)}


def otlp_attributes(attributes: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": otlp_value(v)} for k, v in attributes.items()]


def otlp_span(span: dict[str, Any]) -> dict[str, Any]:
    """One span from our file format, rearranged into OTLP's layout."""
    out = {
        "traceId": span["context"]["trace_id"].removeprefix("0x"),
        "spanId": span["context"]["span_id"].removeprefix("0x"),
        "name": span["name"],
        "kind": 1,                                   # INTERNAL
        "startTimeUnixNano": nanos(span["start_time"]),
        "endTimeUnixNano": nanos(span["end_time"]),
        "attributes": otlp_attributes(span.get("attributes") or {}),
    }
    if span.get("parent_id"):
        out["parentSpanId"] = span["parent_id"].removeprefix("0x")
    return out


def otlp_payload(spans: list[dict[str, Any]]) -> dict[str, Any]:
    """All spans of one file, grouped under their service, ready to post."""
    resource = (spans[0].get("resource") or {}).get("attributes") or {}
    return {"resourceSpans": [{
        "resource": {"attributes": otlp_attributes(resource)},
        "scopeSpans": [{"scope": {"name": "canswer-triage"},
                        "spans": [otlp_span(s) for s in spans]}]}]}


def post(payload: dict[str, Any], *, url: str = JAEGER_OTLP,
         opener: Callable[..., Any] = urllib.request.urlopen) -> int:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json"})
    with opener(request, timeout=10) as response:
        return response.status


def main(argv: list[str] | None = None, *, trace_dir: Path = TRACE_DIR,
         opener: Callable[..., Any] = urllib.request.urlopen) -> int:
    parser = argparse.ArgumentParser(description="Send trace files to Jaeger.")
    parser.add_argument("--file", type=Path)
    args = parser.parse_args(argv)
    files = [args.file] if args.file else sorted(trace_dir.glob("*.jsonl"))
    if not files:
        print(f"no trace files in {trace_dir}", file=sys.stderr)
        return 1
    for path in files:
        spans = [json.loads(line) for line in path.read_text().splitlines()
                 if line.strip()]
        if not spans:
            continue
        try:
            status = post(otlp_payload(spans), opener=opener)
        except (urllib.error.URLError, OSError) as exc:
            print(f"could not reach Jaeger at {JAEGER_OTLP}: {exc}. "
                  "Is it running?", file=sys.stderr)
            return 2
        runs = len({s["context"]["trace_id"] for s in spans})
        print(f"{path.name}: sent {len(spans)} spans from {runs} run(s), "
              f"Jaeger said {status}")
    print("Open http://localhost:16686, choose service canswer-triage, "
          "then Find Traces.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
