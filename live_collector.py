"""Unit 2c: live wiring for the CanAnswer incident triage agent.

Runs read-only kubectl commands through the triage-reader kubeconfig and
hands the output to the pure readers in log_reader.py and k8s_reader.py.
All reading rules live in those modules. This one only fetches, catches,
and assembles.

Known limits:
  - `kubectl logs deployment/...` reads one pod. During a rollout with two
    pods, the other pod's logs are not seen.
  - No grading. Turning pods and logs into down or degraded is a later step.
  - Exit code 0 means every source was collected. It does not mean healthy.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from k8s_reader import read_deployment, read_pods
from log_reader import read_logs
from targets import TARGETS as TARGET_CONFIGS

# Host to namespace. A dict because a host arrives and we look it up.
TARGETS = {
    "cananswer.ca": "default",
    "demo.cananswer.ca": "client-demo",
}
KUBECONFIG_ENV = "TRIAGE_KUBECONFIG"
ALLOWED_VERBS = ("get", "logs")
ERROR_CAP = 500
# Look back one hour, with a hard ceiling so a noisy hour stays bounded.
# read_logs then keeps the newest 100 lines that survive classification.
LOG_SINCE = "1h"
LOG_CEILING = 5000


class KubectlError(Exception):
    """A kubectl call that did not produce output. Carries a short type."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message[:ERROR_CAP]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def run_kubectl(args: list[str], *, kubeconfig: str, timeout: float = 20.0,
                runner: Callable[..., Any] = subprocess.run) -> str:
    """Run one read-only kubectl command and return its stdout.

    Refuses any verb other than get or logs before running anything.
    On failure raises KubectlError with kubectl's stderr, never its stdout:
    for logs, stdout is caller text.
    """
    if len(args) < 3 or args[0] != "-n" or args[2] not in ALLOWED_VERBS:
        raise ValueError("refusing kubectl command: only "
                         f"{', '.join(ALLOWED_VERBS)} are allowed")
    command = ["kubectl", "--kubeconfig", kubeconfig, *args]
    try:
        result = runner(command, capture_output=True, text=True,
                        timeout=timeout, check=True)
    except FileNotFoundError:
        raise KubectlError("kubectl_missing", "kubectl was not found on PATH")
    except subprocess.TimeoutExpired:
        raise KubectlError("timeout",
                           f"kubectl did not finish within {timeout}s")
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise KubectlError("kubectl_error",
                           stderr or f"kubectl exited with {exc.returncode}")
    return result.stdout


def collect_host(host: str, namespace: str, *, container_name: str,
                 kubectl: Callable[[list[str]], str],
                 clock: Callable[[], str]) -> dict[str, Any]:
    """Collect deployment, pods and logs for one host. Never raises.

    kubectl(args) returns stdout or raises KubectlError. clock() returns
    a UTC "Z" timestamp, called right after each source is fetched.

    Record: {host, namespace, deployment, pods, logs, errors}
      deployment  read_deployment record, or None
      pods        read_pods envelope, or None
      logs        read_logs record, or None
      errors      [{source, type, message}], one per source that failed

    Order: deployment, then pods using the Deployment's own selector, then
    logs. If the deployment step gives no selector, pods is skipped with
    type "skipped". It is never fetched with a guessed label.
    Error types: kubectl_error, timeout, kubectl_missing (from KubectlError),
    invalid_response (bad JSON, or a reader's ValueError), skipped.
    """
    errors = []
    record = {"host": host, "namespace": namespace,
              "deployment": None, "pods": None, "logs": None,
              "errors": errors}

    # 1. deployment
    try:
        text = kubectl(["-n", namespace, "get", "deployment/receptionist",
                        "-o", "json"])
        record["deployment"] = read_deployment(json.loads(text),
                                               collected_at=clock(),
                                               container_name=container_name)
    except KubectlError as exc:
        errors.append({"source": "deployment", "type": exc.kind,
                       "message": exc.message})
    except ValueError:
        errors.append({"source": "deployment", "type": "invalid_response",
                       "message": "kubectl output could not be read as a "
                                  "Deployment"})

    # 2. pods, only with the Deployment's own selector
    deployment = record["deployment"]
    selector = deployment["selector"] if deployment else None
    if not selector:
        errors.append({"source": "pods", "type": "skipped",
                       "message": "no selector from the Deployment"})
    else:
        label_string = ",".join(f"{k}={v}"
                                for k, v in sorted(selector.items()))
        try:
            text = kubectl(["-n", namespace, "get", "pods", "-l",
                            label_string, "-o", "json"])
            record["pods"] = read_pods(json.loads(text), collected_at=clock(),
                                       container_name=container_name)
        except KubectlError as exc:
            errors.append({"source": "pods", "type": exc.kind,
                           "message": exc.message})
        except ValueError:
            errors.append({"source": "pods", "type": "invalid_response",
                           "message": "kubectl output could not be read as a "
                                      "pod List"})

    # 3. logs
    try:
        text = kubectl(["-n", namespace, "logs", "deployment/receptionist",
                        "-c", container_name, f"--since={LOG_SINCE}",
                        f"--tail={LOG_CEILING}", "--timestamps"])
        record["logs"] = read_logs(text.splitlines(), collected_at=clock())
    except KubectlError as exc:
        errors.append({"source": "logs", "type": exc.kind,
                       "message": exc.message})
    except ValueError:
        errors.append({"source": "logs", "type": "invalid_response",
                       "message": "kubectl log output could not be read"})
    return record


def run(hosts: list[str], *, kubectl: Callable[[list[str]], str],
        clock: Callable[[], str]) -> dict[str, Any]:
    """Collect every host, in order, into one document."""
    containers = {c.host: c.container_name for c in TARGET_CONFIGS.values()}
    results = [collect_host(host, TARGETS[host],
                            container_name=containers[host],
                            kubectl=kubectl, clock=clock)
               for host in hosts]
    return {"schema_version": 1, "collected_at": clock(), "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Collect read-only deploy, pod and log evidence.")
    parser.add_argument("--host", choices=sorted(TARGETS),
                        help="Collect one host. Defaults to all.")
    parser.add_argument("--timeout", type=float, default=20.0,
                        help="Per-kubectl-call timeout in seconds.")
    parser.add_argument("--output", type=Path,
                        help="Also write the evidence JSON to this path.")
    args = parser.parse_args(argv)

    kubeconfig = os.environ.get(KUBECONFIG_ENV)
    if not kubeconfig:
        print(f"{KUBECONFIG_ENV} is not set. Point it at the triage-reader "
              "kubeconfig. Refusing to fall back to any other credential.",
              file=sys.stderr)
        return 2
    if not Path(kubeconfig).is_file():
        print(f"{KUBECONFIG_ENV} does not point to a file.", file=sys.stderr)
        return 2

    kubectl = functools.partial(run_kubectl, kubeconfig=kubeconfig,
                                timeout=args.timeout)
    hosts = [args.host] if args.host else list(TARGETS)
    document = run(hosts, kubectl=kubectl, clock=utc_now)
    text = json.dumps(document, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    collected = all(not r["errors"] for r in document["results"])
    return 0 if collected else 1


if __name__ == "__main__":
    sys.exit(main())
