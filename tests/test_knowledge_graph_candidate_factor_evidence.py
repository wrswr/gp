import unittest
from types import SimpleNamespace
from unittest.mock import patch

from research.knowledge_graph import service
from research.knowledge_graph.store import StorageBoundaryError


AS_OF = "2026-11-18T00:00:00Z"
INSTRUMENT = "instrument-001"


class _IndexedStore:
    def __init__(self, rows):
        self.rows = rows
        self.query = None
        self.queries = []

    def iter_records(self, record_type, **filters):
        query = (record_type, filters)
        self.queries.append(query)
        if self.query is None:
            self.query = query
        for row in self.rows:
            if record_type is not None and row.get("record_type") != record_type:
                continue
            if filters.get("record_id") is not None and row.get("record_id") != filters["record_id"]:
                continue
            instrument_id = filters.get("instrument_id")
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            if instrument_id is not None and payload.get("instrument_id") != instrument_id:
                continue
            yield row


def _row(record_id, factor_id, version, availability, value, *, created_at=AS_OF,
         anchor_at=AS_OF, revision=1, payload_sha256=None, instrument_id=INSTRUMENT):
    payload = {
        "instrument_id": instrument_id,
        "factor_id": factor_id,
        "factor_version": version,
        "factor_status": "candidate",
        "availability": availability,
        "value": value,
        "unit": "ratio",
        "anchor_at": anchor_at,
        "available_at": anchor_at,
    }
    return {
        "record_type": "factor_observation",
        "record_id": record_id,
        "revision": revision,
        "payload_sha256": payload_sha256 or ("a" * 64),
        "created_at": created_at,
        "payload": payload,
    }


def _integrity_row(record_id, revision, instrument_id, *, created_at=AS_OF):
    payload = {
        "schema_version": 1,
        "revision": revision,
        "observation_id": record_id,
        "factor_id": "factor-a",
        "factor_version": "v1",
        "factor_status": "candidate",
        "instrument_id": instrument_id,
        "anchor_at": AS_OF,
        "available_at": AS_OF,
        "value": 1.0,
        "unit": "ratio",
        "availability": "available",
        "input_refs": [{
            "record_type": "event", "record_id": "event-1", "revision": 1,
            "payload_sha256": "b" * 64,
        }],
        "transform_version": "v1",
    }
    return {
        "record_type": "factor_observation",
        "record_id": record_id,
        "revision": revision,
        "schema_version": 1,
        "payload_sha256": service.sha256_json(payload),
        "created_at": created_at,
        "payload": payload,
    }


class CandidateFactorEvidenceTests(unittest.TestCase):
    def test_indexed_read_keeps_null_statuses_zero_and_duplicate_versions(self):
        store = _IndexedStore([
            _row("obs-1", "factor-a", "v1", "available", 0.0),
            _row("obs-2", "factor-a", "v1", "conflict", None),
            _row("obs-3", "factor-b", "v2", "missing", None),
            _row("obs-4", "factor-c", "v3", "unknown", None),
        ])
        store.rows[0]["payload"]["input_refs"] = [{
            "record_type": "event", "record_id": "event-1", "revision": 2,
            "payload_sha256": "b" * 64,
        }]
        loaded = [
            {"record_id": row["record_id"], "revision": 1,
             "payload_sha256": row["payload_sha256"], "created_at": row["created_at"],
             "payload": row["payload"]}
            for row in store.rows
        ]
        with patch.object(service, "_load_factor_observation_refs", return_value=(loaded, {"references_seen": 4, "observation_ref_resolved": 4})):
            evidence = service._candidate_factor_evidence_for_instrument(
                store, instrument_id=INSTRUMENT, as_of=AS_OF,
            )

        self.assertEqual(store.query, ("factor_observation", {"instrument_id": INSTRUMENT}))
        self.assertEqual(evidence["status"], "partial")
        self.assertEqual(evidence["formal_scoring_status"], "not_in_formal_scoring")
        self.assertEqual(evidence["factor_universe_status"], "unknown")
        self.assertIsNone(evidence["factor_universe_denominator"])
        self.assertEqual(evidence["denominators"]["available_observations"], 1)
        self.assertEqual(len(evidence["observations"]), 4)
        self.assertEqual(evidence["observations"][0]["value"], 0.0)
        self.assertIsNone(evidence["observations"][1]["value"])
        self.assertEqual(evidence["observations"][1]["availability"], "conflict")
        self.assertEqual(evidence["observations"][2]["availability"], "missing")
        self.assertEqual(evidence["observations"][3]["availability"], "unknown")
        self.assertEqual(evidence["observations"][0]["source_refs"], [{
            "record_type": "event", "record_id": "event-1", "revision": 2,
            "payload_sha256": "b" * 64,
        }])
        self.assertEqual([row["duplicate_factor_version_count"] for row in evidence["observations"][:2]], [2, 2])
        self.assertEqual(evidence["denominators"]["indexed_ledger_revisions_visible"], 4)
        self.assertEqual(evidence["denominators"]["superseded_revisions_excluded"], 0)
        self.assertEqual(evidence["denominators"]["duplicate_factor_version_groups"], 1)

    def test_complete_scan_with_zero_available_observations_is_unknown(self):
        store = _IndexedStore([
            _row("obs-1", "factor-a", "v1", "missing", None),
            _row("obs-2", "factor-b", "v1", "unknown", None),
        ])
        loaded = [
            {"record_id": row["record_id"], "revision": 1,
             "payload_sha256": row["payload_sha256"], "created_at": row["created_at"],
             "payload": row["payload"]}
            for row in store.rows
        ]
        with patch.object(service, "_load_factor_observation_refs", return_value=(loaded, {"references_seen": 2, "observation_ref_resolved": 2})):
            evidence = service._candidate_factor_evidence_for_instrument(
                store, instrument_id=INSTRUMENT, as_of=AS_OF,
            )

        self.assertEqual(evidence["status"], "unknown")
        self.assertEqual(evidence["source_status"], "complete")
        self.assertEqual(evidence["denominators"]["available_observations"], 0)

    def test_late_ledger_arrival_is_excluded_without_rewriting_its_value(self):
        store = _IndexedStore([_row(
            "obs-late", "factor-a", "v1", "available", 1.25,
            created_at="2026-11-19T00:00:00Z",
        )])
        with patch.object(service, "_load_factor_observation_refs", return_value=([], {})):
            evidence = service._candidate_factor_evidence_for_instrument(
                store, instrument_id=INSTRUMENT, as_of=AS_OF,
            )

        self.assertEqual(evidence["status"], "unknown")
        self.assertEqual(evidence["observations"], [])
        self.assertEqual(evidence["references"], [])
        self.assertEqual(evidence["denominators"]["indexed_ledger_revisions_visible"], 0)
        self.assertEqual(evidence["denominators"]["excluded_observations"], 0)

    def test_daily_snapshot_uses_anchor_when_generated_later_and_excludes_late_factor(self):
        generated_at = "2026-11-18T01:00:00Z"
        run_started_at = "2026-11-18T01:01:00Z"
        self.assertGreater(generated_at, AS_OF)

        late = _row("obs-late-available", "factor-a", "v1", "available", 1.25)
        late["payload"]["available_at"] = "2026-11-18T00:30:00Z"
        store = _IndexedStore([late])
        instance = service.KnowledgeGraphResearchService.__new__(
            service.KnowledgeGraphResearchService,
        )
        instance.store = store
        instance._now = lambda: run_started_at
        instance._verify_p1_bar_rows = lambda **_kwargs: ([], [])
        instance._validate_input_refs = lambda *_args, **_kwargs: (True, [])
        instance.create_research_snapshot = lambda **kwargs: {
            "snapshot": {
                "metadata": {
                    "candidate_factor_evidence": kwargs["candidate_factor_evidence"],
                },
            },
        }

        candidates = {
            "status": "available", "factor_evidence": {},
            "baselines": {}, "overall_reason_codes": [],
        }
        loaded = {
            "record_id": late["record_id"], "revision": late["revision"],
            "payload_sha256": late["payload_sha256"],
            "created_at": late["created_at"], "payload": late["payload"],
        }

        def load_refs(_store, refs, *, anchor_at, training_cutoff, expected_instrument_id):
            self.assertEqual(anchor_at, AS_OF)
            self.assertEqual(training_cutoff, AS_OF)
            self.assertEqual(expected_instrument_id, INSTRUMENT)
            eligible = []
            excluded = 0
            for ref in refs:
                if ref.get("record_id") != loaded["record_id"]:
                    continue
                available, _reason = service.pit_availability(
                    "factor_observation", loaded["payload"], anchor_at,
                )
                if available:
                    eligible.append(loaded)
                else:
                    excluded += 1
            audit = {"references_seen": len(refs)}
            if excluded:
                audit["observation_not_available_asof_anchor"] = excluded
            return eligible, audit

        with patch.object(service, "_load_factor_observation_refs", side_effect=load_refs), \
             patch.object(
                 service, "build_time_window_summaries",
                 return_value={"_source_input_refs": []},
             ), \
             patch(
                 "research.knowledge_graph.forecast.build_daily_research_candidates",
                 return_value=candidates,
             ), \
             patch.object(
                 service, "_candidate_factor_evidence_for_instrument",
                 wraps=service._candidate_factor_evidence_for_instrument,
             ) as read_evidence:
            result = instance._create_daily_research_snapshot_impl(
                instrument_id=INSTRUMENT, anchor_at=AS_OF,
                input_snapshot={"input_contract": {"data_status": "available"}},
                input_refs=[], request_id="daily-pit-anchor-test",
                generated_at=generated_at,
            )

        read_evidence.assert_called_once_with(
            store, instrument_id=INSTRUMENT, as_of=AS_OF,
        )
        evidence = result["snapshot"]["metadata"]["candidate_factor_evidence"]
        self.assertEqual(evidence["as_of"], AS_OF)
        self.assertEqual(evidence["references"], [])
        self.assertEqual(evidence["observations"], [])
        self.assertEqual(evidence["status"], "unknown")
        self.assertEqual(evidence["denominators"]["excluded_observations"], 1)
        self.assertEqual(
            evidence["excluded_reasons"]["observation_not_available_asof_anchor"], 1,
        )

    def test_post_t0_row_does_not_change_candidate_evidence_hash_or_denominators(self):
        visible = _row("obs-visible", "factor-a", "v1", "available", 0.0)
        late = _row("obs-late", "factor-late", "v9", "available", 99.0,
                    created_at="2026-11-19T00:00:00Z")

        def capture(rows):
            store = _IndexedStore(rows)
            loaded_by_id = {
                row["record_id"]: {
                    "record_id": row["record_id"], "revision": row["revision"],
                    "payload_sha256": row["payload_sha256"],
                    "created_at": row["created_at"], "payload": row["payload"],
                }
                for row in rows
            }

            def load_refs(_store, references, **_kwargs):
                loaded = [loaded_by_id[ref["record_id"]] for ref in references]
                return loaded, {"references_seen": len(references), "observation_ref_resolved": len(loaded)}

            with patch.object(service, "_load_factor_observation_refs", side_effect=load_refs):
                return service._candidate_factor_evidence_for_instrument(
                    store, instrument_id=INSTRUMENT, as_of=AS_OF,
                )

        before = capture([visible])
        after = capture([visible, late])
        self.assertEqual(service.sha256_json(before), service.sha256_json(after))
        self.assertEqual(before["references"], after["references"])
        self.assertEqual(before["denominators"], after["denominators"])

    def test_same_factor_version_at_distinct_anchors_is_not_a_duplicate(self):
        rows = [
            _row("obs-old", "factor-a", "v1", "available", 1.0,
                 anchor_at="2026-11-17T00:00:00Z"),
            _row("obs-new", "factor-a", "v1", "available", 2.0,
                 anchor_at=AS_OF),
        ]
        loaded = [
            {"record_id": row["record_id"], "revision": row["revision"],
             "payload_sha256": row["payload_sha256"], "created_at": row["created_at"],
             "payload": row["payload"]}
            for row in rows
        ]
        with patch.object(service, "_load_factor_observation_refs", return_value=(loaded, {})):
            evidence = service._candidate_factor_evidence_for_instrument(
                _IndexedStore(rows), instrument_id=INSTRUMENT, as_of=AS_OF,
            )

        self.assertEqual(evidence["status"], "ready")
        self.assertEqual(evidence["denominators"]["duplicate_factor_version_groups"], 0)
        self.assertEqual([row["duplicate_factor_version_count"] for row in evidence["observations"]], [1, 1])

    def test_latest_revision_visible_at_t0_replaces_old_and_ignores_future_revision(self):
        revision_1 = _row("obs-revised", "factor-a", "v1", "available", 1.0,
                          revision=1, payload_sha256="1" * 64)
        revision_2 = _row("obs-revised", "factor-a", "v1", "available", 2.0,
                          revision=2, payload_sha256="2" * 64)
        revision_3 = _row("obs-revised", "factor-a", "v1", "available", 3.0,
                          revision=3, payload_sha256="3" * 64,
                          created_at="2026-11-19T00:00:00Z",
                          instrument_id="instrument-002")

        def capture(rows):
            store = _IndexedStore(rows)
            loaded_by_ref = {
                (row["record_id"], row["revision"]): {
                    "record_id": row["record_id"], "revision": row["revision"],
                    "payload_sha256": row["payload_sha256"],
                    "created_at": row["created_at"], "payload": row["payload"],
                }
                for row in rows
            }

            def load_refs(_store, references, **_kwargs):
                loaded = [loaded_by_ref[(ref["record_id"], ref["revision"])] for ref in references]
                return loaded, {"references_seen": len(references), "observation_ref_resolved": len(loaded)}

            with patch.object(service, "_load_factor_observation_refs", side_effect=load_refs):
                return service._candidate_factor_evidence_for_instrument(
                    store, instrument_id=INSTRUMENT, as_of=AS_OF,
                )

        before_future_revision = capture([revision_1, revision_2])
        with_future_revision = capture([revision_1, revision_2, revision_3])
        self.assertEqual(before_future_revision["references"], with_future_revision["references"])
        self.assertEqual(with_future_revision["references"][0]["revision"], 2)
        self.assertEqual(with_future_revision["observations"][0]["value"], 2.0)
        self.assertEqual(with_future_revision["denominators"]["indexed_ledger_revisions_visible"], 2)
        self.assertEqual(with_future_revision["denominators"]["latest_observation_revisions_selected"], 1)
        self.assertEqual(with_future_revision["denominators"]["superseded_revisions_excluded"], 1)
        self.assertEqual(before_future_revision["denominators"], with_future_revision["denominators"])
        self.assertEqual(service.sha256_json(before_future_revision), service.sha256_json(with_future_revision))

    def test_latest_revision_reassigned_to_another_instrument_excludes_old_fact(self):
        rows = [
            _integrity_row("obs-reassigned", 1, INSTRUMENT),
            _integrity_row("obs-reassigned", 2, "instrument-002"),
        ]
        store = _IndexedStore(rows)
        evidence = service._candidate_factor_evidence_for_instrument(
            store, instrument_id=INSTRUMENT, as_of=AS_OF,
        )

        self.assertEqual(store.query, ("factor_observation", {"instrument_id": INSTRUMENT}))
        self.assertIn(("factor_observation", {"record_id": "obs-reassigned"}), store.queries)
        self.assertEqual(evidence["status"], "unknown")
        self.assertEqual(evidence["references"], [])
        self.assertEqual(evidence["observations"], [])
        self.assertEqual(evidence["denominators"]["indexed_ledger_revisions_visible"], 2)
        self.assertEqual(evidence["denominators"]["latest_observation_revisions_selected"], 1)
        self.assertEqual(evidence["denominators"]["superseded_revisions_excluded"], 1)
        self.assertEqual(evidence["denominators"]["instrument_reassigned_records_excluded"], 1)

    def test_instrument_reassignment_exclusion_makes_available_coverage_partial(self):
        available = _row("obs-available", "factor-a", "v1", "available", 1.0)
        reassigned_old = _integrity_row("obs-reassigned", 1, INSTRUMENT)
        reassigned_new = _integrity_row("obs-reassigned", 2, "instrument-002")
        store = _IndexedStore([available, reassigned_old, reassigned_new])
        loaded_available = [{
            "record_id": available["record_id"], "revision": 1,
            "payload_sha256": available["payload_sha256"],
            "created_at": available["created_at"], "payload": available["payload"],
        }]
        with patch.object(service, "_load_factor_observation_refs", return_value=(loaded_available, {})):
            evidence = service._candidate_factor_evidence_for_instrument(
                store, instrument_id=INSTRUMENT, as_of=AS_OF,
            )

        self.assertEqual(evidence["status"], "partial")
        self.assertEqual(evidence["denominators"]["available_observations"], 1)
        self.assertEqual(evidence["denominators"]["instrument_reassigned_records_excluded"], 1)

    def test_index_or_store_failure_is_optional_unavailable_evidence(self):
        class _FailingStore:
            def iter_records(self, *_args, **_kwargs):
                raise StorageBoundaryError("index unavailable")

        evidence = service._candidate_factor_evidence_for_instrument(
            _FailingStore(), instrument_id=INSTRUMENT, as_of=AS_OF,
        )

        self.assertEqual(evidence["status"], "unavailable")
        self.assertEqual(evidence["source_status"], "unavailable")
        self.assertEqual(evidence["references"], [])
        self.assertIsNone(evidence["denominators"]["indexed_ledger_revisions_visible"])
        self.assertEqual(evidence["formal_scoring_status"], "not_in_formal_scoring")

    def test_missing_sqlite_store_is_unavailable_not_a_complete_empty_scan(self):
        store = service.KnowledgeGraphStore.__new__(service.KnowledgeGraphStore)
        store.database = SimpleNamespace(is_file=lambda: False)

        evidence = service._candidate_factor_evidence_for_instrument(
            store, instrument_id=INSTRUMENT, as_of=AS_OF,
        )

        self.assertEqual(evidence["source_status"], "unavailable")
        self.assertEqual(evidence["status"], "unavailable")
        self.assertEqual(evidence["source_reason"], "candidate_factor_store_database_missing")
        self.assertIsNone(evidence["denominators"]["indexed_ledger_revisions_visible"])

    def test_existing_store_with_zero_rows_is_a_complete_empty_scan(self):
        store = _IndexedStore([])
        with patch.object(service, "_load_factor_observation_refs", return_value=([], {})):
            evidence = service._candidate_factor_evidence_for_instrument(
                store, instrument_id=INSTRUMENT, as_of=AS_OF,
            )

        self.assertEqual(evidence["source_status"], "complete")
        self.assertEqual(evidence["status"], "unknown")
        self.assertEqual(evidence["denominators"]["indexed_ledger_revisions_visible"], 0)
        self.assertEqual(evidence["denominators"]["latest_observation_revisions_selected"], 0)

    def test_standard_snapshot_readback_revalidates_canonical_point_in_time_evidence(self):
        evidence = {
            "instrument_id": INSTRUMENT,
            "as_of": AS_OF,
            "status": "ready",
            "source_status": "complete",
            "formal_scoring_status": "not_in_formal_scoring",
            "factor_universe_status": "unknown",
            "factor_universe_denominator": None,
            "references": [{"record_type": "factor_observation", "record_id": "obs-1",
                            "revision": 1, "payload_sha256": "a" * 64}],
            "observations": [],
        }
        row = {
            "record_type": "forecast_snapshot",
            "record_id": "snapshot-1",
            "revision": 1,
            "payload": {
                "snapshot_id": "snapshot-1",
                "instrument_id": INSTRUMENT,
                "anchor_at": "2026-11-18T00:30:00Z",
                "created_at": "2026-11-18T01:00:00Z",
                "metadata": {
                    "candidate_factor_evidence": evidence,
                    "candidate_factor_evidence_sha256": service.sha256_json(evidence),
                },
            },
        }
        instance = service.KnowledgeGraphResearchService.__new__(service.KnowledgeGraphResearchService)
        instance.store = object()
        with patch.object(service.KnowledgeGraphStore, "record_ledger_integrity", return_value=(True, "valid")), \
             patch.object(service, "forecast_snapshot_artifact_error", return_value=None), \
             patch.object(service, "snapshot_retrieval_binding_error", return_value=None), \
             patch.object(service, "_candidate_factor_evidence_for_instrument", return_value=evidence) as revalidate:
            valid, reason = instance._forecast_snapshot_row_integrity(row)

        self.assertTrue(valid, reason)
        self.assertEqual(reason, "valid")
        revalidate.assert_called_once_with(instance.store, instrument_id=INSTRUMENT, as_of=AS_OF)

    def test_future_optional_factor_ref_is_unverifiable_without_invalidating_snapshot(self):
        future_reference = {"record_type": "factor_observation", "record_id": "obs-future",
                            "revision": 1, "payload_sha256": "a" * 64}
        evidence = {
            "instrument_id": INSTRUMENT,
            "as_of": AS_OF,
            "status": "ready",
            "source_status": "complete",
            "formal_scoring_status": "not_in_formal_scoring",
            "factor_universe_status": "unknown",
            "factor_universe_denominator": None,
            "references": [future_reference],
            "observations": [],
        }
        row = {
            "record_type": "forecast_snapshot",
            "record_id": "snapshot-2",
            "revision": 1,
            "payload": {
                "snapshot_id": "snapshot-2",
                "instrument_id": INSTRUMENT,
                "anchor_at": "2026-11-18T00:30:00Z",
                "created_at": "2026-11-18T01:00:00Z",
                "output_status": "up",
                "metadata": {
                    "candidate_factor_evidence": evidence,
                    "candidate_factor_evidence_sha256": service.sha256_json(evidence),
                },
            },
        }
        instance = service.KnowledgeGraphResearchService.__new__(service.KnowledgeGraphResearchService)
        instance.store = object()
        canonical = dict(evidence)
        canonical["references"] = []
        canonical["observations"] = []
        canonical["status"] = "unknown"
        canonical["denominators"] = {key: 0 for key in evidence.get("denominators", {})}
        with patch.object(service.KnowledgeGraphStore, "record_ledger_integrity", return_value=(True, "valid")), \
             patch.object(service, "forecast_snapshot_artifact_error", return_value=None), \
             patch.object(service, "snapshot_retrieval_binding_error", return_value=None), \
             patch.object(service, "_candidate_factor_evidence_for_instrument", return_value=canonical) as revalidate:
            valid, reason = instance._forecast_snapshot_row_integrity(row)

        self.assertTrue(valid, reason)
        revalidate.assert_called_once_with(instance.store, instrument_id=INSTRUMENT, as_of=AS_OF)
        self.assertEqual(row["payload"]["output_status"], "up")
        self.assertEqual(row["candidate_factor_evidence_readback"]["status"], "unavailable")
        self.assertEqual(
            row["candidate_factor_evidence_readback"]["reason"],
            "candidate_factor_evidence_reference_unverifiable",
        )

    def test_exact_ref_builder_rejects_saved_future_ledger_reference(self):
        future_loaded = [{
            "record_id": "obs-future", "revision": 1,
            "payload_sha256": "a" * 64,
            "created_at": "2026-11-19T00:00:00Z",
            "payload": _row("obs-future", "factor-a", "v1", "available", 1.0)["payload"],
        }]
        with patch.object(service, "_load_factor_observation_refs", return_value=(future_loaded, {})):
            with self.assertRaisesRegex(ValueError, "not_in_ledger_by_cutoff"):
                service._candidate_factor_evidence_from_refs(
                    _IndexedStore([]), instrument_id=INSTRUMENT, as_of=AS_OF,
                    references=[{"record_type": "factor_observation", "record_id": "obs-future",
                                 "revision": 1, "payload_sha256": "a" * 64}],
                    source_status="complete",
                )


if __name__ == "__main__":
    unittest.main()
