"""Unit 4: the evidence collected during one triage run.

Each tool result gets an id, E1, E2, E3 ..., in the order it arrived. The
list is append-only: nothing is removed or changed, so an id always points
at the same evidence, and the next id never repeats an old one.
"""

from __future__ import annotations

import copy
from typing import Any


class EvidenceLog:
    def __init__(self) -> None:
        self._items: list[dict[str, Any]] = []

    def add(self, tool: str, target: str, result: Any) -> str:
        """Store one tool result and return its new id."""
        evidence_id = f"E{len(self._items) + 1}"
        self._items.append({"id": evidence_id, "tool": tool,
                            "target": target,
                            "result": copy.deepcopy(result)})
        return evidence_id

    def ids(self) -> list[str]:
        """Every id collected so far, in order. For check_citations."""
        return [item["id"] for item in self._items]

    def items(self) -> list[dict[str, Any]]:
        """A copy of everything collected, so callers cannot change it."""
        return copy.deepcopy(self._items)
