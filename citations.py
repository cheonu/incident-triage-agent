"""Unit 4: keep only the claims that cite evidence that was really collected.

The model's answer is untrusted input. A claim survives only if it is a dict
with text and a list of citations, and every id it cites exists.
"""

from __future__ import annotations

from typing import Any


def check_citations(claims: Any, evidence_ids: list[str]) -> dict[str, Any]:
    """Split claims into kept and dropped.

    claims        what the model returned: a list of {"text", "cites"}
    evidence_ids  the ids of evidence actually collected, for example
                  ["E1", "E2"]

    Returns {"kept": [...], "dropped": [{"text", "reason"}]}.
    """
    known = set(evidence_ids)
    kept, dropped = [], []
    if not isinstance(claims, list):
        return {"kept": [], "dropped": [{"text": None,
                                         "reason": "answer was not a list"}]}
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get("text"), str):
            dropped.append({"text": None, "reason": "malformed claim"})
            continue
        text = claim["text"]
        if not text.strip():
            dropped.append({"text": text, "reason": "empty claim"})
            continue
        cites = claim.get("cites")
        if not isinstance(cites, list) or not cites:
            dropped.append({"text": text, "reason": "no citation"})
            continue
        unknown = [c for c in cites if c not in known]
        if unknown:
            dropped.append({"text": text,
                            "reason": f"cites unknown evidence {unknown}"})
            continue
        kept.append({"text": text, "cites": cites})
    return {"kept": kept, "dropped": dropped}
