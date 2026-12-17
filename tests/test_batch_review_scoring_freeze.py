"""Batch scoring must consume only inputs frozen before scoring starts."""

import webui.core as core


def test_batch_review_processor_disables_source_switch_during_scoring():
    captured = {}

    class Processor:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    params = {
        "max_concurrent": 3,
        "collection_timeout": 120,
        "scoring_timeout": 60,
    }

    core._build_batch_review_processor(Processor, params, "job-123")

    assert captured == {
        "max_concurrent": 3,
        "collection_timeout": 120,
        "scoring_timeout": 60,
        "enable_progress_bar": False,
        "allow_market_fetch": False,
        "scoring_run_id": "job-123",
        "market_observation_cutoff_at": None,
        "market_observation_trade_date": None,
        "local_snapshot_only": True,
    }


def test_target_day_identity_prefetch_uses_shared_adapter_contract(monkeypatch):
    import data_store.market_data_service as market_data_service

    calls = []
    monkeypatch.setattr(market_data_service, "acquire_dataset", lambda *args, **kwargs: (
        calls.append((args, kwargs)) or {
            "status": "ready", "strategy": "fill_missing_codes",
            "source_order": ["eastmoney", "tushare", "sina", "tencent"],
            "records": [
                {
                    "ts_code": "600460.SH", "identity_as_of": "2026-12-14",
                    "is_st": False, "identity_basis": "complete_dated_st_list_complement",
                    "source_id": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
                    "received_at": "2026-12-14T17:10:00+08:00", "response_sha256": "a" * 64,
                },
                {
                    "ts_code": "600699.SH", "identity_as_of": "2026-12-14",
                    "is_st": 0, "identity_basis": "complete_dated_st_list_complement",
                    "source_id": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
                    "received_at": "2026-12-14T17:10:00+08:00", "response_sha256": "b" * 64,
                },
            ],
        }
    ))

    evidence, summary = core._collect_target_day_identity_evidence(
        ["600460", "600699"], "2026-12-14",
    )

    assert len(calls) == 1
    assert calls[0][0][0] == "security_identity"
    assert calls[0][1]["strategy"] == "fill_missing_codes"
    assert calls[0][0][1]["trade_date"] == "2026-12-14"
    assert evidence["600460"]["identity_status"] == "verified_non_st"
    assert evidence["600699"]["identity_status"] == "verified_non_st"
    assert summary["status"] == "ready"
    assert summary["verified_non_st_count"] == 2


def test_target_day_identity_prefetch_does_not_call_adapter_without_target(monkeypatch):
    import data_store.market_data_service as market_data_service

    def forbidden(*_args, **_kwargs):
        raise AssertionError("adapter must not be called without a dated target")

    monkeypatch.setattr(market_data_service, "acquire_dataset", forbidden)
    evidence, summary = core._collect_target_day_identity_evidence(["600460"], None)
    assert evidence == {}
    assert summary["status"] == "unavailable"
    assert summary["reason"] == "target_day_or_codes_unavailable"
