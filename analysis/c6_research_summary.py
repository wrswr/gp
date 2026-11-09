"""Fail-closed reader for the frozen, aggregate-only C6 F4 research summary."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


SUMMARY_SHA256 = "6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00"
SUMMARY_RELATIVE_PATH = Path("data_store") / "c6_f4_research_summary.json"


def load_c6_research_summary(project_root: str | Path) -> dict[str, Any]:
    """Read an immutable aggregate artifact; never touches market data or storage."""
    path = Path(project_root).resolve() / SUMMARY_RELATIVE_PATH
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SUMMARY_SHA256:
        raise ValueError("c6_research_summary_integrity_mismatch")
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("schema") != "lumo-c6-f4-research-summary-v1":
        raise ValueError("c6_research_summary_schema_unsupported")
    if payload.get("effect_status") != "not_confirmed":
        raise ValueError("c6_research_summary_effect_status_invalid")
    horizons = payload.get("horizons")
    if not isinstance(horizons, list) or [row.get("sessions") for row in horizons] != [1, 2, 3]:
        raise ValueError("c6_research_summary_horizons_invalid")
    for row in horizons:
        if row.get("requested") != 2200 or row.get("scored") != 2200:
            raise ValueError("c6_research_summary_denominator_invalid")
    payload["summary_sha256"] = SUMMARY_SHA256
    return payload
