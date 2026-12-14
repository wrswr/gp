"""Read-only assembly from a hash-pinned preregistered slot manifest.

No discovery by latest/model name, no writes, no labels synthesized. An external
trusted freeze must pin expected_sha256; hashing a new manifest is not evidence
of historical preregistration. Routes deliberately do not call this module yet.
"""
from collections import Counter
from datetime import date, datetime
import re

from research.knowledge_graph.contracts import sha256_json, validate_record
from research.knowledge_graph.labels import target_anchor_day, build_label
from research.knowledge_graph.store import KnowledgeGraphStore
from zoneinfo import ZoneInfo

SCHEMA = "paired-ledger-cohort-v1"


def _time(value):
    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timezone_required")
    return value


def _read(store, kind, ref):
    if not isinstance(ref, dict):
        return None, "reference_missing"
    try:
        if isinstance(ref["revision"], bool) or not isinstance(ref["revision"], int):
            return None, "reference_revision_invalid"
        item = store.get_record(kind, ref["record_id"], revision=ref["revision"])
        if item is None:
            return None, "ledger_missing"
        payload = validate_record(kind, item["payload"])
        if (item["record_id"] != ref["record_id"] or item["revision"] != ref["revision"]
                or item["payload_sha256"] != ref["payload_sha256"]
                or sha256_json(payload) != ref["payload_sha256"]):
            return None, "ledger_hash_mismatch"
        identity = {"forecast_snapshot": "snapshot_id", "label_event": "label_id"}[kind]
        if payload[identity] != item["record_id"] or payload["revision"] != item["revision"]:
            return None, "ledger_identity_mismatch"
        return item, None
    except (KeyError, TypeError, ValueError):
        return None, "ledger_contract_invalid"



def _mature_evidence_error(store, snapshot, label):
    """Rebuild against actual immutable rows, never payload self-assertions."""
    try:
        payload = snapshot["payload"]
        meta = label.get("metadata", {})
        expected_hashes = meta.get("future_bar_payload_sha256s")
        if not callable(getattr(store, "iter_records", None)) or not isinstance(expected_hashes, list) or len(expected_hashes) != 3:
            return "maturity_evidence_missing"
        anchor_day = target_anchor_day(payload)
        maturity = _time(label["matured_at"])
        end_day = maturity.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        anchor_rows, future_rows, hashes = [], [], set()
        for row in store.iter_records("bar", instrument_id=payload["instrument_id"], frequency="1d",
                                      trade_date_from=anchor_day.isoformat(), trade_date_to=end_day):
            ok, _ = KnowledgeGraphStore.record_ledger_integrity(row)
            if not ok:
                return "maturity_evidence_invalid"
            bar = row["payload"]
            if _time(row["created_at"]) > maturity or _time(bar["collected_at"]) > maturity:
                continue
            bar = dict(bar)
            bar["metadata"] = {**bar.get("metadata", {}),
                               "_kg_ledger_payload_sha256": row["payload_sha256"],
                               "_kg_ledger_created_at": row["created_at"]}
            if bar["trade_date"] == anchor_day.isoformat():
                if row["payload_sha256"] == meta.get("anchor_bar_payload_sha256") and _time(row["created_at"]) <= _time(payload["anchor_at"]):
                    anchor_rows.append(bar)
            else:
                future_rows.append(bar)
                hashes.add(row["payload_sha256"])
        if len(anchor_rows) != 1 or not set(expected_hashes).issubset(hashes):
            return "maturity_evidence_missing"
        ref = meta.get("market_calendar_ref")
        if not isinstance(ref, dict):
            return "maturity_evidence_missing"
        calendar = store.get_record("market_calendar", ref.get("record_id"), revision=ref.get("revision"))
        if calendar is None:
            return "maturity_evidence_missing"
        ok, _ = KnowledgeGraphStore.record_ledger_integrity(calendar)
        if not ok or calendar["payload_sha256"] != ref.get("payload_sha256"):
            return "maturity_evidence_invalid"
        cal = calendar["payload"]
        last_day = label["bar_dates"][-1]
        if (_time(calendar["created_at"]) > maturity or _time(cal["collected_at"]) > maturity
                or cal["coverage_status"] != "complete" or cal["exchange"] != anchor_rows[0]["exchange"]
                or cal["start_date"] > anchor_day.isoformat() or cal["end_date"] < last_day):
            return "maturity_evidence_invalid"
        source = store.get_record("source_document", cal["source_doc_id"], revision=cal["source_doc_revision"])
        if source is None:
            return "maturity_evidence_missing"
        ok, _ = KnowledgeGraphStore.record_ledger_integrity(source)
        doc = source["payload"]
        if (not ok or source["payload_sha256"] != cal["source_doc_payload_sha256"]
                or doc["content_sha256"] != cal["content_sha256"] or doc["source_id"] != cal["source_id"]
                or _time(source["created_at"]) > maturity
                or doc["capture_status"] != "captured" or doc["license_scope"] not in {"internal_research", "internal_display", "redistribution"}
                or doc["time_precision"] != "instant" or _time(doc["first_seen_at"]) > maturity
                or _time(doc["published_at"]) > maturity):
            return "maturity_evidence_invalid"
        sessions = [day for day in cal["open_sessions"] if anchor_day.isoformat() <= day <= last_day]
        if anchor_day.isoformat() not in sessions or last_day not in sessions:
            return "maturity_evidence_invalid"
        rebuilt = build_label(payload, future_rows, anchor_bar=anchor_rows[0], market_sessions=sessions,
                              calendar_ref=ref, matured_at=label["matured_at"], revision=label["revision"])
        if rebuilt["status"] != "matured" or sha256_json(rebuilt) != sha256_json(label):
            return "label_evidence_rebuild_mismatch"
        return None
    except (KeyError, TypeError, ValueError, AttributeError):
        return "maturity_evidence_invalid"


def assemble_paired_ledger_rows(store, *, cohort, expected_sha256, ledger_index, expected_index_sha256, as_of):
    """Enumerate all frozen slots and resolve exact ledger revisions.

    cohort slots freeze the requested identities before the anchor. A separately
    hash-pinned post-run index resolves exact forecast/label revisions; future
    forecast or label hashes must never be represented as preregistered facts.
    Missing/invalid facts remain explicit slots; ambiguous/mismatched labels are
    excluded rather than allowing the evaluator to score an unrelated label.
    """
    if cohort.get("schema_version") == SCHEMA:
        if sha256_json(cohort) != expected_sha256:
            raise ValueError("cohort_hash_or_schema_mismatch")
    elif cohort.get("schema_version") == 1 and isinstance(cohort.get("cohort_id"), str):
        # The KG registration path supplies its complete immutable record, not
        # the legacy assembler manifest. Validate the full contract and the
        # exact ledger payload digest; never project away binding fields.
        try:
            validated = validate_record("paired_cohort", dict(cohort))
        except (TypeError, ValueError):
            raise ValueError("cohort_hash_or_schema_mismatch")
        if (sha256_json(validated) != expected_sha256
                or cohort["cohort_id"] != sha256_json({key: value for key, value in cohort.items() if key != "cohort_id"})):
            raise ValueError("cohort_hash_or_schema_mismatch")
    else:
        raise ValueError("cohort_hash_or_schema_mismatch")
    if sha256_json(ledger_index) != expected_index_sha256:
        raise ValueError("ledger_index_hash_mismatch")
    if set(ledger_index) - {s["slot_id"] for s in cohort["slots"]}:
        raise ValueError("ledger_index_extra_slot")
    now, frozen = _time(as_of), _time(cohort["frozen_at"])
    if frozen > now or not cohort.get("paired_experiment_id"):
        raise ValueError("cohort_not_frozen")
    for side in ("m0", "m1"):
        if not re.fullmatch(r"[0-9a-f]{64}", cohort[side].get("trial_spec_sha256", "")):
            raise ValueError("trial_hash_invalid")
    slots = cohort["slots"]
    seen = set()
    for slot in slots:
        if not slot.get("slot_id") or slot["slot_id"] in seen:
            raise ValueError("slot_identity_duplicate_or_missing")
        seen.add(slot["slot_id"])
        if not slot.get("instrument_id") or not slot.get("target_version") or not slot.get("horizon"):
            raise ValueError("slot_identity_incomplete")
        if not (frozen <= _time(slot["cutoff_at"]) <= _time(slot["anchor_at"]) <= now):
            raise ValueError("slot_freeze_cutoff_order_invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", slot.get("universe_roster_sha256", "")):
            raise ValueError("roster_hash_invalid")
        if slot["target_version"] == "next_3_valid_stock_bars_v1" and (
            isinstance(slot["horizon"], bool) or slot["horizon"] != 3
        ):
            raise ValueError("target_horizon_mismatch")
        if slot["target_version"] != cohort["target_version"]:
            raise ValueError("slot_target_mismatch")
    rows, counts = [], Counter()
    for slot in slots:
        reasons = []
        refs = ledger_index.get(slot["slot_id"], {})
        row = {key: slot[key] for key in ("slot_id", "instrument_id", "anchor_at", "universe_roster_sha256")}
        labels = []
        for side in ("m0", "m1"):
            snapshot, error = _read(store, "forecast_snapshot", refs.get(side))
            if snapshot:
                p = snapshot["payload"]
                metadata = p.get("metadata", {})
                expected = cohort[side]
                valid = (
                    p["instrument_id"] == slot["instrument_id"] and p["anchor_at"] == slot["anchor_at"]
                    and p["target_version"] == slot["target_version"]
                    and p["model_version"] == expected["model_version"]
                    and p["factor_set_version"] == expected["factor_set_version"]
                    and metadata.get("paired_experiment_id") == cohort["paired_experiment_id"]
                    and metadata.get("trial_spec_sha256") == expected["trial_spec_sha256"]
                    and metadata.get("universe_roster_sha256") == slot["universe_roster_sha256"]
                    and metadata.get("horizon") == slot["horizon"]
                    and metadata.get("decision_cutoff_at") == slot["cutoff_at"]
                    and _time(p["created_at"]) <= now
                )
                if not valid:
                    snapshot, error = None, "snapshot_frozen_identity_mismatch"
            row[side] = snapshot
            if error:
                reasons.append(side + ":" + error)
            label, error = _read(store, "label_event", refs.get(side + "_label"))
            if label and snapshot:
                p = label["payload"]
                if p["snapshot_id"] != snapshot["record_id"] or p["target_version"] != slot["target_version"]:
                    label, error = None, "label_snapshot_or_target_mismatch"
                elif p["status"] == "matured":
                    try:
                        anchor_day = target_anchor_day(snapshot["payload"])
                        if any(date.fromisoformat(day) <= anchor_day for day in p["bar_dates"]):
                            label, error = None, "label_pre_anchor_bar"
                        elif _time(p["matured_at"]) > now or _time(p["matured_at"]) <= _time(slot["anchor_at"]):
                            label, error = None, "label_maturity_time_invalid"
                        else:
                            error = _mature_evidence_error(store, snapshot, p)
                            if error:
                                label = None
                    except (KeyError, TypeError, ValueError):
                        label, error = None, "label_target_anchor_invalid"
            elif label:
                label, error = None, "label_snapshot_unavailable"
            labels.append(label)
            if error:
                reasons.append(side + ":" + error)
        row["label"] = None
        if all(labels):
            # Different snapshot IDs require distinct label records; outcomes
            # and underlying bar evidence must still be identical for pairing.
            fields = ("target_version", "bar_dates", "bar_sha256s", "actual_session_span",
                      "return_value", "direction", "status", "matured_at")
            if all(labels[0]["payload"][k] == labels[1]["payload"][k] for k in fields):
                row["label"] = labels[0]
            else:
                reasons.append("paired_label_outcome_mismatch")
        row["assembly_reasons"] = sorted(reasons)
        counts.update(reasons)
        rows.append(row)
    return {"schema_version": "paired-ledger-assembly-v1", "status": "assembled",
            "effect_status": "not_confirmed", "cohort_sha256": expected_sha256, "ledger_index_sha256": expected_index_sha256,
            "requested_slots": len(slots), "rows": rows, "rows_sha256": sha256_json(rows),
            "missing_by_reason": dict(sorted(counts.items())), "as_of": as_of}
