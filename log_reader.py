"""Unit 2a: read-only log reader for the CanAnswer incident triage agent.

Step one: parse one raw `kubectl logs --timestamps` line into a record.
Standard library only. No cluster, no model.

Needs Python 3.11 or newer: kubectl timestamps carry nine fractional
digits, and datetime.fromisoformat only accepts that from 3.11.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any


LEVELS = ("TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL")

ACCESS_PATTERN = re.compile(
    r'(?P<level>[A-Z]+):\s+\S+ - '
    r'"(?P<method>[A-Z]+) (?P<path>\S+) HTTP/[0-9.]+" '
    r'(?P<status>\d{3})(?:\s|$)'
)

def parse_line(line: str) -> dict[str, Any]:
    """Parse one log line. Always returns a dict with the same six keys.

    Two formats are recognized after the kubectl UTC timestamp:
      loguru:  <app time> | LEVEL | module:function:line - message
      uvicorn access:  LEVEL:  <client> - "METHOD /path HTTP/x" STATUS ...
    For access lines the client address is never stored, the query string
    is cut from the path, and status is an int. For loguru lines status is
    always None, even if a number appears in the message.

    Parsed:   {parsed: True, timestamp, level, source, message, status}
    Unparsed: {parsed: False, timestamp: kubectl UTC timestamp or None,
               level: None, source: None, message: None, status: None}

    Nothing from the text of an unparsed line is carried out.
    """

    def unparsed(timestamp: str | None = None) -> dict[str, Any]:
        return {
            "parsed": False,
            "timestamp": timestamp,
            "level": None,
            "source": None,
            "message": None,
            "status": None,
        }

    line = line.strip()
    if not line:
        return unparsed()

    parts = line.split(" ", 1)
    timestamp = parts[0]
    if not timestamp.endswith("Z"):
        return unparsed()
    try:
        datetime.fromisoformat(timestamp[:-1] + "+00:00")
    except ValueError:
        return unparsed()

    if len(parts) != 2:
        return unparsed(timestamp)
    match = ACCESS_PATTERN.match(parts[1])
    if match:
        level = match.group("level")
        if level not in LEVELS:
            return unparsed(timestamp)
        path = match.group("path").split("?", 1)[0]
        status = int(match.group("status"))
        return {
            "parsed": True,
            "timestamp": timestamp,
            "level": level,
            "source": "uvicorn.access",
            "message": f'{match.group("method")} {path} {status}',
            "status": status,
        }

    fields = parts[1].split(" | ", 2)
    if len(fields) != 3:
        return unparsed(timestamp)
    _app_time, level, remainder = fields
    level = level.strip()
    if level not in LEVELS:
        return unparsed(timestamp)
    source_and_message = remainder.split(" - ", 1)
    if len(source_and_message) != 2:
        return unparsed(timestamp)
    source, message = source_and_message

    return {
        "parsed": True,
        "timestamp": timestamp,
        "level": level,
        "source": source.strip(),
        "message": message.strip(),
        "status": None,
    }

CONVERSATION_PREFIXES = ("caller:", "caller (", "assistant:", "assistant (")


def classify_line(parsed: dict[str, Any]) -> dict[str, Any]:
    """Decide keep or drop for one record from parse_line.

    Always returns {keep, reason, timestamp}. A dropped line carries its
    reason and timestamp only, never any of its text.
      keep:  {keep: True,  reason: None,           timestamp}
      drop:  {keep: False, reason: "unparseable",  timestamp}
      drop:  {keep: False, reason: "conversation", timestamp}
    """
    def decision(keep: bool, reason: str | None) -> dict[str, Any]:
        return {"keep": keep, "reason": reason, "timestamp": parsed["timestamp"]}

    if not parsed["parsed"]:
        return decision(False, "unparseable")        
    if parsed["message"].strip().casefold().startswith(CONVERSATION_PREFIXES):
        return decision(False, "conversation") 
    if parsed["source"] == "uvicorn.access" and parsed["status"] in  range (200, 300):
        return decision(False, "access_ok")
    return decision(True, None) 

SID_PATTERN = re.compile(r"\b[A-Za-z]{2}[0-9a-fA-F]{32}\b")
MASKED_PATTERN = re.compile(r"\*{3}\d+")
LOOSE_PHONE_PATTERN = re.compile(r"[+(]?\d(?:[ \-.()]{0,2}\d){6,}")
MASK_PATTERNS: tuple = (SID_PATTERN, MASKED_PATTERN, LOOSE_PHONE_PATTERN)
MASK = "***"


def mask_message(text: str) -> dict[str, Any]:
    """Mask identifiers in one kept message. Pure function.

    Returns {"text": the masked string, "masks": number of replacements}.
    The count reports what the rules caught. It is not proof that nothing
    slipped through, and it includes numbers the app already masked.
    """
    total = 0
    for pattern in MASK_PATTERNS:
        text, n = pattern.subn(MASK, text)
        total += n
    return {"text": text, "masks": total}

def _utc(timestamp):
    return datetime.fromisoformat(timestamp[:-1] + "+00:00")

def summarize_access(times):
    summary = {"count": len(times), "first": None, "last": None, "largest_gap_seconds": None}
    if not times:
        return summary
    summary["first"] = times[0]
    summary["last"] = times[-1]
    for earlier, later in zip(times, times[1:]):
        gap = (_utc(later) - _utc(earlier)).total_seconds()
        if summary["largest_gap_seconds"] is None or gap > summary["largest_gap_seconds"]:
            summary["largest_gap_seconds"] = gap
    return summary


def read_logs(lines: list[str], *, collected_at: str, tail_cap: int = 100,
              byte_cap: int = 32_768) -> dict[str, Any]:
    """Turn raw `kubectl logs --timestamps` lines into one evidence record.

    Pure function: no I/O, no clock. The caller passes collected_at, the
    time the logs were fetched. Raises ValueError for a negative cap.

    Pipeline: tail cap, parse, classify, mask kept lines, byte cap.
    The byte cap measures the UTF-8 bytes of kept message text only, so the
    serialized record is larger once timestamps, sources and dropped
    records are included. It is a backstop, not the normal limiter.

    lines_beyond_cap counts only lines this function received beyond its
    own tail cap. kubectl --tail already hides older lines, so this is not
    the number of lines in the pod log.

    Invariant: lines_read == lines_beyond_cap + len(kept) + len(dropped)
                             + lines_cut_by_byte_cap
    masks_applied counts masks in kept lines that survived the byte cap.
    """
    if tail_cap < 0 or byte_cap <0:
        raise ValueError(f"caps must be 0 or more, got tail_cap={tail_cap}, byte_cap={byte_cap}")

    kept = []
    dropped = []
    access_ok_times = []

    for line in lines:
        parsed = parse_line(line)
        decision = classify_line(parsed)
        if not decision["keep"]:
            if decision["reason"] == "access_ok":
                access_ok_times.append(decision["timestamp"])
            else:
                dropped.append({"reason": decision["reason"], "timestamp": decision["timestamp"]})
            continue
        masked = mask_message(parsed["message"])
        record = {
            "timestamp": parsed["timestamp"],
            "level": parsed["level"],
            "source": parsed["source"],
            "message": masked["text"],
            "status": parsed["status"],
        }
        kept.append((record, masked["masks"]))
    
    start = max(len(kept) - tail_cap, 0)
    kept = kept[start:]
    lines_beyond_cap = start

    total = 0
    for record, count in kept:
        total += len(record["message"].encode("utf-8"))
    cut = 0
    while total > byte_cap:
        record, count = kept.pop(0)
        total -= len(record["message"].encode("utf-8"))
        cut += 1

    kept_records = []
    masks_applied = 0
    for record, count in kept:
        kept_records.append(record)
        masks_applied += count
    dropped_by_reason = dict(Counter(d["reason"] for d in dropped))
    summary = summarize_access(access_ok_times)
    if summary["count"]:
        dropped_by_reason["access_ok"] = summary["count"]
    return {
        "collected_at": collected_at,
        "tail_cap": tail_cap,
        "byte_cap": byte_cap,
        "lines_read": len(lines),
        "lines_beyond_cap": lines_beyond_cap,
        "kept": kept_records,
        "dropped": dropped,
        "dropped_by_reason": dropped_by_reason,
        "access_ok_summary": summary,
        "masks_applied": masks_applied,
        "lines_cut_by_byte_cap": cut,
    }




