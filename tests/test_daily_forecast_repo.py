"""P3b append-only repository contract tests using synthetic P3a snapshots."""
from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import hashlib
import importlib
import json
import math
import os
from pathlib import Path

import pytest

from analysis.daily_forecast_service import DailyForecastService
from analysis.quant_contracts import build_kline_input_contract
from data_store.daily_forecast_repo import DailyForecastRepository


GENERATED_AT = "2026-10-27T17:00:00+08:00"
LATER_GENERATED_AT = "2026-10-28T09:00:00+08:00"
REQUEST_AT = "2026-10-27T16:58:00+08:00"
CODE = "600000"
EXCHANGE = "SSE"
PRICE_ADJUSTMENT = "qfq"
NAMESPACE = "daily-forecast-v1"


def test_batch_target_lookup_checks_anchor_model_and_commits_once(tmp_path, monkeypatch):
    repository = DailyForecastRepository(tmp_path / 'repo')
    inputs = _input_snapshot()
    # Synthetic fixture for the repository's verified QFQ lookup contract.
    inputs['input_contract']['price_adjustment_evidence'] = 'front_adjusted_as_of_2026-10-27'
    def predict(request_id, model):
        return DailyForecastService().predict(inputs, model, request_id=request_id,
                                              generated_at=GENERATED_AT, calendar_ref=_calendar())
    b0 = predict('batch-b0', 'zero-return-b0-v1')
    b1 = predict('batch-b1', 'legacy-drift-b1-v1')
    repository.create_forecast(b0)
    repository.create_forecast(b1)
    reads = []
    original = repository._load_committed
    def load(fid):
        reads.append(fid)
        return original(fid)
    monkeypatch.setattr(repository, '_load_committed', load)
    result = repository.target_forecasts_for_codes(
        [CODE, '600001'], ['2026-10-28'], anchor_date='2026-10-27',
        model_id='zero-return-b0-v1', include_all_ids=True)
    assert [row['code'] for row in result['forecasts']] == [CODE]
    assert result['verified_ids'] == {b0['forecast_id']: CODE}
    assert result['verified_models'] == {
        b0['forecast_id']: {
            'code': CODE, 'target_date': '2026-10-28',
            'model_id': 'zero-return-b0-v1', 'generated_at': b0['generated_at'],
        }
    }
    assert reads == [b0['forecast_id']]
    assert not repository.target_forecasts_for_codes(
        [CODE], ['2026-10-28'], anchor_date='2026-10-26')['forecasts']


def test_batch_target_lookup_can_verify_explicit_receipt_ids_without_archive_scan(tmp_path, monkeypatch):
    from pathlib import Path

    repository = DailyForecastRepository(tmp_path / 'repo')
    inputs = _input_snapshot()
    inputs['input_contract']['price_adjustment_evidence'] = 'front_adjusted_as_of_2026-10-27'
    snapshot = DailyForecastService().predict(
        inputs, 'zero-return-b0-v1', request_id='receipt-id-fast-path',
        generated_at=GENERATED_AT, calendar_ref=_calendar(),
    )
    repository.create_forecast(snapshot)
    namespace = repository._namespace_path()
    original_iterdir = Path.iterdir

    def guarded_iterdir(path):
        if path == namespace:
            raise AssertionError('explicit receipt lookup must not scan the archive root')
        yield from original_iterdir(path)

    monkeypatch.setattr(Path, 'iterdir', guarded_iterdir)
    result = repository.target_forecasts_for_codes(
        [CODE], ['2026-10-28'], anchor_date='2026-10-27',
        model_id='zero-return-b0-v1', include_all_ids=True,
        forecast_ids=[snapshot['forecast_id']],
    )

    assert [row['forecast_id'] for row in result['forecasts']] == [snapshot['forecast_id']]
    assert result['verified_ids'] == {snapshot['forecast_id']: CODE}


def test_batch_target_lookup_returns_all_verified_models_for_one_target_without_labels(tmp_path):
    repository = DailyForecastRepository(tmp_path / 'repo')
    inputs = _input_snapshot()
    inputs['input_contract']['price_adjustment_evidence'] = 'front_adjusted_as_of_2026-10-27'
    b0 = DailyForecastService().predict(
        inputs, 'zero-return-b0-v1', request_id='model-count-b0',
        generated_at=GENERATED_AT, calendar_ref=_calendar(),
    )
    b1 = DailyForecastService().predict(
        inputs, 'legacy-drift-b1-v1', request_id='model-count-b1',
        generated_at=GENERATED_AT, calendar_ref=_calendar(),
    )
    repository.create_forecast(b0)
    repository.create_forecast(b1)

    result = repository.target_forecasts_for_codes(
        [CODE], ['2026-10-28'], anchor_date='2026-10-27', include_all_ids=True,
        require_same_day_generation=False,
    )

    assert {item['model_id'] for item in result['verified_models'].values()} == {
        'zero-return-b0-v1', 'legacy-drift-b1-v1',
    }
    assert {item['target_date'] for item in result['verified_models'].values()} == {'2026-10-28'}


def test_list_forecasts_with_scope_reports_bounded_progress_without_changing_result(tmp_path):
    repository = DailyForecastRepository(tmp_path / 'repo')
    for index in range(3):
        repository.create_forecast(_snapshot(request_id=f'progress-{index}'))
    updates = []

    window = repository.list_forecasts_with_scope(limit=2, on_progress=updates.append)

    assert window['total_validated_forecasts'] == 3
    assert len(window['entries']) == 2
    assert updates[-1] == {
        'phase': 'validating_archive', 'completed': 3, 'total': 3,
        'selected_limit': 2, 'selected_so_far': 2,
    }


def _records(count: int = 21) -> list[dict[str, object]]:
    rows = []
    cursor = date(2026, 10, 27)
    days = []
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    days.reverse()
    for index, day in enumerate(days):
        close = 50.0 * math.exp(0.0015 * index + 0.003 * math.sin(index / 2.4))
        spread = 0.16 + 0.01 * (index % 4)
        rows.append({
            "date": day,
            "open": close * (1.0 + 0.0003 * math.cos(index)),
            "high": close + spread,
            "low": close - spread,
            "close": close,
        })
    return rows


def _input_snapshot(*, source: str = "synthetic_repository_fixture") -> dict[str, object]:
    rows = _records()
    payload = {
        "code": CODE,
        "period": "daily",
        "purpose": "current_review",
        "source": source,
        "price_adjustment": PRICE_ADJUSTMENT,
        "adjustment_contract": {
            "adjustment_mode": PRICE_ADJUSTMENT,
            "basis_reference": "synthetic fixture only",
        },
        "request_at": REQUEST_AT,
        "received_at": "2026-10-27T16:59:00+08:00",
        "data_as_of": rows[-1]["date"],
        "available": True,
        "data_stale": False,
        "provisional": False,
        "range_fill_persisted": True,
        "range_latest_refreshed": True,
        "range_coverage": {
            "timeline_trusted": True,
            "complete": True,
            "coverage_status": "complete",
            "persisted": True,
            "latest_refreshed": True,
            "gap_status": "complete",
        },
        "records": rows,
    }
    contract = build_kline_input_contract(payload, request_at=REQUEST_AT)
    return {
        "code": CODE,
        "exchange": EXCHANGE,
        "anchor_date": rows[-1]["date"],
        "records": rows,
        "input_contract": contract,
        "origin_mode": "prospective",
    }


def _calendar(*, version: str = "fixture-v1") -> dict[str, object]:
    return {
        "exchange": EXCHANGE,
        "source": "synthetic_market_calendar",
        "version": version,
        "as_of": "2026-10-27T16:00:00+08:00",
        "covered_from": "2026-10-27",
        "covered_through": "2026-10-30",
        "open_dates": ["2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"],
        "complete": True,
    }


def _snapshot(*, request_id: str = "p3b-repo-fixture", model: str = "legacy-drift-b1-v1",
              generated_at: str = GENERATED_AT, with_calendar: bool = True,
              input_source: str = "synthetic_repository_fixture",
              calendar_version: str = "fixture-v1") -> dict[str, object]:
    return DailyForecastService().predict(
        _input_snapshot(source=input_source), model,
        request_id=request_id,
        generated_at=generated_at,
        calendar_ref=_calendar(version=calendar_version) if with_calendar else None,
    )


def _canonical_hash(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _rehash_content(snapshot: dict[str, object]) -> dict[str, object]:
    value = copy.deepcopy(snapshot)
    value.pop("content_hash", None)
    value["content_hash"] = _canonical_hash(value)
    return value


def _mature_label(snapshot: dict[str, object], *, event_id: str = "label-v1",
                  version: int = 1, close: float | None = None,
                  supersedes: str | None = None) -> dict[str, object]:
    horizon = snapshot["horizon_results"][0]
    actual_close = close if close is not None else float(snapshot["anchor"]["price"]) * 1.02
    return {
        "label_event_id": event_id,
        "target_horizon": 1,
        "target_date": horizon["target_date"],
        "label_state": "mature",
        "version": version,
        "actual_close": actual_close,
        "actual_return": actual_close / float(snapshot["anchor"]["price"]) - 1.0,
        "supersedes": supersedes,
        "recorded_at": "2026-10-28T16:10:00+08:00",
        "source": {
            "provider": "synthetic_label_fixture",
            "version": "fixture-v1",
            "code": snapshot["code"],
            "price_adjustment": snapshot["input_ref"]["price_adjustment"],
            "observed_at": "2026-10-28T16:05:00+08:00",
            "source_complete_through_date": horizon["target_date"],
            "complete": True,
        },
    }


def _get_forecast(repository: DailyForecastRepository, forecast_id: str) -> dict[str, object]:
    return repository.get_forecast(forecast_id)


def test_r01_create_and_read_returns_the_exact_immutable_p3a_snapshot(tmp_path):
    snapshot = _snapshot()
    frozen = copy.deepcopy(snapshot)
    repository = DailyForecastRepository(tmp_path / "repo")

    created = repository.create_forecast(snapshot)
    loaded = _get_forecast(repository, snapshot["forecast_id"])

    assert created == frozen
    assert loaded == frozen
    assert loaded["forecast_id"] == snapshot["forecast_id"]
    assert snapshot == frozen
    assert loaded["model_input_snapshot"]["schema_version"] == "daily-forecast-model-input-v1"
    assert len(loaded["model_input_snapshot"]["records"]) == loaded["input_ref"]["record_count"]
    assert loaded["model_input_snapshot"]["sha256"] == loaded["input_ref"]["model_input_snapshot_sha256"]
    assert [item["horizon_sessions"] for item in loaded["horizon_results"]] == [1, 2, 3]
    assert [item["target_date"] for item in loaded["horizon_results"]] == [
        "2026-10-28", "2026-10-29", "2026-10-30",
    ]
    assert isinstance(repository.list_events(snapshot["forecast_id"]), list)
    assert repository.list_labels(snapshot["forecast_id"]) == []


def test_r01_model_input_snapshot_tampering_is_rejected_even_after_content_rehash(tmp_path):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot(request_id="model-input-tamper")
    snapshot["model_input_snapshot"]["records"][-1]["close"] += 0.5
    snapshot = _rehash_content(snapshot)

    with pytest.raises(ValueError, match="model_input_snapshot_hash_mismatch"):
        repository.create_forecast(snapshot)
    assert repository.list_forecasts() == []


def test_r01_formal_write_requires_model_input_snapshot_but_fixture_archive_can_retain_legacy_rows(tmp_path):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot(request_id="model-input-required-at-formal-write")
    snapshot.pop("model_input_snapshot")
    snapshot["input_ref"].pop("model_input_snapshot_sha256")
    snapshot = _rehash_content(snapshot)

    with pytest.raises(ValueError, match="prospective_model_input_snapshot_required"):
        repository.create_forecast(snapshot, require_model_input_snapshot=True)
    assert repository.create_forecast(snapshot) == snapshot


def test_r02_exact_retry_keeps_first_time_changed_contract_gets_new_id_and_changed_contents_conflict(tmp_path):
    repository = DailyForecastRepository(tmp_path / "repo")
    first = _snapshot(request_id="retry-and-version")
    first_saved = repository.create_forecast(first)

    same_contract_later = _snapshot(request_id="retry-and-version", generated_at=LATER_GENERATED_AT)
    assert same_contract_later["forecast_id"] == first["forecast_id"]
    assert repository.create_forecast(same_contract_later) == first_saved
    assert repository.get_forecast(first["forecast_id"])["generated_at"] == GENERATED_AT

    different_model = _snapshot(request_id="retry-and-version", model="zero-return-b0-v1")
    assert different_model["forecast_id"] != first["forecast_id"]
    assert repository.create_forecast(different_model) == different_model

    different_input = _snapshot(
        request_id="retry-and-version", input_source="synthetic_repository_fixture_v2",
    )
    assert different_input["forecast_id"] != first["forecast_id"]
    assert repository.create_forecast(different_input) == different_input

    different_calendar = _snapshot(
        request_id="retry-and-version", calendar_version="fixture-v2",
    )
    assert different_calendar["forecast_id"] != first["forecast_id"]
    assert repository.create_forecast(different_calendar) == different_calendar

    conflicting = copy.deepcopy(first)
    conflicting["horizon_results"][0]["point_price"] += 0.25
    conflicting = _rehash_content(conflicting)
    with pytest.raises((ValueError, FileExistsError)):
        repository.create_forecast(conflicting)
    assert repository.get_forecast(first["forecast_id"]) == first_saved


@pytest.mark.parametrize("bad_id", ["../escape", "dfv1-../../escape", "dfv1-" + "g" * 64, ""])
def test_r03_invalid_ids_are_rejected_before_any_path_is_created(tmp_path, bad_id):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot()
    snapshot["forecast_id"] = bad_id
    with pytest.raises((ValueError, OSError)):
        repository.create_forecast(snapshot)
    assert not (tmp_path / "outside").exists()


def test_r03_symlinked_namespace_cannot_escape_repository_root(tmp_path):
    root = tmp_path / "repo-root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    namespace_path = root / NAMESPACE
    try:
        os.symlink(str(outside), str(namespace_path), target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"host does not permit creating a test symlink: {exc}")

    repository = DailyForecastRepository(root)
    snapshot = _snapshot()
    with pytest.raises((ValueError, OSError)):
        repository.create_forecast(snapshot)
    assert list(outside.iterdir()) == []


def test_r03_compact_storage_key_collision_rejects_without_overwriting(tmp_path, monkeypatch):
    module = importlib.import_module("data_store.daily_forecast_repo")
    repository = DailyForecastRepository(tmp_path / "repo")
    first = _snapshot(request_id="compact-key-collision-a")
    second = _snapshot(request_id="compact-key-collision-b", model="zero-return-b0-v1")
    assert first["forecast_id"] != second["forecast_id"]

    with monkeypatch.context() as patch:
        patch.setattr(module.DailyForecastRepository, "_storage_key",
                      staticmethod(lambda _forecast_id: "forced-collision"))
        repository.create_forecast(first)
        with pytest.raises(ValueError):
            repository.create_forecast(second)
        assert repository.get_forecast(first["forecast_id"]) == first
        with pytest.raises((FileNotFoundError, ValueError)):
            repository.get_forecast(second["forecast_id"])


def test_r04_concurrent_same_snapshot_creates_are_thread_idempotent(tmp_path):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot(request_id="concurrent-repo-create")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: repository.create_forecast(snapshot), range(16)))

    assert all(result == snapshot for result in results)
    assert repository.get_forecast(snapshot["forecast_id"]) == snapshot
    events = repository.list_events(snapshot["forecast_id"])
    assert len(events) == 4
    assert len({item["event_id"] for item in events}) == 4
    assert sum(item["event_type"] == "forecast_created" for item in events) == 1
    assert sum(item["event_type"] == "label_pending" for item in events) == 3


def test_r05_interrupted_commit_is_invisible_and_corrupt_json_or_hash_is_rejected(tmp_path, monkeypatch):
    module = importlib.import_module("data_store.daily_forecast_repo")
    repository = DailyForecastRepository(tmp_path / "repo")
    interrupted = _snapshot(request_id="interrupted-commit")

    def fail_commit(*args, **kwargs):
        raise OSError("synthetic interruption before atomic visibility")

    with monkeypatch.context() as patch:
        patch.setattr(module.os, "replace", fail_commit)
        patch.setattr(module.os, "rename", fail_commit)
        with pytest.raises((OSError, ValueError, RuntimeError)):
            repository.create_forecast(interrupted)
    with pytest.raises((FileNotFoundError, ValueError)):
        repository.get_forecast(interrupted["forecast_id"])

    corrupt = _snapshot(request_id="corrupt-json")
    repository.create_forecast(corrupt)
    corrupt_path = repository.forecast_dir(corrupt["forecast_id"]) / "snapshot.jsonl"
    corrupt_path.write_text("{truncated-json", encoding="utf-8")
    with pytest.raises((ValueError, OSError, json.JSONDecodeError)):
        repository.get_forecast(corrupt["forecast_id"])

    hash_case = _snapshot(request_id="corrupt-content-hash")
    repository.create_forecast(hash_case)
    hash_path = repository.forecast_dir(hash_case["forecast_id"]) / "snapshot.jsonl"
    row = json.loads(hash_path.read_text(encoding="utf-8").splitlines()[0])
    row["anchor"]["price"] += 1.0
    hash_path.write_text(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        repository.get_forecast(hash_case["forecast_id"])

    marker_case = _snapshot(request_id="corrupt-commit-marker")
    repository.create_forecast(marker_case)
    marker_path = repository.forecast_dir(marker_case["forecast_id"]) / "COMMIT.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    marker["snapshot_sha256"] = "0" * 64
    marker.pop("commit_sha256")
    marker["commit_sha256"] = _canonical_hash(marker)
    marker_path.write_text(json.dumps(marker, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    with pytest.raises(ValueError):
        repository.get_forecast(marker_case["forecast_id"])

    event_case = _snapshot(request_id="corrupt-event-stream")
    repository.create_forecast(event_case)
    event_path = repository.forecast_dir(event_case["forecast_id"]) / "events.jsonl"
    event_rows = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines()]
    event_rows[0]["event_type"] = "tampered"
    event_path.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                                       for row in event_rows), encoding="utf-8")
    with pytest.raises(ValueError):
        repository.list_events(event_case["forecast_id"])

    truncated_case = _snapshot(request_id="truncated-event-stream")
    repository.create_forecast(truncated_case)
    truncated_path = repository.forecast_dir(truncated_case["forecast_id"]) / "events.jsonl"
    truncated_path.write_bytes(truncated_path.read_bytes()[:-1])
    with pytest.raises(ValueError):
        repository.list_events(truncated_case["forecast_id"])

    label_case = _snapshot(request_id="corrupt-label-stream")
    repository.create_forecast(label_case)
    repository.append_label(label_case["forecast_id"], _mature_label(label_case))
    label_path = repository.forecast_dir(label_case["forecast_id"]) / "labels.jsonl"
    label_row = json.loads(label_path.read_text(encoding="utf-8").splitlines()[0])
    label_row["actual_close"] += 0.1
    label_path.write_text(json.dumps(label_row, ensure_ascii=False, sort_keys=True) + "\n",
                          encoding="utf-8")
    with pytest.raises(ValueError):
        repository.list_labels(label_case["forecast_id"])


@pytest.mark.parametrize("fail_at", [1, 2, 3, 4])
def test_r05_each_staging_write_failure_remains_invisible_and_retryable(tmp_path, monkeypatch, fail_at):
    module = importlib.import_module("data_store.daily_forecast_repo")
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot(request_id=f"staging-write-failure-{fail_at}")
    original_write = module.DailyForecastRepository._write_fsync
    writes = 0

    def fail_one_staging_write(path, content):
        nonlocal writes
        writes += 1
        original_write(path, content)
        if writes == fail_at:
            raise OSError("synthetic staging interruption")

    with monkeypatch.context() as patch:
        patch.setattr(module.DailyForecastRepository, "_write_fsync", staticmethod(fail_one_staging_write))
        with pytest.raises(OSError):
            repository.create_forecast(snapshot)

    with pytest.raises(FileNotFoundError):
        repository.get_forecast(snapshot["forecast_id"])
    assert repository.create_forecast(snapshot) == snapshot
    assert repository.get_forecast(snapshot["forecast_id"]) == snapshot


def test_r06_status_event_same_id_same_content_dedupes_and_changed_content_conflicts(tmp_path):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot(request_id="status-event-dedupe")
    repository.create_forecast(snapshot)
    event = {
        "event_id": "fixture-status-1",
        "event_type": "review_note",
        "recorded_at": "2026-10-27T17:05:00+08:00",
        "reason_codes": ["fixture"],
    }

    first = repository.append_status(snapshot["forecast_id"], event)
    duplicate = repository.append_status(snapshot["forecast_id"], event)
    assert first == duplicate or duplicate.get("status") == "duplicate_identical"
    with pytest.raises(ValueError):
        repository.append_status(snapshot["forecast_id"], {**event, "event_type": "different_note"})
    entries = [item for item in repository.list_events(snapshot["forecast_id"])
               if item.get("event_id") == "fixture-status-1"]
    assert len(entries) == 1


@pytest.mark.parametrize("mutation", [
    "missing_source", "missing_version", "missing_observed_at", "naive_observed_at",
    "not_complete", "date_before_target", "wrong_code", "wrong_adjustment",
    "zero_close", "nan_close", "unconfirmed_target", "wrong_target_date", "wrong_return",
])
def test_r07_mature_labels_fail_closed_without_complete_matching_evidence(tmp_path, mutation):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot(request_id=f"mature-evidence-{mutation}", with_calendar=mutation != "unconfirmed_target")
    repository.create_forecast(snapshot)
    label = _mature_label(snapshot)
    if mutation == "missing_source":
        label.pop("source")
    elif mutation == "missing_version":
        label["source"].pop("version")
    elif mutation == "missing_observed_at":
        label["source"].pop("observed_at")
    elif mutation == "naive_observed_at":
        label["source"]["observed_at"] = "2026-10-28T16:05:00"
    elif mutation == "not_complete":
        label["source"]["complete"] = False
    elif mutation == "date_before_target":
        label["source"]["source_complete_through_date"] = "2026-10-27"
    elif mutation == "wrong_code":
        label["source"]["code"] = "000001"
    elif mutation == "wrong_adjustment":
        label["source"]["price_adjustment"] = "hfq"
    elif mutation == "zero_close":
        label["actual_close"] = 0.0
    elif mutation == "nan_close":
        label["actual_close"] = float("nan")
    elif mutation == "unconfirmed_target":
        label["target_date"] = None
        label["source"]["source_complete_through_date"] = None
    elif mutation == "wrong_target_date":
        label["target_date"] = "2026-10-29"
    elif mutation == "wrong_return":
        label["actual_return"] += 0.01

    with pytest.raises((ValueError, TypeError)):
        repository.append_label(snapshot["forecast_id"], label)
    assert repository.list_labels(snapshot["forecast_id"]) == []


@pytest.mark.parametrize("missing_identity", ["code", "exchange", "both"])
def test_r07_mature_label_rejects_snapshot_without_security_identity(tmp_path, missing_identity):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = copy.deepcopy(_snapshot(request_id="mature-label-missing-forecast-identity"))
    if missing_identity in {"code", "both"}:
        snapshot["code"] = None
    if missing_identity in {"exchange", "both"}:
        snapshot["exchange"] = None
    snapshot = _rehash_content(snapshot)
    repository.create_forecast(snapshot)

    with pytest.raises(ValueError):
        repository.append_label(snapshot["forecast_id"], _mature_label(snapshot))
    assert repository.list_labels(snapshot["forecast_id"]) == []


def test_r07_missing_source_exchange_uses_explicit_frozen_snapshot_context(tmp_path):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot(request_id="mature-label-source-exchange-context")
    repository.create_forecast(snapshot)
    label = _mature_label(snapshot)
    assert "exchange" not in label["source"]

    repository.append_label(snapshot["forecast_id"], label)
    saved = repository.latest_labels(snapshot["forecast_id"])[0]
    assert saved["source"]["exchange"] == "SH"
    assert saved["source"]["exchange_match_basis"] == "forecast_snapshot_context_inherited"


def test_r08_mature_label_revision_is_append_only_versioned_and_original_forecast_is_unchanged(tmp_path):
    repository = DailyForecastRepository(tmp_path / "repo")
    snapshot = _snapshot(request_id="label-revision")
    repository.create_forecast(snapshot)
    original_snapshot = repository.get_forecast(snapshot["forecast_id"])

    first = _mature_label(snapshot, event_id="label-v1", version=1)
    first_result = repository.append_label(snapshot["forecast_id"], first)
    duplicate_result = repository.append_label(snapshot["forecast_id"], first)
    assert first_result["status"] == "appended"
    assert duplicate_result["status"] == "duplicate_identical"
    labels_after_first = repository.list_labels(snapshot["forecast_id"])
    assert len(labels_after_first) == 1
    assert labels_after_first[0]["actual_return"] == pytest.approx(
        first["actual_close"] / snapshot["anchor"]["price"] - 1.0,
        rel=1e-12, abs=1e-12,
    )

    revised = _mature_label(snapshot, event_id="label-v2", version=2,
                            close=first["actual_close"] * 1.01, supersedes="label-v1")
    repository.append_label(snapshot["forecast_id"], revised)
    labels = repository.list_labels(snapshot["forecast_id"])
    assert [item["label_event_id"] for item in labels] == ["label-v1", "label-v2"]
    assert labels[0] == labels_after_first[0]
    assert labels[1]["supersedes"] == "label-v1"
    assert labels[1]["version"] == 2
    assert repository.latest_labels(snapshot["forecast_id"])[0]["label_event_id"] == "label-v2"
    assert repository.get_forecast(snapshot["forecast_id"]) == original_snapshot

    branch = _mature_label(snapshot, event_id="label-v2-branch", version=3,
                           close=revised["actual_close"] * 1.01, supersedes="label-v1")
    with pytest.raises(ValueError):
        repository.append_label(snapshot["forecast_id"], branch)
    skipped_version = _mature_label(snapshot, event_id="label-v3-bad", version=2,
                                    close=revised["actual_close"] * 1.02, supersedes="label-v2")
    with pytest.raises(ValueError):
        repository.append_label(snapshot["forecast_id"], skipped_version)
    assert len(repository.list_labels(snapshot["forecast_id"])) == 2


def test_r09_all_repository_paths_are_under_the_injected_lab_root(tmp_path):
    repository_root = tmp_path / "dedicated-p3b-lab-root"
    repository = DailyForecastRepository(repository_root)
    snapshot = _snapshot(request_id="lab-contained-write")
    repository.create_forecast(snapshot)
    repository.append_status(snapshot["forecast_id"], {
        "event_id": "lab-contained-event",
        "event_type": "fixture_check",
        "recorded_at": GENERATED_AT,
    })
    forecast_root = repository.forecast_dir(snapshot["forecast_id"])
    assert forecast_root.resolve().is_relative_to(repository_root.resolve())
    assert repository.get_forecast(snapshot["forecast_id"]) == snapshot
    for path in repository_root.rglob("*"):
        assert path.resolve().is_relative_to(repository_root.resolve())


def test_r10_list_forecasts_reads_committed_rows_without_creating_or_changing_files(tmp_path):
    repository = DailyForecastRepository(tmp_path / "readonly-listing-root")
    snapshot = _snapshot(request_id="readonly-archive-listing")
    repository.create_forecast(snapshot)
    namespace = repository._namespace_path()
    (namespace / ".stg-interrupted-fixture").mkdir()

    def file_manifest():
        return {
            str(path.relative_to(tmp_path)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in tmp_path.rglob("*") if path.is_file()
        }

    before = file_manifest()
    entries = repository.list_forecasts(limit=10)
    after = file_manifest()

    assert len(entries) == 1
    assert entries[0]["snapshot"] == snapshot
    assert [row["label_state"] for row in entries[0]["latest_labels"]] == [
        "pending", "pending", "pending",
    ]
    assert before == after


def test_r10_list_forecasts_keeps_only_newest_limit_and_orders_ties_by_forecast_id(tmp_path):
    repository = DailyForecastRepository(tmp_path / "bounded-archive-listing-root")
    generated = [
        "2026-10-27T17:00:00+08:00",
        "2026-10-28T09:00:00+08:00",
        "2026-10-29T09:00:00+08:00",
        "2026-10-29T09:00:00+08:00",
    ]
    snapshots = []
    for index, generated_at in enumerate(generated):
        snapshot = _snapshot(
            request_id=f"bounded-list-{index}", generated_at=generated_at,
        )
        repository.create_forecast(snapshot)
        snapshots.append(snapshot)

    entries = repository.list_forecasts(limit=2)
    window = repository.list_forecasts_with_scope(limit=2)
    assert window["entries"] == entries
    assert window["total_validated_forecasts"] == 4
    expected = sorted(
        snapshots,
        key=lambda item: (
            datetime.fromisoformat(item["generated_at"]).astimezone(timezone.utc),
            item["forecast_id"],
        ),
        reverse=True,
    )[:2]

    assert [entry["snapshot"]["forecast_id"] for entry in entries] == [
        item["forecast_id"] for item in expected
    ]
    assert all(
        [row["label_state"] for row in entry["latest_labels"]]
        == ["pending", "pending", "pending"]
        for entry in entries
    )


def test_scoped_forecast_listing_orders_mixed_timezone_offsets_by_instant(tmp_path):
    repository = DailyForecastRepository(tmp_path / "timezone-order-root")
    lexically_later_but_older = _snapshot(
        request_id="offset-older", generated_at="2026-11-07T10:00:00+08:00",
    )
    lexically_earlier_but_newer = _snapshot(
        request_id="offset-newer", generated_at="2026-11-07T03:00:00+00:00",
    )
    repository.create_forecast(lexically_later_but_older)
    repository.create_forecast(lexically_earlier_but_newer)

    window = repository.list_forecasts_with_scope(limit=1)

    assert window["total_validated_forecasts"] == 2
    assert window["entries"][0]["snapshot"]["forecast_id"] == lexically_earlier_but_newer["forecast_id"]


def test_scoped_forecast_listing_does_not_skip_corrupt_older_archives(tmp_path):
    repository = DailyForecastRepository(tmp_path / "scoped-archive-root")
    older = _snapshot(request_id="scoped-older", generated_at="2026-10-27T17:00:00+08:00")
    newer = _snapshot(request_id="scoped-newer", generated_at="2026-10-28T17:00:00+08:00")
    repository.create_forecast(older)
    repository.create_forecast(newer)
    (repository.forecast_dir(older["forecast_id"]) / "snapshot.jsonl").write_bytes(b"{}\n")
    with pytest.raises(ValueError):
        repository.list_forecasts_with_scope(limit=1)
