from __future__ import annotations

import json
import os

import pytest

from webui.services.c6_candidate_snapshot_service import (
    C6CandidateSnapshotService,
    CandidateSnapshotError,
)


def _request():
    return {
        "query": {
            "source": "local-research-fixture",
            "filters": {"market": "CN", "min_score": 0.2},
            "queried_at_utc": "2026-11-03T02:00:00Z",
        },
        "members": [
            {"symbol": "600000.SH", "disposition": "included", "rank": 1, "score": 0.72},
            {"symbol": "000001.SZ", "disposition": "excluded", "reason": "missing_factor"},
            {"symbol": "300001.SZ", "disposition": "not_evaluated", "reason": "input_unavailable"},
        ],
    }


def test_save_get_and_list_keep_the_complete_query_denominator(tmp_path):
    service = C6CandidateSnapshotService(tmp_path / "account-a" / "data")

    saved = service.save_query(_request())

    assert saved["schema_version"] == "lumo-c6-candidate-query-snapshot-v2"
    assert saved["denominator"] == {
        "requested": 3, "included": 1, "excluded": 1, "not_evaluated": 1,
    }
    assert saved["provenance_status"] == "caller_declared_unverified"
    assert len(saved["snapshot_sha256"]) == 64
    assert service.get_query(saved["query_id"]) == saved
    listing = service.list_queries()
    assert listing["returned"] == 1
    assert listing["items"][0]["query_id"] == saved["query_id"]
    assert listing["items"][0]["denominator"] == saved["denominator"]


def test_each_save_creates_a_new_immutable_query_id(tmp_path):
    service = C6CandidateSnapshotService(tmp_path / "data")
    first = service.save_query(_request())
    second = service.save_query(_request())

    assert first["query_id"] != second["query_id"]
    assert service.get_query(first["query_id"])["snapshot_sha256"] == first["snapshot_sha256"]
    assert service.list_queries()["returned"] == 2


def test_listing_keeps_only_the_requested_newest_archives(tmp_path):
    service = C6CandidateSnapshotService(tmp_path / "data")
    saved = [service.save_query(_request()) for _ in range(12)]
    base_ns = 1_700_000_000_000_000_000
    for index, item in enumerate(saved):
        path = service.root / f"{item['query_id']}.json"
        timestamp_ns = base_ns + index * 1_000_000_000
        os.utime(path, ns=(timestamp_ns, timestamp_ns))

    listed = service.list_queries(limit=3)

    assert listed["returned"] == 3
    assert [item["query_id"] for item in listed["items"]] == [
        item["query_id"] for item in reversed(saved[-3:])
    ]


def test_empty_query_result_is_saved_as_an_explicit_zero_denominator(tmp_path):
    service = C6CandidateSnapshotService(tmp_path / "data")
    request = _request()
    request["members"] = []

    saved = service.save_query(request)

    assert saved["members"] == []
    assert saved["denominator"] == {
        "requested": 0, "included": 0, "excluded": 0, "not_evaluated": 0,
    }
    assert service.get_query(saved["query_id"]) == saved


def test_query_snapshot_store_is_account_scoped(tmp_path):
    account_a = C6CandidateSnapshotService(tmp_path / "accounts" / "a" / "data")
    account_b = C6CandidateSnapshotService(tmp_path / "accounts" / "b" / "data")
    saved = account_a.save_query(_request())

    assert account_a.get_query(saved["query_id"])["query_id"] == saved["query_id"]
    assert account_b.list_queries()["returned"] == 0
    with pytest.raises(CandidateSnapshotError, match="query_not_found"):
        account_b.get_query(saved["query_id"])


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda payload: {**payload, "query": {"filters": {}}}, "query_source_required"),
        (
            lambda payload: {
                **payload,
                "members": [payload["members"][0], payload["members"][0]],
            },
            "duplicate_member_symbol",
        ),
    ],
)
def test_invalid_query_snapshots_are_rejected(tmp_path, mutate, expected):
    service = C6CandidateSnapshotService(tmp_path / "data")
    with pytest.raises(CandidateSnapshotError, match=expected):
        service.save_query(mutate(_request()))
    assert service.list_queries()["returned"] == 0


def test_tampered_snapshot_fails_closed_on_read(tmp_path):
    service = C6CandidateSnapshotService(tmp_path / "data")
    saved = service.save_query(_request())
    path = service.root / f"{saved['query_id']}.json"
    envelope = json.loads(path.read_text(encoding="utf-8"))
    envelope["snapshot"]["members"][0]["score"] = 0.99
    path.write_text(json.dumps(envelope), encoding="utf-8")

    with pytest.raises(CandidateSnapshotError, match="stored_snapshot_hash_mismatch"):
        service.get_query(saved["query_id"])

