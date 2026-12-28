from __future__ import annotations

import datetime as dt

from analysis import external_market_service, overnight_catalyst_service
from analysis import research_health_watchdog as watchdog
from webui.services import batch_status_messages as messages


def test_batch_completion_text_does_not_call_watchlist_or_single_stock_a_market_scan():
    personal = messages.batch_review_completion_message({}, 2)
    market = messages.batch_review_completion_message({"candidate_count": 0}, 2)

    assert personal == "本批个股研判结束：实际返回结果 2 行；评分与准入另行核对。"
    assert "全市场" not in personal
    assert "初筛候选 0 只" not in personal
    assert "本次市场筛选候选研判结束" in market
    assert "初筛候选 0 只" in market


def test_preflight_text_keeps_market_identity_and_joint_ready_counts_distinct():
    text = messages.qfq_preflight_status_text({
        "market_verified_count": 5,
        "identity_verified_count": 3,
        "ready_count": 2,
        "blocked_count": 3,
    })

    assert "行情单独核验 5" in text
    assert "身份单独核验 3" in text
    assert "行情与身份联合就绪 2" in text
    assert "联合阻断 3" in text
    assert "行情已核 2" not in text


def test_watchdog_summary_lists_pending_work_separately_from_warnings(monkeypatch):
    statuses = [
        {"id": "warn_a", "name": "提醒甲", "status": "warn"},
        {"id": "warn_b", "name": "提醒乙", "status": "warn"},
        {"id": "pending_c", "name": "待办丙", "status": "pending"},
    ]
    names = [
        "_check_sqlite_and_worker", "_check_market_and_qfq_coverage",
        "_check_forecast_engine_and_tracks", "_check_scoring_jobs_health",
        "_check_turnover_gate", "_check_windvane_and_catalyst",
        "_check_calendar_coverage", "_check_formal_validation_status",
    ]
    results = [statuses[0], statuses[1], statuses[2]] + [
        {"id": f"ok_{i}", "name": f"通过{i}", "status": "ok"} for i in range(5)
    ]
    for name, result in zip(names, results):
        monkeypatch.setattr(watchdog, name, lambda *args, _result=result, **kwargs: _result)

    report = watchdog.run_research_health_check(
        now=dt.datetime(2026, 12, 28, 12, 0, tzinfo=watchdog._SHANGHAI), persist=False,
    )

    assert report["counts"] == {"ok": 5, "pending": 1, "warn": 2, "error": 0}
    assert "2 项提醒建议处理" in report["overall_label"]
    assert "提醒：提醒甲；提醒乙。" in report["overall_summary"]
    assert "待办：待办丙。" in report["overall_summary"]


def test_watchdog_catalyst_requires_explicit_success_and_valid_matches(monkeypatch):
    monkeypatch.setattr(external_market_service, "fetch_external_windvane", lambda: {"signal": "中性"})

    cases = [
        ({"success": False, "status": "not_configured", "reason_code": "llm_config_missing",
          "message": "token=must-not-appear", "matches": []}, "warn", "未配置", "must-not-appear"),
        ({"success": False, "status": "failed", "reason_code": "llm_authentication_failed",
          "message": "secret-value", "matches": []}, "warn", "llm_authentication_failed", "secret-value"),
        ({"matches": []}, "warn", "状态未知", None),
        ({"success": True, "matches": [{"code": "invalid"}]}, "warn", "格式无效", None),
        ({"success": True, "matches": [], "updated_at": "2026-12-28 08:00:00"}, "ok", "无强催化", None),
    ]
    for payload, expected_status, expected_text, forbidden_text in cases:
        monkeypatch.setattr(overnight_catalyst_service, "scan_overnight_catalysts", lambda **_kw: payload)
        result = watchdog._check_windvane_and_catalyst()
        assert result["status"] == expected_status
        assert expected_text in result["summary"]
        if forbidden_text:
            assert forbidden_text not in result["summary"]
