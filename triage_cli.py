"""Run one triage from the command line.

  python3 triage_cli.py --target demo --alert "demo looks down"

Needs DEEPSEEK_API_KEY (from the environment or .env in this folder) and,
for the cluster tools, TRIAGE_KUBECONFIG. Read-only: the tools only read
health and cluster status. The report is printed as JSON, and the state in it
comes from the grading rules, not from the AI.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

from collector import assess, collect
from deepseek_model import KEY_ENV, DeepSeekModel, ModelError, load_env_file
from live_collector import (fetch_deployment, fetch_pods, selector_string,
                            utc_now)
from server_settings import StartupError, settings_from_env
from targets import TARGETS
from triage import triage
from tracing import file_tracer_provider, open_private

ENV_FILE = Path(__file__).resolve().parent / ".env"
TRACE_DIR = Path(__file__).resolve().parent / "runs" / "traces"


def build_tools(kubectl: Callable[[list[str]], str] | None
                ) -> dict[str, Callable[[str], Any]]:
    """The same read-only tools the MCP server offers, as plain functions."""
    def get_health(target: str) -> dict[str, Any]:
        found = collect(TARGETS[target].health_url)
        return {"target": target, "evidence": found, "assessment": assess(found)}

    tools: dict[str, Callable[[str], Any]] = {"get_health": get_health}
    if kubectl is None:
        return tools

    def shared(target: str) -> dict[str, Any]:
        c = TARGETS[target]
        return {"namespace": c.namespace, "container_name": c.container_name,
                "kubectl": kubectl, "clock": utc_now}

    def get_deployment(target: str) -> dict[str, Any]:
        step = fetch_deployment(workload=TARGETS[target].workload, **shared(target))
        return {"target": target, "source": "deployment", **step}

    def get_pods(target: str) -> dict[str, Any]:
        deployment = fetch_deployment(workload=TARGETS[target].workload,
                                      **shared(target))
        selector = selector_string(deployment["result"])
        step = fetch_pods(selector=selector, **shared(target))
        return {"target": target, "source": "pods", "selector": selector, **step}

    tools["get_deployment"] = get_deployment
    tools["get_pods"] = get_pods
    return tools


def main(argv: list[str] | None = None, *,
         environ: Mapping[str, str] | None = None,
         env_file: Path = ENV_FILE,
         make_model: Callable[[str], Any] = DeepSeekModel,
         make_tools: Callable[..., dict] = build_tools,
         trace_dir: Path = TRACE_DIR) -> int:
    parser = argparse.ArgumentParser(description="Run one read-only triage.")
    parser.add_argument("--target", choices=sorted(TARGETS), required=True)
    parser.add_argument("--alert", default="check this target")
    parser.add_argument("--output", type=Path,
                        help="Also write the report JSON to this path.")
    parser.add_argument("--trace-dir", type=Path, default=trace_dir,
                        help="Where trace files go (default runs/traces).")
    parser.add_argument("--no-trace", action="store_true",
                        help="Do not write a trace.")
    args = parser.parse_args(argv)

    environ = os.environ if environ is None else environ
    api_key = environ.get(KEY_ENV) or load_env_file(env_file).get(KEY_ENV)
    if not api_key:
        print(f"{KEY_ENV} is not set, in the environment or in .env",
              file=sys.stderr)
        return 2
    try:
        settings = settings_from_env(environ)
        model = make_model(api_key)
    except (StartupError, ModelError) as exc:
        print(f"triage: {exc}", file=sys.stderr)
        return 2
    for note in settings.notes:
        print(f"triage: {note}", file=sys.stderr)

    tracer, provider, stream = None, None, None
    if not args.no_trace:
        stream = open_private(args.trace_dir / f"{utc_now()[:10]}.jsonl")
        provider = file_tracer_provider(stream)
        tracer = provider.get_tracer("canswer-triage")
    try:
        report = triage(args.alert, args.target, model=model,
                        tools=make_tools(settings.kubectl), tracer=tracer)
    finally:
        if provider is not None:
            provider.shutdown()
            stream.close()
    report["model_usage"] = getattr(model, "usage", None)
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
