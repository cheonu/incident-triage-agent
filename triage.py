"""Unit 4: one triage run. The AI picks tools, the rules decide the state.

The AI is passed in as a function, so tests use a scripted fake and the real
provider is plugged in later. Tools are passed in as a dict of read-only
functions, each taking a target identifier.

AI reply, one of:
  {"call": {"tool": "get_pods", "target": "demo"}}
  {"answer": {"claims": [{"text": ..., "cites": ["E1"]}],
              "next_action": "...", "confidence": "..."}}
"""

from __future__ import annotations

import copy
import json
from typing import Any, Callable

from opentelemetry import trace

from citations import check_citations
from cluster_assess import assess_cluster
from evidence import EvidenceLog
from targets import TARGETS

MAX_STEPS = 8   # tool calls the AI may ask for in one run
BASELINE = ("get_health", "get_deployment", "get_pods")

# Health fields the AI may see. An allowlist: a field added to the health
# endpoint later stays hidden until someone adds it here on purpose.
# "business" is left out: it names the client, and the AI does not need it.
MODEL_HEALTH_FIELDS = ("status", "timezone", "local_time", "uptime_seconds",
                       "sessions", "streams", "database", "voice", "sms",
                       "email")


def for_model(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The evidence as the AI is allowed to see it. The full copy stays local."""
    shown = copy.deepcopy(items)
    for item in shown:
        if item["tool"] != "get_health" or not isinstance(item["result"], dict):
            continue
        evidence = item["result"].get("evidence")
        if isinstance(evidence, dict) and isinstance(evidence.get("fields"), dict):
            evidence["fields"] = {k: v for k, v in evidence["fields"].items()
                                  if k in MODEL_HEALTH_FIELDS}
    return shown


def rules_state(log: EvidenceLog, target: str) -> dict[str, Any]:
    """The state from Unit 1 and the grading rules. Never from the AI."""
    found = {item["tool"]: item["result"] for item in log.items()
             if item["target"] == target}
    health = found.get("get_health") or {}
    deployment = (found.get("get_deployment") or {}).get("result")
    pods = (found.get("get_pods") or {}).get("result")
    return {"health": (health.get("assessment") or {}).get("state", "unknown"),
            "cluster": assess_cluster(
                deployment, pods,
                restart_settle_seconds=TARGETS[target].restart_settle_seconds)}


def tokens(model: Any) -> dict[str, int]:
    usage = getattr(model, "usage", None) or {}
    return {"prompt": usage.get("prompt_tokens", 0),
            "completion": usage.get("completion_tokens", 0)}


def triage(alert: str, target: str, *,
           model: Callable[[dict[str, Any]], dict[str, Any]],
           tools: dict[str, Callable[[str], Any]],
           max_steps: int = MAX_STEPS,
           tracer: trace.Tracer | None = None) -> dict[str, Any]:
    """Run one triage. Never raises for a bad AI reply or a failing tool.

    tracer records each tool call and AI turn as a span. Without one, the
    global OpenTelemetry tracer is used, which does nothing until a provider
    is set up, so tracing is off by default.
    """
    if target not in TARGETS:
        raise ValueError("unknown target")
    tracer = tracer or trace.get_tracer("canswer-triage")
    with tracer.start_as_current_span("triage") as root:
        root.set_attribute("triage.alert", alert)
        root.set_attribute("triage.target", target)
        report = _triage(alert, target, model=model, tools=tools,
                         max_steps=max_steps, tracer=tracer)
        root.set_attribute("triage.stopped_because", report["stopped_because"])
        root.set_attribute("triage.tool_calls", report["tool_calls"])
        root.set_attribute("triage.claims_kept", len(report["claims"]))
        root.set_attribute("triage.claims_dropped", len(report["dropped_claims"]))
        root.set_attribute("triage.state", json.dumps(report["state"]))
        root.set_attribute("triage.next_action", report["next_action"] or "")
        return report


def _triage(alert, target, *, model, tools, max_steps, tracer):
    log = EvidenceLog()
    rejected: list[str] = []

    def run_tool(name: str, on: str) -> None:
        with tracer.start_as_current_span(f"tool {name}") as span:
            span.set_attribute("tool.name", name)
            span.set_attribute("tool.target", on)
            try:
                evidence_id = log.add(name, on, tools[name](on))
                span.set_attribute("tool.outcome", "ok")
            except Exception as exc:                   # a tool failing is evidence
                evidence_id = log.add(name, on, {"error": type(exc).__name__})
                span.set_attribute("tool.outcome", "error")
            span.set_attribute("evidence.id", evidence_id)
            seen = for_model(log.items())[-1]["result"]  # as the AI saw it
            span.set_attribute("tool.content", json.dumps(seen))

    for name in BASELINE:                              # 1. fixed first look
        if name in tools:
            run_tool(name, target)

    answer, stopped, tool_calls = None, "step_limit", 0
    for turn in range(1, max_steps + 2):               # 2. ask the AI
        request = {"alert": alert, "target": target,
                   "evidence": for_model(log.items()),
                   "tools": sorted(tools),
                   "calls_left": max_steps - tool_calls}
        with tracer.start_as_current_span(f"ai turn {turn}") as span:
            before = tokens(model)
            span.set_attribute("ai.request", json.dumps(request))
            try:
                reply = model(request)
            except Exception as exc:
                span.set_attribute("ai.outcome", "error")
                span.set_attribute("ai.error", type(exc).__name__)
                stopped = f"model_error: {type(exc).__name__}"
                break
            after = tokens(model)
            span.set_attribute("ai.prompt_tokens", after["prompt"] - before["prompt"])
            span.set_attribute("ai.completion_tokens",
                               after["completion"] - before["completion"])
            span.set_attribute("ai.reply", json.dumps(reply, default=str))
            span.set_attribute("ai.outcome",
                               "answer" if isinstance(reply, dict) and "answer" in reply
                               else "call" if isinstance(reply, dict) and "call" in reply
                               else "invalid")
        if isinstance(reply, dict) and "answer" in reply:
            answer, stopped = reply["answer"], "answered"
            break
        call = reply.get("call") if isinstance(reply, dict) else None
        if not isinstance(call, dict):
            rejected.append("reply was neither a call nor an answer")
            continue
        if tool_calls >= max_steps:                    # 3. out of steps
            break
        name, on = call.get("tool"), call.get("target")
        if name not in tools:
            rejected.append(f"unknown tool {name!r}")
            continue
        # TODO (Che): if name is not one of the tools, add a reason to
        # rejected and skip to the next turn.
        if on not in TARGETS:
            rejected.append(f"unknown target {on!r}")
            continue
        tool_calls += 1
        run_tool(name, on)

    answer = answer if isinstance(answer, dict) else {}
    checked = check_citations(answer.get("claims", []), log.ids())  # 4. proof
    return {"alert": alert, "target": target,
            "state": rules_state(log, target),
            "claims": checked["kept"],
            "dropped_claims": checked["dropped"],
            "next_action": answer.get("next_action"),
            "ai_confidence": answer.get("confidence"),
            "evidence": log.items(),
            "rejected_calls": rejected,
            "tool_calls": tool_calls,
            "stopped_because": stopped}
