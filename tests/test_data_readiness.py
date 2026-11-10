from analysis.research.data_readiness import build_data_readiness


HASHES = {name: f"{index:064x}" for index, name in enumerate(("industry_membership", "historical_prices", "trading_calendar", "adjustment_policy"), 1)}


def _datasets(**overrides):
    values = {
        name: {
            "available": True,
            "point_in_time": True,
            "available_at": "2026-10-01T08:00:00+08:00",
            "artifact_sha256": HASHES[name],
        }
        for name in HASHES
    }
    values.update(overrides)
    return values


def test_data_readiness_requires_all_pit_and_rights_evidence():
    result = build_data_readiness(
        as_of="2026-10-01T15:00:00+08:00", source_id="synthetic", source_contract_version="v1",
        rights_status="allowed", datasets=_datasets(),
    )
    assert result["status"] == "ready"
    assert result["calculation_allowed"] is True
    assert result["dataset_denominator"] == 4


def test_unknown_permission_blocks_before_data_is_used():
    result = build_data_readiness(
        as_of="2026-10-01T15:00:00+08:00", source_id="synthetic", source_contract_version="v1",
        rights_status="unconfirmed", datasets=_datasets(),
    )
    assert result["status"] == "blocked_permission"
    assert result["calculation_allowed"] is False
    assert "rights_unconfirmed" in result["reason_codes"]


def test_late_or_missing_pit_artifact_blocks_data_fail_closed():
    data = _datasets(historical_prices={
        "available": True, "point_in_time": True,
        "available_at": "2026-10-02T08:00:00+08:00", "artifact_sha256": HASHES["historical_prices"],
    })
    result = build_data_readiness(
        as_of="2026-10-01T15:00:00+08:00", source_id="synthetic", source_contract_version="v1",
        rights_status="allowed", datasets=data,
    )
    assert result["status"] == "blocked_data"
    assert result["calculation_allowed"] is False
    assert "historical_prices_available_after_cutoff" in result["reason_codes"]
