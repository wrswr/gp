from copy import deepcopy

import pytest



from analysis.research.paired_probability_evaluator import evaluate_paired_probability
from analysis.research.raw_score_snapshot import build_raw_score_candidate_snapshot
from research.knowledge_graph.contracts import sha256_json


ANCHOR = "2026-10-01T15:00:00+08:00"
ROSTER = "a" * 64


def _manifest():
    files = [{"path": "synthetic_pipeline.py", "sha256": "a" * 64}]
    result = {"status": "complete", "pipeline_version": "synthetic-v1", "expected_file_count": 1, "hashed_file_count": 1, "failures": {}, "files": files}
    result["pipeline_code_sha256"] = sha256_json({"version": result["pipeline_version"], "files": files})
    return result


def _snapshot(method: str, raw_score: float):
    result = build_raw_score_candidate_snapshot(
        instrument_id="000001", anchor_at=ANCHOR, created_at="2026-10-01T15:01:00+08:00",
        target_version="next_3_valid_stock_bars_v1", model_version=method,
        factor_set_version=method + "-factors", candidate_model_snapshot_id=method + "-model",
        raw_score=raw_score, input_refs=[{"kind": "factor_observation", "sha256": "b" * 64}],
        feature_values={"return_3d": 0.02}, retrieval_snapshot={"status": "not_requested"},
        pipeline_manifest=_manifest(), request_id="paired-eval-1",
    )
    snapshot = result["snapshot"]
    snapshot["metadata"]["universe_roster_sha256"] = ROSTER
    return {"record_id": snapshot["snapshot_id"], "revision": snapshot["revision"], "payload_sha256": sha256_json(snapshot), "payload": snapshot}


def _label(direction: str = "up", *, status: str = "matured"):
    snapshot_id = "label-source-1"
    payload = {
        "schema_version": 1, "revision": 1,
        "label_id": sha256_json({"snapshot_id": snapshot_id, "target_version": "next_3_valid_stock_bars_v1"}),
        "snapshot_id": snapshot_id, "target_version": "next_3_valid_stock_bars_v1",
        "bar_dates": ["2026-10-02", "2026-10-05", "2026-10-06"] if status == "matured" else [],
        "bar_sha256s": ["1" * 64, "2" * 64, "3" * 64] if status == "matured" else [],
        "actual_session_span": 3 if status == "matured" else 0,
        "return_value": 0.1 if status == "matured" else None,
        "direction": direction if status == "matured" else "unknown",
        "status": status,
        "matured_at": "2026-10-06T16:00:00+08:00" if status == "matured" else None,
        "missing_reason": None if status == "matured" else "synthetic_immature",
    }
    return {"record_id": payload["label_id"], "revision": 1, "payload_sha256": sha256_json(payload), "payload": payload}


def _row(m0, m1, label=None, *, roster=ROSTER):
    return {"slot_id": "slot-1", "instrument_id": "000001", "anchor_at": ANCHOR, "universe_roster_sha256": roster, "m0": m0, "m1": m1, "label": label or _label()}



from analysis.research.paired_ledger_assembler import assemble_paired_ledger_rows
from analysis.research.paired_probability_evaluator import evaluate_paired_probability
from research.knowledge_graph.contracts import sha256_json


class Store:
    def __init__(self, items):
        self.items = items

    def get_record(self, kind, record_id, revision):
        return deepcopy(self.items.get((kind, record_id, revision)))


def case(status="matured", direction="up"):
    cohort = {"schema_version": "paired-ledger-cohort-v1", "paired_experiment_id": "experiment",
              "frozen_at": "2026-09-30T15:00:00+08:00", "target_version": "next_3_valid_stock_bars_v1",
              "m0": {"model_version": "m0", "factor_set_version": "m0-factors", "trial_spec_sha256": "c" * 64},
              "m1": {"model_version": "m1", "factor_set_version": "m1-factors", "trial_spec_sha256": "d" * 64},
              "slots": [{"slot_id": "slot-1", "instrument_id": "000001", "anchor_at": ANCHOR,
                         "cutoff_at": ANCHOR, "horizon": 3, "target_version": "next_3_valid_stock_bars_v1",
                         "universe_roster_sha256": ROSTER}]}
    items, refs = {}, {}
    for side, score in (("m0", -.4), ("m1", .8)):
        snap = _snapshot(side, score)
        snap["payload"]["metadata"].update(paired_experiment_id="experiment", trial_spec_sha256=cohort[side]["trial_spec_sha256"],
                                           horizon=3, decision_cutoff_at=ANCHOR)
        snap["payload_sha256"] = sha256_json(snap["payload"])
        label = _label(status=status, direction=direction)
        if direction == "flat" and status == "matured":
            label["payload"]["return_value"] = 0
        label["payload"]["snapshot_id"] = snap["record_id"]
        label["payload"]["label_id"] = sha256_json({"snapshot_id": snap["record_id"], "target_version": cohort["target_version"]})
        label["record_id"] = label["payload"]["label_id"]
        label["payload_sha256"] = sha256_json(label["payload"])
        for key, kind, record in ((side, "forecast_snapshot", snap), (side + "_label", "label_event", label)):
            refs[key] = {k: record[k] for k in ("record_id", "revision", "payload_sha256")}
            items[kind, record["record_id"], record["revision"]] = record
    return cohort, {"slot-1": refs}, Store(items)


def assemble(cohort, index, store):
    return assemble_paired_ledger_rows(store, cohort=cohort, expected_sha256=sha256_json(cohort),
                                      ledger_index=index, expected_index_sha256=sha256_json(index),
                                      as_of="2026-10-07T16:00:00+08:00")


def evaluate(rows):
    return evaluate_paired_probability(paired_experiment_id="experiment", trial_version_id="m1",
                                      target_version="next_3_valid_stock_bars_v1", rows=rows,
                                      sampling_seed=17, created_at="2026-10-07T16:00:00+08:00")


@pytest.mark.parametrize("status,direction,scored", [("matured", "up", 0), ("matured", "flat", 0), ("immature", "up", 0)])
def test_retains_all_slots_and_only_scores_mature_nonflat_pairs(status, direction, scored):
    cohort, index, store = case(status, direction)
    missing = deepcopy(cohort["slots"][0]); missing["slot_id"] = "no-forecast"
    cohort["slots"].append(missing)
    result = assemble(cohort, index, store)
    assert result["requested_slots"] == len(result["rows"]) == 2
    report = evaluate(result["rows"])
    assert report["metrics"]["requested_slots"] == 2
    assert report["metrics"]["paired_scored_rows"] == scored
    assert result["effect_status"] == "not_confirmed"
    if not scored:
        assert report["status"] == "not_evaluable"


@pytest.mark.parametrize("mutation", ["hash", "identity", "target", "horizon", "cutoff", "label_binding", "future_label", "abstain"])
def test_rejects_cross_slot_or_corrupt_facts_without_shrinking_denominator(mutation):
    cohort, index, store = case()
    ref = index["slot-1"]["m1"]
    record = store.items["forecast_snapshot", ref["record_id"], ref["revision"]]
    if mutation == "hash":
        record["payload_sha256"] = "f" * 64
    elif mutation in ("identity", "target", "horizon", "cutoff", "abstain"):
        payload = record["payload"]
        if mutation == "identity": payload["instrument_id"] = "unrelated"
        elif mutation == "target": payload["target_version"] = "other"
        elif mutation == "horizon": payload["metadata"]["horizon"] = 5
        elif mutation == "cutoff": payload["metadata"]["decision_cutoff_at"] = "2026-10-01T14:00:00+08:00"
        else: payload["metadata"]["candidate_forecasts"]["status"] = "abstained"
        record["payload_sha256"] = ref["payload_sha256"] = sha256_json(payload)
    else:
        ref = index["slot-1"]["m1_label"]
        label = store.items["label_event", ref["record_id"], ref["revision"]]
        if mutation == "label_binding": label["payload"]["snapshot_id"] = "unrelated"
        else: label["payload"]["matured_at"] = "2026-10-08T16:00:00+08:00"
        label["payload_sha256"] = ref["payload_sha256"] = sha256_json(label["payload"])
    result = assemble(cohort, index, store)
    report = evaluate(result["rows"])
    assert report["metrics"]["requested_slots"] == 1
    assert report["metrics"]["paired_scored_rows"] == 0


def test_requires_external_hash_pin_and_rejects_duplicate_slots():
    cohort, index, store = case()
    with pytest.raises(ValueError, match="hash_or_schema"):
        assemble_paired_ledger_rows(store, cohort=cohort, expected_sha256="f" * 64,
                                   ledger_index=index, expected_index_sha256=sha256_json(index), as_of="2026-10-07T16:00:00+08:00")
    cohort["slots"].append(deepcopy(cohort["slots"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        assemble(cohort, index, store)


def test_reads_exact_revisions_from_real_temporary_ledger(tmp_path):
    from research.knowledge_graph.store import KnowledgeGraphStore
    cohort, index, fake = case()
    store = KnowledgeGraphStore(tmp_path / "ledger", allowed_root=tmp_path)
    for (kind, _, _), record in fake.items.items():
        store.append(kind, record["payload"])
    before = store.count()
    result = assemble(cohort, index, store)
    assert result["requested_slots"] == 1
    assert evaluate(result["rows"])["metrics"]["paired_scored_rows"] == 0
    assert "m0:maturity_evidence_missing" in result["missing_by_reason"]
    assert store.count() == before


@pytest.mark.parametrize("field,value,reason", [("horizon", 5, "horizon"), ("universe_roster_sha256", "", "roster_hash")])
def test_invalid_frozen_identity_is_rejected(field, value, reason):
    cohort, index, store = case()
    cohort["slots"][0][field] = value
    with pytest.raises(ValueError, match=reason):
        assemble(cohort, index, store)


@pytest.mark.parametrize("dates,reason", [
    (["2026-09-25", "2026-09-28", "2026-09-29"], "label_pre_anchor_bar"),
    (["2026-10-01", "2026-10-05", "2026-10-06"], "label_pre_anchor_bar"),
    (["2026-10-02", "2026-10-05", "2026-10-06"], "maturity_evidence_missing"),
])
def test_mature_label_needs_post_anchor_bars_and_verified_maturity_evidence(dates, reason):
    cohort, index, store = case()
    for side in ("m0", "m1"):
        ref = index["slot-1"][side + "_label"]
        record = store.items["label_event", ref["record_id"], ref["revision"]]
        record["payload"]["bar_dates"] = dates
        record["payload"]["metadata"] = {
            "future_bar_payload_sha256s": ["1" * 64, "2" * 64, "3" * 64],
            "anchor_bar_payload_sha256": "a" * 64,
            "market_calendar_ref": {"payload_sha256": "b" * 64},
            "reason": "three_valid_bars_and_pit_calendar_verified",
        }
        record["payload_sha256"] = ref["payload_sha256"] = sha256_json(record["payload"])
    result = assemble(cohort, index, store)
    assert result["requested_slots"] == len(result["rows"]) == 1
    assert "m0:" + reason in result["missing_by_reason"]
    report = evaluate(result["rows"])
    assert report["status"] == "not_evaluable"
    assert report["metrics"]["paired_scored_rows"] == 0


def test_target_anchor_day_fallback_uses_market_timezone():
    from research.knowledge_graph.labels import target_anchor_day
    assert target_anchor_day({"anchor_at": "2026-10-01T17:00:00Z"}).isoformat() == "2026-10-02"


def _evidence_case(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import research.knowledge_graph.store as store_module
    from research.knowledge_graph.store import KnowledgeGraphStore
    from research.knowledge_graph.labels import build_label
    from tests.test_knowledge_graph_t5_labels_evaluation import _bar

    class ClockType(type):
        def __instancecheck__(cls, value):
            return isinstance(value, datetime)

    class Clock(datetime, metaclass=ClockType):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(store_module, "datetime", Clock)
    cohort, index, fake = case()
    store = KnowledgeGraphStore(tmp_path / "evidence", allowed_root=tmp_path)
    doc = {"schema_version": 1, "revision": 1, "doc_id": "calendar-doc", "source_id": "calendar-source",
           "content_sha256": "a" * 64, "published_at": "2026-09-01T10:00:00+08:00",
           "first_seen_at": "2026-09-01T10:00:00+08:00", "time_precision": "instant",
           "capture_status": "captured", "license_scope": "internal_research"}
    store.append("source_document", doc)
    cal = {"schema_version": 1, "revision": 1, "calendar_id": "calendar",
           "exchange": "SSE", "start_date": "2026-10-01", "end_date": "2026-10-06",
           "open_sessions": ["2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06"],
           "source_id": doc["source_id"], "source_doc_id": doc["doc_id"], "source_doc_revision": 1,
           "source_doc_payload_sha256": sha256_json(doc), "collected_at": "2026-09-01T10:00:00+08:00",
           "coverage_status": "complete", "content_sha256": doc["content_sha256"]}
    cal["calendar_id"] = sha256_json({k: cal[k] for k in ("exchange", "start_date", "end_date", "open_sessions", "source_id", "source_doc_id", "source_doc_revision", "source_doc_payload_sha256", "content_sha256")})
    store.append("market_calendar", cal)
    ref = {"record_type": "market_calendar", "record_id": cal["calendar_id"], "revision": 1, "payload_sha256": sha256_json(cal)}
    bars = []
    for day in cal["open_sessions"]:
        bar = _bar(day)
        bar["metadata"] = {"instrument_id": "000001"}
        bar["collected_at"] = day + ("T14:00:00+08:00" if day == "2026-10-01" else "T16:00:00+08:00")
        store.append("bar", bar)
        row = store.get_record("bar", bar["bar_id"], revision=1)
        bar = deepcopy(row["payload"])
        bar["metadata"].update(_kg_ledger_created_at=row["created_at"], _kg_ledger_payload_sha256=row["payload_sha256"])
        bars.append(bar)
    for side in ("m0", "m1"):
        snap_ref = index["slot-1"][side]
        snap = fake.items["forecast_snapshot", snap_ref["record_id"], 1]
        store.append("forecast_snapshot", snap["payload"])
        label = build_label(snap["payload"], bars[1:], anchor_bar=bars[0],
                            market_sessions=cal["open_sessions"], calendar_ref=ref,
                            matured_at="2026-10-06T17:00:00+08:00")
        assert label["status"] == "matured"
        store.append("label_event", label)
        row = store.get_record("label_event", label["label_id"], revision=1)
        index["slot-1"][side + "_label"] = {k: row[k] for k in ("record_id", "revision", "payload_sha256")}
    return cohort, index, store


def test_verified_mature_label_from_real_ledger_can_be_scored(tmp_path, monkeypatch):
    cohort, index, store = _evidence_case(tmp_path, monkeypatch)
    before = store.count()
    result = assemble(cohort, index, store)
    assert result["missing_by_reason"] == {}
    assert evaluate(result["rows"])["metrics"]["paired_scored_rows"] == 1
    assert result["effect_status"] == "not_confirmed"
    assert store.count() == before


@pytest.mark.parametrize("fault", ["missing_bar", "missing_calendar", "payload_hash", "row_hash", "late_collection", "fake_metadata", "wrong_order", "ambiguous_bar"])
def test_real_ledger_evidence_fault_keeps_slot_unscored(tmp_path, monkeypatch, fault):
    cohort, index, store = _evidence_case(tmp_path, monkeypatch)
    original_iter, original_get = store.iter_records, store.get_record

    def rows(kind, **kwargs):
        for row in original_iter(kind, **kwargs):
            row = deepcopy(row)
            if kind == "bar" and row["payload"]["trade_date"] == "2026-10-06":
                if fault == "missing_bar": continue
                if fault == "payload_hash": row["payload_sha256"] = "f" * 64
                if fault in ("row_hash", "late_collection"):
                    row["payload"]["row_sha256" if fault == "row_hash" else "collected_at"] = (
                        "e" * 64 if fault == "row_hash" else "2026-10-08T16:00:00+08:00")
                    row["payload_sha256"] = sha256_json(row["payload"])
                if fault == "ambiguous_bar":
                    other = deepcopy(row)
                    other["record_id"] = other["payload"]["bar_id"] = "competing-bar"
                    other["payload"]["row_sha256"] = "e" * 64
                    other["payload_sha256"] = sha256_json(other["payload"])
                    yield other
            yield row

    def get(kind, record_id, revision=None):
        if fault == "missing_calendar" and kind == "market_calendar": return None
        row = original_get(kind, record_id, revision=revision)
        if row and kind == "label_event" and fault in ("fake_metadata", "wrong_order"):
            row = deepcopy(row)
            if fault == "fake_metadata": row["payload"]["metadata"]["future_bar_payload_sha256s"][2] = "f" * 64
            else: row["payload"]["bar_dates"] = list(reversed(row["payload"]["bar_dates"]))
            row["payload_sha256"] = sha256_json(row["payload"])
            for side in ("m0_label", "m1_label"):
                if index["slot-1"][side]["record_id"] == record_id:
                    index["slot-1"][side]["payload_sha256"] = row["payload_sha256"]
        return row

    # Freeze adversarial label refs before assembly, not while hashing index.
    if fault in ("fake_metadata", "wrong_order"):
        for side in ("m0_label", "m1_label"):
            get("label_event", index["slot-1"][side]["record_id"], revision=1)
    monkeypatch.setattr(store, "iter_records", rows)
    monkeypatch.setattr(store, "get_record", get)
    result = assemble(cohort, index, store)
    assert result["requested_slots"] == len(result["rows"]) == 1
    assert result["missing_by_reason"]
    assert evaluate(result["rows"])["metrics"]["paired_scored_rows"] == 0
