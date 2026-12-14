from datetime import datetime, timedelta, timezone

from analysis.evidence_sections import _valid_data_clock, build_evidence_sections_v1
from webui.services.first_screen_contract import build_contract_v2_response


def test_ready_envelope_with_no_metric_provenance_is_downgraded():
    sections = build_evidence_sections_v1({
        "quant_matrix": {"data_status": "fresh", "last_updated": "2026-12-02T10:00:00"},
        "capital_rankings": {"data_status": "fresh"},
    })

    assert sections["technical"]["status"] == "unavailable"
    assert sections["technical"]["value"] is None
    assert "evidence_value_missing" in sections["technical"]["reason_codes"]
    assert "evidence_source_missing" in sections["technical"]["reason_codes"]
    assert "evidence_reference_missing" in sections["technical"]["reason_codes"]
    assert sections["capital_flow"]["status"] == "unavailable"
    assert sections["capital_flow"]["value"] is None


def test_radar_score_cannot_borrow_provenance_from_page_summary():
    sections = build_evidence_sections_v1({
        "quant_matrix": {"data_status": "fresh", "last_updated": "2026-12-02T10:00:00"},
        "overview": {"radar": {"volume_price_game": {"score": 48, "label": "震荡"}}},
        "review_data_basis": {
            "daily_ohlcv_basis_verified": True,
            "daily_ohlcv_coverage_status": "complete",
            "daily_ohlcv_source": "pingan_terminal",
            "daily_ohlcv_as_of": "2026-12-01",
            "daily_ohlcv_evidence_ids": ["independently-read-batch"],
        },
    })

    technical = sections["technical"]
    assert technical["value"] == 48
    assert technical["source"] is None
    assert technical["asof"] is None
    assert technical["status"] == "unavailable"
    assert not technical["evidence_ids"]


def test_verified_qfq_batch_reference_allows_technical_evidence_to_be_ready():
    sections = build_evidence_sections_v1({
        "overview": {"radar": {"volume_price_game": {
            "score": 48, "data_status": "fresh", "source": "pingan_terminal",
            "data_as_of": "2026-12-01", "evidence_ids": ["ohlcv-batch-600460-20261201"],
        }}},
    })

    technical = sections["technical"]
    assert technical["status"] == "ready"
    assert technical["value"] == 48
    assert technical["source"] == "pingan_terminal"
    assert technical["asof"] == "2026-12-01"
    assert technical["evidence_ids"] == ["ohlcv-batch-600460-20261201"]
    assert technical["formal_usable_for_prediction"] is False


def test_quote_or_historical_bars_do_not_upgrade_an_unverified_metric():
    sections = build_evidence_sections_v1(
        {"quant_matrix": {"data_status": "fresh", "last_updated": "2026-12-02T10:00:00"}},
        quote={"online_verified": True, "quote_date": "2026-12-02", "source": "tencent"},
        historical={
            "status": "ready", "source_id": "pingan_terminal", "data_as_of": "2026-12-01",
            "formal_usable_for_prediction": True,
        },
    )

    assert sections["technical"]["status"] == "unavailable"
    assert sections["technical"]["asof"] is None
    assert sections["technical"]["source"] is None


def test_capital_flow_value_needs_source_clock_and_evidence_reference():
    sections = build_evidence_sections_v1({
        "capital_rankings": {
            "moneyflow": {
                "data_status": "fresh",
                "row": {
                    "net_amount": 125000.0,
                    "last_date": "2026-12-01",
                    "raw": {"source_id": "pingan_terminal"},
                },
            },
        },
    })

    flow = sections["capital_flow"]
    assert flow["value"] is None
    assert flow["source"] is None
    assert flow["asof"] == "2026-12-01"
    assert flow["status"] == "unavailable"
    assert "moneyflow_daily_lineage_missing" in flow["reason_codes"]


def test_capital_flow_window_does_not_mix_providers_or_count_one_day_as_five():
    first = {"trade_date": "20261130", "source": "pingan_terminal", "detail_level": "size_bucket",
             "amount_unit": "万元", "file_sha256": "a" * 64, "net_amount": 2.0}
    last = {**first, "trade_date": "20261201", "file_sha256": "b" * 64, "net_amount": -2.0}

    def evidence(details):
        row = {"net_amount": 0.0, "last_date": "2026-12-01", "detail_rows": details}
        return build_evidence_sections_v1({"capital_rankings": {"moneyflow": {
            "data_status": "fresh", "days": 5, "row": row,
        }}})["capital_flow"]

    mixed = evidence([first, {**last, "source": "eastmoney"}])
    assert mixed["status"] == "unavailable" and mixed["value"] is None
    partial = evidence([first, last])
    assert partial["status"] == "collecting" and partial["value"] == 0.0
    assert len(partial["evidence_ids"]) == 2
    assert evidence([first, {**last, "net_amount": -1.0}])["value"] is None


def test_explicit_evidence_can_be_ready_and_zero_is_not_treated_as_missing():
    sections = build_evidence_sections_v1({
        "technical": {
            "data_status": "fresh", "value": 0, "source": "verified-feed",
            "data_as_of": "2026-12-01", "evidence_ids": ["record-123"],
            "formal_usable_for_prediction": True,
        },
    })

    technical = sections["technical"]
    assert technical["status"] == "ready"
    assert technical["value"] == 0
    assert technical["evidence_ids"] == ["record-123"]
    assert technical["formal_usable_for_prediction"] is True


def test_future_or_malformed_data_clock_cannot_be_ready():
    for clock in ("not-a-date", "9999-12-31"):
        section = build_evidence_sections_v1({
            "technical": {
                "data_status": "fresh", "value": 3, "source": "verified-feed",
                "data_as_of": clock, "evidence_ids": ["record-123"],
            },
        })["technical"]

        assert section["status"] == "unavailable"
        assert "evidence_asof_invalid_or_future" in section["reason_codes"]


def test_same_day_future_timestamp_is_not_a_valid_data_clock():
    shanghai = timezone(timedelta(hours=8))
    now = datetime(2026, 12, 2, 15, 30, tzinfo=shanghai)

    assert _valid_data_clock("2026-12-02T15:29:59+08:00", now=now)
    assert not _valid_data_clock("2026-12-02T15:30:01+08:00", now=now)
    assert not _valid_data_clock("2026-12-02T07:31:00Z", now=now)
    assert _valid_data_clock("2026-12-02", now=now)


def test_partial_financial_evidence_rejects_a_future_clock():
    section = build_evidence_sections_v1({
        "fundamental": {"data_status": "partial", "partial_score": 42,
                        "source": "financial-provider", "data_as_of": "2612-01-20"},
    })["fundamental"]
    assert section["status"] == "unavailable"
    assert section["value"] is None
    assert section["asof"] is None
    assert "evidence_asof_invalid_or_future" in section["reason_codes"]


def test_contract_downgrades_overall_ready_when_required_sections_are_unavailable():
    response = build_contract_v2_response(
        code="600460",
        mode="realtime",
        quote={"online_verified": True, "price": 23.9, "quote_date": "2026-12-02", "source": "tencent"},
        suite={
            "success": True,
            "quant_matrix": {"data_status": "fresh", "last_updated": "2026-12-02T10:00:00"},
            "capital_rankings": {"data_status": "fresh"},
        },
    )

    assert response["analysis_status"] == "partial"
    assert "required_evidence_incomplete" in response["reason_codes"]


def test_auxiliary_moneyflow_remains_separate_from_canonical_capital_flow():
    response = build_contract_v2_response(
        code="600460",
        mode="realtime",
        quote={"online_verified": True, "price": 23.9, "quote_date": "2026-12-02", "source": "tencent"},
        suite={"success": True},
        auxiliary_capital_flow={
            "data_status": "ready",
            "value": -24213540,
            "source": "eastmoney_efinance",
            "data_as_of": "2026-12-01",
            "evidence_ids": [f"eastmoney-row-{index}" for index in range(5)],
            "formal_usable_for_prediction": False,
            "reason_codes": ["auxiliary_source_only_not_used_for_score"],
        },
    )

    sections = response["evidence_sections_v1"]
    assert sections["capital_flow"]["status"] == "unavailable"
    assert sections["capital_flow"]["value"] is None
    assert sections["capital_flow_auxiliary"]["status"] == "ready"
    assert sections["capital_flow_auxiliary"]["source"] == "eastmoney_efinance"
    assert sections["capital_flow_auxiliary"]["value"] == -24213540
    assert sections["capital_flow_auxiliary"]["formal_usable_for_prediction"] is False


def test_auxiliary_moneyflow_method_change_is_partial_not_collecting():
    response = build_contract_v2_response(
        code="600460",
        mode="realtime",
        quote={"online_verified": True, "price": 23.9, "quote_date": "2026-12-09", "source": "tencent"},
        suite={"success": True},
        auxiliary_capital_flow={
            "data_status": "partial",
            "value": None,
            "source": "eastmoney_efinance",
            "data_as_of": "2026-12-09",
            "evidence_ids": [f"eastmoney-row-{index}" for index in range(5)],
            "formal_usable_for_prediction": False,
            "reason_codes": ["moneyflow_method_changed_aggregate_suppressed"],
            "days": 5,
        },
    )

    auxiliary = response["evidence_sections_v1"]["capital_flow_auxiliary"]
    assert auxiliary["status"] == "partial"
    assert auxiliary["value"] is None
    assert auxiliary["formal_usable_for_prediction"] is False
    assert "moneyflow_method_changed_aggregate_suppressed" in auxiliary["reason_codes"]
