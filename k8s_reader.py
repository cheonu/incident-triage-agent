"""Unit 2b: read-only deploy and status readers for the CanAnswer triage agent.

Pure functions over JSON already fetched by kubectl. No kubectl call, no
clock, no network. Standard library only.

Boundary rule, used by both readers:
  - Wrong shape is a caller bug and raises ValueError. The message names
    what was expected and what kind arrived, and never echoes the JSON.
  - Missing fields inside a valid shape are cluster evidence and never
    raise. Omitted replica counts are 0, as Kubernetes documents. Other
    unknowns are None. Every record has the same keys either way.
"""

from __future__ import annotations

from typing import Any
from datetime import datetime

DEPLOYMENT_COUNT_FIELDS = (
    ("replicas_current", "replicas"),
    ("replicas_updated", "updatedReplicas"),
    ("replicas_ready", "readyReplicas"),
    ("replicas_available", "availableReplicas"),
    ("replicas_unavailable", "unavailableReplicas"),
)

def by_name(record):
  return record["name"] or ""

def pod_record(item, collected_at, container_name):
  metadata = item.get("metadata", {})
  status = item.get("status", {})
  pod_started_at = status.get("startTime")
  
  container = {}
  for candidate in status.get("containerStatuses", []):
    if candidate.get("name") == container_name:
      container = candidate
      break
  
  state = container.get("state", {})
  state_name = None
  for name in ("running", "waiting", "terminated"):
    if name in state:
      state_name = name
  container_started_at = state.get("running", {}).get("startedAt")

  return {
    "name": metadata.get("name"),
    "namespace": metadata.get("namespace"),
    "phase": status.get("phase"),
    "deletion_timestamp": metadata.get("deletionTimestamp"),
    "pod_started_at": pod_started_at,
    "pod_age_seconds": age_seconds(pod_started_at, collected_at),
    "container_ready": container.get("ready"),
    "running_image": container.get("image"),
    "image_id": container.get("imageID"),
    "restart_count": container.get("restartCount"),
    "state": state_name,
    "waiting_reason": state.get("waiting", {}).get("reason"),
    "container_started_at": container_started_at,
    "container_age_seconds": age_seconds(container_started_at, collected_at),
    "current_termination": termination(state.get("terminated")),
    "last_termination": termination(container.get("lastState", {}).get("terminated")),
  }

def by_type(condition):
  return condition["type"] or ""

def termination(block):
  if not isinstance(block, dict):
    return None
  return {
        "reason": block.get("reason"),
        "exit_code": block.get("exitCode"),
        "started_at": block.get("startedAt"),
        "finished_at": block.get("finishedAt"),
    }


def read_deployment(deployment: Any, *, collected_at: str, container_name: str) -> dict[str, Any]:
    """Turn one Deployment JSON object into an evidence record.

    Record keys, always all present:
      collected_at, name, namespace,
      desired_image          template container named container_name, or None
      revision               int from the revision annotation, or None
      generation             metadata.generation, or None
      observed_generation    status.observedGeneration, or None
      replicas_wanted        spec.replicas, or None
      replicas_current, replicas_updated, replicas_ready,
      replicas_available, replicas_unavailable    omitted means 0
      selector               spec.selector.matchLabels, or None
      conditions             [{type, status, reason, message}], sorted by type

    Raises ValueError if the input is not a Deployment object.
    """
    if not (isinstance(deployment, dict) and deployment.get("kind") == "Deployment"):
        raise ValueError("expected a Deployment object")
    metadata = deployment.get("metadata", {})
    spec = deployment.get("spec", {})
    status = deployment.get("status", {})
    template_containers = spec.get("template", {}).get("spec", {}).get("containers", [])

    desired_image = None
    for container in template_containers:
      if container.get("name") == container_name:
        desired_image = container.get("image")
        break
    
    raw_version = metadata.get("annotations", {}).get("deployment.kubernetes.io/revision")
    try:
      revision = int(raw_version)
    except (ValueError, TypeError):
      revision = None

    counts = {}
    for record_key, status_key in DEPLOYMENT_COUNT_FIELDS:
      counts[record_key] = status.get(status_key, 0)

    conditions = []
    for condition in status.get("conditions", []):
      conditions.append({
        "type": condition.get("type"),
        "status": condition.get("status"),
        "reason": condition.get("reason"),
        "message": condition.get("message"),
      })
    conditions = sorted(conditions, key=by_type)
    
    record = {
        "collected_at": collected_at,
        "name": metadata.get("name"),
        "namespace": metadata.get("namespace"),
        "desired_image": desired_image,
        "revision": revision,
        "generation": metadata.get("generation"),
        "observed_generation": status.get("observedGeneration"),
        "replicas_wanted": spec.get("replicas"),
        "selector": spec.get("selector", {}).get("matchLabels"),
        "conditions": conditions,
        "container_name": container_name,
    }
    record.update(counts)
    return record



def age_seconds(timestamp: Any, now: str) -> float | None:
    """Seconds from timestamp to now, both UTC strings ending in "Z".

    None when either is missing or not a UTC "Z" timestamp. A negative
    result is returned as is: it is clock skew evidence, not an error.
    """
    for value in (timestamp, now):
      if not (isinstance(value, str) and value.endswith("Z")): 
        return None
    try:
      start = datetime.fromisoformat(timestamp[:-1] + "+00:00")
      end = datetime.fromisoformat(now[:-1] + "+00:00")
    except ValueError:
      return None
    return(end - start).total_seconds()

def read_pods(pods: Any, *, collected_at: str, container_name: str) -> dict[str, Any]:
    """Turn a `kubectl get pods -o json` List into an evidence envelope.

    Envelope: {collected_at, pod_count, pods}, pods sorted by name.
    pod_count 0 is a stated fact about this input. This function never
    sees the selector, so it does not say what was searched for.

    Pod record keys, always all present:
      name, namespace, phase
      deletion_timestamp     set while the pod is terminating, else None
      pod_started_at         status.startTime, or None
      pod_age_seconds        from pod_started_at, or None
      Container fields, from the container named container_name. If it is
      absent, every one of these is None:
      container_ready        containerStatuses[].ready
      running_image, image_id   verbatim
      restart_count
      state                  "running", "waiting", "terminated", or None
      waiting_reason         state.waiting.reason, e.g. CrashLoopBackOff
      container_started_at   state.running.startedAt, or None
      container_age_seconds  from container_started_at, or None
      current_termination    state.terminated  as {reason, exit_code,
      last_termination       lastState.terminated  started_at, finished_at}
                             or None

    Raises ValueError if the input is not a pod List: not a dict, kind not
    "List", items missing or not a list, or an item that is not a Pod dict.
    """

    if not (isinstance(pods, dict) and pods.get("kind") == "List"):
      raise ValueError("expected a pod List")
    items = pods.get("items")
    if not isinstance(items, list):
      raise ValueError("expected a pod List with an items list")
    for item in items:
      if not (isinstance(item, dict) and item.get("kind") == "Pod"):
        raise ValueError("expected every item in the List to be a Pod")

    records = []
    for item in items:
      records.append(pod_record(item, collected_at,container_name))
    records = sorted(records, key=by_name)
    return{
      "collected_at": collected_at,
      "container_name": container_name,
      "pod_count": len(records),
      "pods": records,
    }
