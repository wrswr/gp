from analysis.limit_up_evidence import verify_limit_up_streak_evidence
from analysis.review_context import build_review_context


CUTOFF = "2026-12-11T15:10:00+08:00"


def _evidence(flags, *, received_at=CUTOFF):
    days = [f"2026-12-{day:02d}" for day in range(7, 7 + len(flags))]
    records = []
    for day, is_up in zip(days, flags):
        records.append({
            "code": "600460", "trade_date": day, "source_id": "official-fixture",
            "received_at": received_at, "adjustment_mode": "raw",
            "basis_reference_status": "known", "basis_reference": "unadjusted",
            "close": 10.0,
            "status": "verified", "suspended": False, "no_price_limit": False,
            "official_is_limit_up": is_up, "official_limit_up_source": "official-fixture",
            "limit_rule_status": "verified",
        })
    return {
        "security_code": "600460",
        "expected_trade_dates": days, "anchor_date": days[-1],
        "calendar_open_dates": days,
        "calendar_reference": {"source": "official-fixture", "version": "2026-v1",
                                "covered_from": days[0], "covered_through": days[-1],
                                "complete": True},
        "decision_cutoff_at": CUTOFF, "records": records,
    }


def test_verified_official_limit_up_marker_counts_only_trailing_streak():
    result = verify_limit_up_streak_evidence(_evidence([True, True, False, True, True]))
    assert result["status"] == "available"
    assert result["streak_count"] == 2
    assert result["event_dates"] == ["2026-12-10", "2026-12-11"]


def test_ordinary_rising_closes_do_not_become_limit_up_streak_or_add_risk():
    score_data = {
        "scores": {"quantitative": 50},
        "details": {
            "momentum": {"consecutive_up_days": 4, "chase_risk_score": 0},
            "technical": {"RSI": 50},
            "limit_up_streak_evidence": None,
        },
    }
    context = build_review_context(score_data)
    assert context["limit_up_evidence"]["status"] == "unknown"
    assert not any(row["name"] == "连续涨停板高位" for row in context["risk_factors"])
    assert any(row["name"] == "连续涨停板状态未核验" and row["contrib"] is None
               for row in context["risk_factors"])


def test_streak_breaks_on_verified_non_limit_day():
    result = verify_limit_up_streak_evidence(_evidence([True, True, False]))
    assert result["status"] == "available"
    assert result["streak_count"] == 0


def test_missing_session_duplicate_or_qfq_input_stays_unknown():
    evidence = _evidence([True, True])
    evidence["records"].pop()
    assert verify_limit_up_streak_evidence(evidence)["reason_code"] == "limit_up_session_missing_or_duplicated"
    evidence = _evidence([True, True])
    evidence["records"][0]["adjustment_mode"] = "qfq"
    assert verify_limit_up_streak_evidence(evidence)["reason_code"] == "limit_up_raw_source_unverified"


def test_skipped_official_session_and_cross_stock_rows_stay_unknown():
    evidence = _evidence([True, True])
    evidence["calendar_open_dates"] = ["2026-12-07", "2026-12-08", "2026-12-09"]
    evidence["expected_trade_dates"] = ["2026-12-07", "2026-12-09"]
    evidence["anchor_date"] = "2026-12-09"
    evidence["records"][1]["trade_date"] = "2026-12-09"
    evidence["calendar_reference"]["covered_from"] = "2026-12-07"
    evidence["calendar_reference"]["covered_through"] = "2026-12-09"
    assert verify_limit_up_streak_evidence(evidence)["reason_code"] == "limit_up_session_window_not_contiguous"

    evidence = _evidence([True, True])
    evidence["records"][0]["code"] = "600519"
    assert verify_limit_up_streak_evidence(evidence)["reason_code"] == "limit_up_instrument_mismatch"


def test_late_receipt_and_missing_limit_rule_stay_unknown():
    assert verify_limit_up_streak_evidence(
        _evidence([True, True], received_at="2026-12-14T10:00:00+08:00")
    )["reason_code"] == "limit_up_received_after_cutoff_or_unknown"
    evidence = _evidence([True, True])
    evidence["records"][0]["limit_rule_status"] = "unknown"
    evidence["records"][0].pop("official_is_limit_up")
    evidence["records"][0].pop("official_limit_up_source")
    assert verify_limit_up_streak_evidence(evidence)["reason_code"] == "limit_up_price_or_rule_unverified"


def test_suspension_and_no_limit_session_break_the_streak():
    for key in ("suspended", "no_price_limit"):
        evidence = _evidence([True, True, True])
        evidence["records"][-1][key] = True
        result = verify_limit_up_streak_evidence(evidence)
        assert result["status"] == "available"
        assert result["streak_count"] == 0
