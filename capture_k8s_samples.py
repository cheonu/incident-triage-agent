"""Capture allowlisted Kubernetes samples for incident triage tests.

The raw kubectl JSON never reaches disk. Only fields the deploy and
status readers may use are copied, and fields Kubernetes omitted stay
omitted, so the fixtures preserve the real shape.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


def pick(source: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    """Copy named keys that are present. Absence is information too."""
    if not isinstance(source, dict):
        return {}
    return {key: source[key] for key in keys if key in source}


def conditions(source: Any) -> list[dict[str, Any]]:
    if not isinstance(source, list):
        return []
    return [
        pick(item, ("type", "status", "reason", "message", "lastUpdateTime",
                    "lastTransitionTime", "lastProbeTime"))
        for item in source
    ]


def containers(source: Any) -> list[dict[str, Any]]:
    if not isinstance(source, list):
        return []
    return [pick(item, ("name", "image")) for item in source]


def container_state(source: Any) -> dict[str, Any]:
    if not isinstance(source, dict):
        return {}
    result = {}
    if "waiting" in source:
        result["waiting"] = pick(source["waiting"], ("reason",))
    if "running" in source:
        result["running"] = pick(source["running"], ("startedAt",))
    if "terminated" in source:
        result["terminated"] = pick(
            source["terminated"],
            ("reason", "exitCode", "startedAt", "finishedAt"),
        )
    return result


def selector_labels(deployment: dict[str, Any]) -> dict[str, str]:
    """The Deployment's own pod selector, as plain label pairs.

    Pods are found by the labels the Deployment says it owns, never by a
    hard-coded label: client namespaces label their pods differently
    (default uses app=receptionist, client-demo uses app=receptionist-demo).
    Refuses selectors it cannot express as a simple -l string.
    """
    selector = deployment.get("spec", {}).get("selector", {})
    labels = selector.get("matchLabels")
    if selector.get("matchExpressions") or not isinstance(labels, dict) \
            or not labels:
        raise ValueError("Deployment selector is not plain matchLabels: "
                         f"{selector!r}")
    return labels


def deployment_sample(raw: dict[str, Any]) -> dict[str, Any]:
    metadata = pick(raw.get("metadata"),
                    ("name", "namespace", "creationTimestamp", "generation"))
    annotations = raw.get("metadata", {}).get("annotations", {})
    revision = annotations.get("deployment.kubernetes.io/revision")
    if revision is not None:
        metadata["annotations"] = {
            "deployment.kubernetes.io/revision": revision
        }

    spec = raw.get("spec", {})
    template_spec = spec.get("template", {}).get("spec", {})
    status = pick(raw.get("status"),
                  ("observedGeneration", "replicas", "updatedReplicas",
                   "readyReplicas", "availableReplicas", "unavailableReplicas"))
    if "conditions" in raw.get("status", {}):
        status["conditions"] = conditions(raw["status"]["conditions"])

    sample = pick(raw, ("apiVersion", "kind"))
    sample["metadata"] = metadata
    sample["spec"] = pick(spec, ("replicas",))
    if "selector" in spec:
        sample["spec"]["selector"] = pick(spec["selector"],
                                          ("matchLabels",))
    sample["spec"]["template"] = {
        "spec": {"containers": containers(template_spec.get("containers"))}
    }
    sample["status"] = status
    return sample


def pod_sample(raw: dict[str, Any],
               label_keys: tuple[str, ...]) -> dict[str, Any]:
    metadata = pick(raw.get("metadata"),
                    ("name", "namespace", "creationTimestamp",
                     "deletionTimestamp"))
    labels = pick(raw.get("metadata", {}).get("labels"), label_keys)
    if labels:
        metadata["labels"] = labels

    status = pick(raw.get("status"), ("phase", "startTime", "reason"))
    if "conditions" in raw.get("status", {}):
        status["conditions"] = conditions(raw["status"]["conditions"])
    if "containerStatuses" in raw.get("status", {}):
        statuses = []
        for item in raw["status"]["containerStatuses"]:
            copied = pick(item, ("name", "ready", "started", "restartCount",
                                 "image", "imageID"))
            if "state" in item:
                copied["state"] = container_state(item["state"])
            if "lastState" in item:
                copied["lastState"] = container_state(item["lastState"])
            statuses.append(copied)
        status["containerStatuses"] = statuses

    sample = pick(raw, ("apiVersion", "kind"))
    sample["metadata"] = metadata
    sample["spec"] = {
        "containers": containers(raw.get("spec", {}).get("containers"))
    }
    sample["status"] = status
    return sample


def pods_sample(raw: dict[str, Any],
                label_keys: tuple[str, ...]) -> dict[str, Any]:
    sample = pick(raw, ("apiVersion", "kind"))
    sample["items"] = [pod_sample(item, label_keys)
                       for item in raw.get("items", [])]
    return sample


def kubectl_json(args: list[str]) -> dict[str, Any]:
    result = subprocess.run(
        ["kubectl", *args, "-o", "json"],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


TUNNEL_SERVERS = {"https://127.0.0.1:6443", "https://localhost:6443"}


def check_context(allow_other: bool) -> bool:
    """Refuse to capture from a cluster that is not the SSH tunnel.

    The CanAnswer k3s API is only reached through the tunnel on
    127.0.0.1:6443. Any other server means the active kubeconfig
    context points somewhere else, and the fixtures would silently
    describe the wrong cluster.
    """
    context = subprocess.run(
        ["kubectl", "config", "current-context"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    server = subprocess.run(
        ["kubectl", "config", "view", "--minify",
         "-o", "jsonpath={.clusters[0].cluster.server}"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    print(f"Context: {context}  Server: {server}")
    if server in TUNNEL_SERVERS or allow_other:
        return True
    print(
        "That server is not the CanAnswer SSH tunnel "
        "(https://127.0.0.1:6443). Open the tunnel and check the "
        "active context, or pass --allow-other-context if this "
        "cluster is really the one you mean.",
        file=sys.stderr,
    )
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Capture allowlisted receptionist Deployment and Pod JSON."
    )
    parser.add_argument("namespace", nargs="?",
                        help="Namespace to capture. Omit to list candidates.")
    parser.add_argument("--output-dir", type=Path,
                        default=Path("tests/fixtures"))
    parser.add_argument("--overwrite", action="store_true",
                        help="Replace fixture files that already exist.")
    parser.add_argument("--allow-other-context", action="store_true",
                        help="Capture even if the API server is not the "
                             "127.0.0.1:6443 SSH tunnel.")
    args = parser.parse_args(argv)

    try:
        if not check_context(args.allow_other_context):
            return 1
        if not args.namespace:
            deployments = kubectl_json(["get", "deployments", "-A"])
            names = sorted(
                item["metadata"]["namespace"]
                for item in deployments.get("items", [])
                if item.get("metadata", {}).get("name") == "receptionist"
            )
            if not names:
                print("No namespace on this cluster has "
                      "deployment/receptionist. Check the tunnel and "
                      "the active context before going further.")
                return 1
            print("Namespaces with deployment/receptionist:")
            for name in names:
                print(f"  {name}")
            print("Run again with one namespace name.")
            return 0

        deployment = kubectl_json(
            ["-n", args.namespace, "get", "deployment/receptionist"]
        )
        labels = selector_labels(deployment)
        selector = ",".join(f"{k}={v}" for k, v in sorted(labels.items()))
        print(f"Pod selector from the Deployment: {selector}")
        pods = kubectl_json(
            ["-n", args.namespace, "get", "pods", "-l", selector]
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except FileNotFoundError:
        print("kubectl was not found on PATH.", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        print(exc.stderr.strip() or "kubectl failed.", file=sys.stderr)
        return exc.returncode or 1

    label_keys = tuple(sorted(labels))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    outputs = {
        "deployment.json": deployment_sample(deployment),
        "pods.json": pods_sample(pods, label_keys),
    }
    existing = [args.output_dir / name for name in outputs
                if (args.output_dir / name).exists()]
    if existing and not args.overwrite:
        for path in existing:
            print(f"Refusing to overwrite {path}", file=sys.stderr)
        print("Use a different --output-dir, or pass --overwrite.",
              file=sys.stderr)
        return 1
    for filename, sample in outputs.items():
        path = args.output_dir / filename
        path.write_text(json.dumps(sample, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
