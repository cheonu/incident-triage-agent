"""Target configuration: one immutable record per target identifier.

A tool receives only an identifier such as "production". The server resolves
it to one TargetConfig, and every value used to talk to the cluster comes
from that single object: namespace, workload, container name. The model
never supplies any of them.

Values are checked when the config is built, so a bad value is a startup
error. Nothing downstream re-checks it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

NAME_PATTERN = re.compile(r"^(?=.{1,63}$)[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def check_name(field: str, value: object) -> None:
    """Raise ValueError unless value is a valid name. Say which field."""
    if not isinstance(value, str) or not NAME_PATTERN.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase name of letters, "
                         "digits and hyphens, at most 63 characters")


@dataclass(frozen=True)
class TargetConfig:
    identifier: str
    host: str
    health_url: str
    namespace: str
    workload: str
    container_name: str
    # How long after a container restart the target counts as settled.
    # A restart more recent than this grades the target degraded.
    restart_settle_seconds: int

    def __post_init__(self) -> None:
        for field in ("identifier", "namespace", "workload", "container_name"):
            check_name(field, getattr(self, field))
        if not isinstance(self.health_url, str):
            raise ValueError("health_url must be an https URL")
        parts = urlparse(self.health_url)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("health_url must be an https URL")
        if (isinstance(self.restart_settle_seconds, bool)
                or not isinstance(self.restart_settle_seconds, int)
                or self.restart_settle_seconds <= 0):
            raise ValueError("restart_settle_seconds must be a positive "
                             "whole number of seconds")
        if parts.hostname != self.host:
            raise ValueError("health_url host must equal host")

TARGETS: dict[str, TargetConfig] = {
    "production": TargetConfig(
        identifier="production", host="cananswer.ca",
        health_url="https://cananswer.ca/healthz",
        namespace="default", workload="receptionist",
        container_name="receptionist", restart_settle_seconds=1800),
    "demo": TargetConfig(
        identifier="demo", host="demo.cananswer.ca",
        health_url="https://demo.cananswer.ca/healthz",
        namespace="client-demo", workload="receptionist",
        container_name="receptionist", restart_settle_seconds=1800),
}
