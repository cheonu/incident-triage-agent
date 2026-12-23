"""Grade cluster evidence for one target: healthy, degraded, down or unknown.

Pure function over records the readers already produced. No kubectl, no
clock, no network. Same output shape as Unit 1's assess: a state and a list
of reasons, each citing the field it came from.

Order (first match wins for the early exits and the down rules):
  1. deployment or pods not collected             -> unknown
  2. replicas_wanted unknown, or 0                 -> unknown
  3. observed_generation < generation              -> held as a caution;
     grading continues, and the result can never be healthy
  4. Progressing False, ProgressDeadlineExceeded   -> down
  5. replicas wanted but no pod matched            -> down
  6. no ready main container left, and a pod is waiting on a bad reason or
     terminated right now                          -> down
  Degraded rules are all checked, and every reason is listed:
  7. a pod waiting on a bad reason or terminated, while another is ready
  8. a pod not ready, or terminating
  9. fewer ready pods than wanted
  10. running image differs from desired image
  11. last restart finished less than restart_settle_seconds before the
      pods were collected (a future finish time is clock skew and fires)
  12. otherwise healthy
The stale caution is added to any down or degraded result, and turns a
result that would be healthy into degraded.

Down needs no ready main container left. With one replica that is the same
as "this pod is broken". With several, one broken pod beside a ready one is
partial capacity, so degraded.
"""

from __future__ import annotations

from typing import Any

from k8s_reader import age_seconds

# Waiting reasons that mean the main container cannot run as it is.
BAD_WAITING = ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull")


def pod_ref(pod: dict[str, Any]) -> str:
    """How a reason names a pod, for example pods[receptionist-abc-x1]."""
    return f"pods[{pod.get('name')}]"

def broken_reason(pod: dict[str, Any]) -> str | None:
    """Why this pod's main container cannot run as it is, or None."""
    if pod.get("waiting_reason") in BAD_WAITING:
        return f"{pod_ref(pod)}.waiting_reason is {pod['waiting_reason']!r}"
    if pod.get("state") == "terminated":
        return f"{pod_ref(pod)}.state is 'terminated'"
    return None

def assess_cluster(deployment: dict[str, Any] | None,
                   pods: dict[str, Any] | None, *,
                   restart_settle_seconds: int) -> dict[str, Any]:
    """Grade one target from its deployment record and pods envelope.

    Either input may be None when that source was not collected.
    restart_settle_seconds comes from the target config.
    Returns {"state": ..., "reasons": [...]}. Never mutates its inputs.
    """
    missing = []
    if deployment is None:
        missing.append("deployment")
    if pods is None:
        missing.append("pods")
    if missing:
        return {"state": "unknown",
                "reasons": [f"{name} was not collected" for name in missing]}
    
    wanted = deployment.get("replicas_wanted")
    if wanted is None:
        return {"state": "unknown", "reasons": ["replicas_wanted is unknown"]}
    if wanted == 0:
        return {"state": "unknown", "reasons": ["replicas_wanted is 0"]}

    cautions = []
    generation = deployment.get("generation")
    observed = deployment.get("observed_generation")
    if (isinstance(generation, int) and isinstance(observed, int) and observed < generation):
        cautions.append(f"observed_generation is {observed}, generation is "
                        f"{generation}: Deployment status does not yet "
                        "describe the current spec")

    conditions = deployment.get("conditions") or []
    progressing = next((c for c in conditions
                        if c.get("type") == "Progressing"), None)
    if (progressing is not None
            and progressing.get("status") == "False"
            and progressing.get("reason") == "ProgressDeadlineExceeded"):
        return {"state": "down",
                "reasons": ["conditions.Progressing is False "
                            "(ProgressDeadlineExceeded)"] + cautions}

    pod_list = pods.get("pods") or []
    if not pod_list:
        return {"state": "down",
                "reasons": [f"pod_count is 0 with replicas_wanted {wanted}"]
                + cautions}

    ready = [p for p in pod_list if p.get("container_ready") is True]
    broken = [broken_reason(p) for p in pod_list if broken_reason(p)]
    if broken and not ready:
        return {"state": "down", "reasons": broken + cautions}



    


    # Degraded rules: every one is checked, and every reason is kept.
    problems = list(broken)                      # rule 7: broken beside a ready pod
    for pod in pod_list:                          # rule 8: not ready, or terminating
        if pod.get("deletion_timestamp"):
            problems.append(f"{pod_ref(pod)}.deletion_timestamp is set: "
                            "the pod is terminating")
        if pod.get("container_ready") is not True and not broken_reason(pod):
            problems.append(f"{pod_ref(pod)}.container_ready is "
                            f"{pod.get('container_ready')!r}")
    if len(ready) < wanted:                       # rule 9: fewer ready than wanted
        problems.append(f"{len(ready)} of {wanted} wanted pods have a ready "
                        "main container")
    desired = deployment.get("desired_image")     # rule 10: image mismatch
    for pod in pod_list:
        running = pod.get("running_image")
        if desired and running and running != desired:
            problems.append(f"{pod_ref(pod)}.running_image {running!r} differs "
                            f"from desired_image {desired!r}")
    for pod in pod_list:                          # rule 11: recent restart
        last = pod.get("last_termination") or {}
        age = age_seconds(last.get("finished_at"), pods.get("collected_at"))
        if age is None or age >= restart_settle_seconds:
            continue
        if age < 0:
            problems.append(f"{pod_ref(pod)}.last_termination.finished_at is "
                            f"{-age:.0f}s after pods.collected_at: clock skew")
        else:
            problems.append(f"{pod_ref(pod)}.last_termination.finished_at is "
                            f"{age:.0f}s before pods.collected_at, within "
                            f"{restart_settle_seconds}s")

    problems += cautions                          # stale status: never healthy
    if problems:
        return {"state": "degraded", "reasons": problems}
    return {"state": "healthy",                   # rule 12
            "reasons": [f"{len(ready)} of {wanted} wanted pods have a ready "
                        "main container",
                        "running_image matches desired_image",
                        f"no restart within {restart_settle_seconds}s"]}
    



    raise NotImplementedError
