"""Startup settings for the MCP server, read once from the environment.

Decides what the server may offer, before any tool is registered:
  - TRIAGE_KUBECONFIG unset: a valid partial setup. No kubectl runner, so
    only ping and get_health are offered. No fallback to KUBECONFIG,
    ~/.kube/config or the current kubectl context, ever.
  - TRIAGE_KUBECONFIG set but empty, missing, not a file or unreadable, or
    kubectl not installed: the operator asked for cluster access and got it
    wrong. Startup fails with the reason.
  - TRIAGE_ENABLE_LOGS exactly "1", and a runner exists: get_logs is offered.
    Any other value leaves it off.

Pure: the environment and the kubectl lookup are passed in, so tests never
touch the real ones. Notes are for stderr. Nothing here writes to stdout,
which carries MCP protocol traffic.
"""

from __future__ import annotations

import functools
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from live_collector import run_kubectl

KUBECONFIG_ENV = "TRIAGE_KUBECONFIG"
ENABLE_LOGS_ENV = "TRIAGE_ENABLE_LOGS"
KUBECTL_TIMEOUT = 20.0


class StartupError(Exception):
    """The configuration asked for something that cannot work. Do not start."""


@dataclass(frozen=True)
class ServerSettings:
    kubectl: Callable[[list[str]], str] | None
    enable_logs: bool
    notes: tuple[str, ...]


def settings_from_env(environ: Mapping[str, str], *,
                      which: Callable[[str], Any] = shutil.which
                      ) -> ServerSettings:
    """Read the two variables from environ and decide what may be offered.

    Raises StartupError for a broken cluster configuration. Returns settings
    otherwise. Reads nothing but environ, and calls which("kubectl") only
    when cluster access was requested.
    """
    notes = []
    path = environ.get(KUBECONFIG_ENV)
    if path is None:
      kubectl = None
      notes.append(f"cluster tools disabled: {KUBECONFIG_ENV} is not set")
    else:
      if not path:
        raise StartupError(f"{KUBECONFIG_ENV} is set but empty")
      if not Path(path).is_file():
        raise StartupError(f"{KUBECONFIG_ENV} does not point to a file")
      if not os.access(path, os.R_OK):
        raise StartupError(f"{KUBECONFIG_ENV} points to a file that "
                               "cannot be read")
      if not which ("kubectl"):
        raise StartupError(f"{KUBECONFIG_ENV} is set but kubectl is "
                               "not installed")
      kubectl = functools.partial(run_kubectl, kubeconfig=path,
                                    timeout=KUBECTL_TIMEOUT)

    flag = environ.get(ENABLE_LOGS_ENV)
    enable_logs = flag == "1" and kubectl is not None
    if flag == "1" and kubectl is None:
      notes.append(f"{ENABLE_LOGS_ENV} is 1 but cluster access is "
                     f"unavailable ({KUBECONFIG_ENV} is not set), so "
                     "get_logs is disabled")
    elif flag and flag != "1":
      notes.append(f'{ENABLE_LOGS_ENV} is not "1", so get_logs is disabled')
    return ServerSettings(kubectl=kubectl, enable_logs=enable_logs,
                          notes=tuple(notes))
