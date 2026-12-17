from datetime import datetime as RealDateTime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import data_store.review_qfq_fallback as fallback


def identity_fixture():
    return {"ts_code": "600460.SH", "status": "verified_non_st", "is_st": "0",
            "source": "sina", "identity_as_of": "20261215",
            "source_contract_id": "sina-exact-date-quote-identity-v1", "response_sha256": "a" * 64,
            "received_at": "2026-12-15T16:00:00+08:00"}


@pytest.mark.parametrize("change", [
    {"ts_code": None}, {"ts_code": "600576.SH"}, {"ts_code": "600460.SZ"}, {"response_sha256": ""},
    {"source_contract_id": ""}, {"received_at": ""},
    {"received_at": "2026-12-15T16:31:00+08:00"}, {"trade_status": "0"},
    {"identity_status": "verified_st"}, {"code": "600576"},
    {"source_id": "tencent"}, {"status_evidence_sha256": "b" * 64},
])
def test_identity_requires_real_code_contract_receipt_and_no_contradiction(change):
    row = {**identity_fixture(), **change}
    assert not fallback._same_day_non_st_identity("600460", "2026-12-15", row,
                                                  "2026-12-15T16:30:00+08:00")


def test_identity_does_not_assert_trading_status():
    row = identity_fixture()
    assert fallback._same_day_non_st_identity("600460", "2026-12-15", row,
                                               "2026-12-15T16:30:00+08:00")
    assert "trade_status" not in row


def test_unverified_identity_never_starts_stock_fetch(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("no source access without verified identity")
    monkeypatch.setattr(fallback, "_local", forbidden)
    result = fallback._collect_stock("600460", "2026-12-15",
        identity_reference={"ts_code": "600460.SH", "status": "verified_non_st", "is_st": "0"},
        identity_cutoff="2026-12-15T16:30:00+08:00")
    assert result["status"] == "invalid_same_day_non_st_identity"


@pytest.mark.parametrize("rejection", ["historical_qfq_mismatch", "missing_or_unverified_target_trade_status"])
def test_rejected_candidate_does_not_prevent_independent_source(monkeypatch, rejection):
    days = pd.bdate_range(end="2026-12-15", periods=40)
    keys = days.strftime("%Y%m%d").tolist()
    frame = pd.DataFrame({"timestamps": days.astype(str), "open": 10., "high": 11.,
                          "low": 9., "close": 10., "volume": 100., "amount": 1000.})
    prior = frame.iloc[:-1].copy()
    contract = {"source": "prior", "_observation_batches": [{"batch_id": "prior"}]}
    def local(code, start, end, *args, **kwargs):
        if end == "2026-12-14":
            return prior, keys[:-1], contract, None
        return frame.iloc[:0], keys, {}, None
    monkeypatch.setattr(fallback, "_local", local)
    monkeypatch.setattr(fallback, "_independent_anchor", lambda *_: {
        **frame.iloc[-1].to_dict(), "source": "fixture_raw", "batch_id": "fixture-raw"})
    def east(*a, **kw):
        bad = frame.copy()
        if rejection == "historical_qfq_mismatch":
            bad.loc[0, "close"] = 10.5
        return bad, {"source": "eastmoney", "adjustment_contract": {
            "provider": "eastmoney", "adjustment_mode": "qfq", "parameters": {"fqt": "1"}},
            "trading_statuses": dict.fromkeys(keys, "1") if rejection == "historical_qfq_mismatch" else {}}
    monkeypatch.setattr(fallback, "fetch_source_daily", east)
    monkeypatch.setattr(fallback, "fetch_baostock_qfq", lambda *_: (frame.copy(), {
        "status": "returned", "adjustflag": "2", "received_at": "2026-12-15T08:00:00Z",
        "trading_statuses": dict.fromkeys(keys, "1")}))
    writes = []
    monkeypatch.setattr(fallback.data_coverage_repo, "record_observation_only",
                        lambda **kw: writes.append(kw) or "fixture-batch")
    result = fallback._collect_stock("600460", "2026-12-15", verified_non_st=True,
        identity_reference=identity_fixture(), identity_cutoff="2026-12-15T16:30:00+08:00")
    assert result["status"] == "written" and result["source"] == "baostock"
    assert result["rejected_candidates"][0]["status"] == rejection
    assert len(writes) == 1 and writes[0]["source"] == "baostock"


def test_qfq_fallback_does_not_request_listing_data_when_all_identity_rows_are_filtered(monkeypatch):
    class FrozenDateTime(RealDateTime):
        @classmethod
        def now(cls, tz=None):
            return RealDateTime(2026, 12, 15, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    monkeypatch.setattr(fallback, "datetime", FrozenDateTime)
    monkeypatch.setattr(
        fallback, "_collect_stock",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not collect")),
    )
    result = fallback.collect_verified_qfq_fallback("2026-12-15", {
        "request_record": {"params": {"trade_date": "20261215", "st_checks": [{
            "ts_code": "300001.SZ", "status": "verified_non_st", "is_st": "0",
            "identity_as_of": "2026-12-15",
        }]}},
        "persistence": {"written_rows": 1},
    })
    assert result["status"] == "no_eligible_codes"
    assert result["identity_checks_received"] == 1
    assert result["identity_checks_eligible"] == 0
    assert result["listing_metadata_status"] == "not_requested_no_eligible_codes"
