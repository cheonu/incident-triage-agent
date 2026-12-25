"""Show triage traces as a tree.

  python3 show_trace.py                  # the latest run in the newest file
  python3 show_trace.py --all            # every run in that file
  python3 show_trace.py --file runs/traces/2026-12-25.jsonl

Reads the JSON-lines files written by tracing.py. Read-only.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

TRACE_DIR = Path(__file__).resolve().parent / "runs" / "traces"


def seconds(span: dict[str, Any]) -> float:
    def t(x):
        return datetime.fromisoformat(x.replace("Z", "+00:00"))
    return (t(span["end_time"]) - t(span["start_time"])).total_seconds()


def load(path: Path) -> list[list[dict[str, Any]]]:
    """Spans grouped by trace id, runs in the order they started."""
    runs: dict[str, list] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            span = json.loads(line)
            runs.setdefault(span["context"]["trace_id"], []).append(span)
    grouped = [sorted(spans, key=lambda s: s["start_time"]) for spans in runs.values()]
    return sorted(grouped, key=lambda spans: spans[0]["start_time"])


def step_line(span: dict[str, Any]) -> str:
    a = span["attributes"]
    if span["name"].startswith("tool "):
        return (f'{span["name"]:<20} {a.get("tool.target", ""):<10} '
                f'{seconds(span):5.1f} s  {a.get("tool.outcome", "?"):<5} '
                f'-> {a.get("evidence.id", "?")}')
    outcome = a.get("ai.outcome", "?")
    if outcome == "answer":
        claims = json.loads(a.get("ai.reply", "{}")).get("answer", {}).get("claims", [])
        outcome = f"answered, {len(claims)} claims"
    elif outcome == "call":
        call = json.loads(a.get("ai.reply", "{}")).get("call", {})
        outcome = f'asked for {call.get("tool")} {call.get("target")}'
    elif outcome == "error":
        outcome = f'error {a.get("ai.error", "")}'
    return (f'{span["name"]:<20} {"":<10} {seconds(span):5.1f} s  {outcome}   '
            f'{a.get("ai.prompt_tokens", 0):,} in / '
            f'{a.get("ai.completion_tokens", 0):,} out')


def render(spans: list[dict[str, Any]]) -> str:
    root = next((s for s in spans if s["name"] == "triage"), None)
    if root is None:
        return "(an incomplete run: no triage span)"
    a = root["attributes"]
    lines = [f'triage {a.get("triage.target")} "{a.get("triage.alert")}"   '
             f'total {seconds(root):.1f} s   trace {root["context"]["trace_id"][:14]}']
    steps = [s for s in spans if s is not root]
    for i, span in enumerate(steps):
        branch = "└──" if i == len(steps) - 1 else "├──"
        lines.append(f"{branch} {step_line(span)}")
    state = json.loads(a.get("triage.state", "{}"))
    cluster = (state.get("cluster") or {}).get("state")
    lines.append(f'   state: health {state.get("health")}, cluster {cluster}')
    lines.append(f'   stopped: {a.get("triage.stopped_because")}, claims kept '
                 f'{a.get("triage.claims_kept")}, dropped {a.get("triage.claims_dropped")}')
    lines.append(f'   next: {a.get("triage.next_action", "")}')
    return "\n".join(lines)


def main(argv: list[str] | None = None, *, trace_dir: Path = TRACE_DIR) -> int:
    parser = argparse.ArgumentParser(description="Show triage traces as a tree.")
    parser.add_argument("--file", type=Path)
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args(argv)
    path = args.file
    if path is None:
        files = sorted(trace_dir.glob("*.jsonl"))
        if not files:
            print(f"no trace files in {trace_dir}", file=sys.stderr)
            return 1
        path = files[-1]
    runs = load(path)
    if not runs:
        print(f"{path} has no spans", file=sys.stderr)
        return 1
    print(f"{path.name}: {len(runs)} run(s)\n")
    print("\n\n".join(render(run) for run in (runs if args.all else runs[-1:])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
