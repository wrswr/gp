"""Exact, point-in-time entity resolution for the isolated research graph.

No fuzzy matching is performed: ambiguity is kept visible instead of being
silently attached to the wrong listed company.
"""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from typing import Any, Iterable

from .contracts import pit_availability


def normalize_alias(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split()).strip()


def aliases_for(instrument: dict[str, Any]) -> set[str]:
    values = [instrument.get("code"), instrument.get("name")]
    aliases = instrument.get("name_aliases", [])
    if isinstance(aliases, list):
        values.extend(aliases)
    return {alias for alias in (normalize_alias(value) for value in values) if alias}


def resolve_alias(alias: str, instruments: Iterable[dict[str, Any]], anchor_at: str) -> dict[str, Any]:
    """Resolve exact aliases using only instrument records known at anchor."""
    needle = normalize_alias(alias)
    if not needle:
        return {"status": "unresolved", "reason": "empty_alias", "instrument_ids": []}
    eligible = []
    excluded = defaultdict(int)
    for instrument in instruments:
        available, reason = pit_availability("instrument", instrument, anchor_at)
        if not available:
            excluded[reason] += 1
            continue
        if needle in aliases_for(instrument):
            eligible.append(str(instrument["instrument_id"]))
    ids = sorted(set(eligible))
    if len(ids) == 1:
        return {"status": "resolved", "reason": "exact_unique_alias", "instrument_id": ids[0], "instrument_ids": ids, "excluded": dict(sorted(excluded.items()))}
    if len(ids) > 1:
        return {"status": "ambiguous", "reason": "alias_collision", "instrument_ids": ids, "excluded": dict(sorted(excluded.items()))}
    return {"status": "unresolved", "reason": "no_pit_eligible_exact_match", "instrument_ids": [], "excluded": dict(sorted(excluded.items()))}


def find_exact_mentions(text: str, instruments: Iterable[dict[str, Any]], anchor_at: str) -> dict[str, Any]:
    """Find exact catalog names/codes in text; report the entire catalog denominator."""
    if not isinstance(text, str):
        return {"status": "invalid_text", "total_instruments": 0, "pit_eligible_instruments": 0, "matched": [], "excluded": {"invalid_text": 1}}
    catalog = list(instruments)
    haystack = normalize_alias(text)
    matches: dict[str, dict[str, Any]] = {}
    excluded = defaultdict(int)
    eligible = 0
    for instrument in catalog:
        available, reason = pit_availability("instrument", instrument, anchor_at)
        if not available:
            excluded[reason] += 1
            continue
        eligible += 1
        instrument_id = str(instrument["instrument_id"])
        for alias in aliases_for(instrument):
            # Codes are exact substrings only when bounded by non-alphanumerics;
            # names use exact normalized substring matching and can be ambiguous.
            if alias.isascii() and alias.replace(".", "").isalnum():
                import re
                present = re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", haystack) is not None
            else:
                present = alias in haystack
            if present:
                matches.setdefault(instrument_id, {"instrument_id": instrument_id, "matched_aliases": set()})["matched_aliases"].add(alias)
    result = []
    for item in matches.values():
        item["matched_aliases"] = sorted(item["matched_aliases"])
        result.append(item)
    result.sort(key=lambda item: item["instrument_id"])
    return {
        "status": "complete",
        "total_instruments": len(catalog),
        "pit_eligible_instruments": eligible,
        "matched_instruments": len(result),
        "matched": result,
        "excluded": dict(sorted(excluded.items())),
    }


def aliases_for_entity(entity: dict[str, Any]) -> set[str]:
    values = [entity.get("canonical_name"), entity.get("name"), entity.get("code")]
    aliases = entity.get("aliases", entity.get("name_aliases", []))
    if isinstance(aliases, list):
        values.extend(aliases)
    return {alias for alias in (normalize_alias(value) for value in values) if alias}


def entity_identifier(entity: dict[str, Any]) -> str | None:
    value = entity.get("entity_id", entity.get("instrument_id"))
    return value if isinstance(value, str) and value else None


def find_exact_entity_mentions(text: str, entities: Iterable[dict[str, Any]], anchor_at: str) -> dict[str, Any]:
    """Resolve exact PIT aliases for companies, products, industries and objects."""
    if not isinstance(text, str):
        return {"status": "invalid_text", "requested_entities": 0, "pit_eligible_entities": 0, "matches": [], "excluded": {"invalid_text": 1}}
    catalog = list(entities)
    haystack = normalize_alias(text)
    matched: dict[str, dict[str, Any]] = {}
    excluded = defaultdict(int)
    eligible = 0
    for entity in catalog:
        kind = "instrument" if isinstance(entity, dict) and "instrument_id" in entity else "entity"
        available, reason = pit_availability(kind, entity, anchor_at)
        if not available:
            excluded[reason] += 1
            continue
        identifier = entity_identifier(entity)
        if not identifier:
            excluded["entity_identifier_missing"] += 1
            continue
        eligible += 1
        for alias in aliases_for_entity(entity):
            if alias.isascii() and alias.replace(".", "").isalnum():
                import re
                present = re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", haystack) is not None
            else:
                present = alias in haystack
            if present:
                row = matched.setdefault(identifier, {"entity_id": identifier, "entity_type": entity.get("entity_type", "company"), "matched_aliases": set(), "positions": []})
                row["matched_aliases"].add(alias)
                row["positions"].extend(position for position in range(len(haystack)) if haystack.startswith(alias, position))
    rows = []
    for row in matched.values():
        row["matched_aliases"] = sorted(row["matched_aliases"])
        row["first_position"] = min(row.pop("positions"), default=len(haystack))
        rows.append(row)
    rows.sort(key=lambda item: (item["first_position"], item["entity_id"]))
    return {
        "status": "complete", "requested_entities": len(catalog), "pit_eligible_entities": eligible,
        "matched_entities": len(rows), "matches": rows, "excluded": dict(sorted(excluded.items())),
    }
