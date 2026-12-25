"""Unit 5: write OpenTelemetry traces of triage runs to local files.

One finished span is one JSON line. A span finishes before its parent, so in
the file a run's tool and AI spans come first and the "triage" span last.
All spans of one run share one trace_id.

Traces hold what the AI saw: evidence after for_model, so the client
business name is not in them. Files are readable by the owner only.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import IO

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor

SERVICE_NAME = "canswer-triage"


def open_private(path: Path) -> IO[str]:
    """Open a file for appending, created with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8")


def file_tracer_provider(stream: IO[str]) -> TracerProvider:
    """A provider that writes each finished span as one JSON line."""
    provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
    exporter = ConsoleSpanExporter(
        out=stream, formatter=lambda span: span.to_json(indent=None) + "\n")
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider
