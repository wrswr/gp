# tests/test_scoring_health_service.py
"""ScoringHealthService：分档统计正确性(全量 + 最近1个月) / 降级run占比 /
B级退化警示 / 空态(无CSV、坏CSV)。构造临时 backtest_rebuilt_*.csv 离线验证。

2026-07-09 起数据源 SQLite 优先(backtest_recommendation 表),表空回退 CSV;
故所有 CSV 用例先隔离到空临时库,另有 DB 优先用例。
"""
from __future__ import annotations

import pytest

from data_store import backtest_recommendation_repo as btr
from data_store import connection as conn_mod
from webui.services.scoring_health_service import ScoringHealthService


@pytest.fixture(autouse=True)
def _isolated_empty_db(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "health.sqlite"))
    conn_mod.reset_for_testing()
    yield
    conn_mod.reset_for_testing()


CSV_HEADER = "report_date,filename,rank,code,name,score,quant_score,return_5d\n"


def _write_csv(directory, name, rows):
    directory.mkdir(parents=True, exist_ok=True)
    lines = [CSV_HEADER]
    for r in rows:
        lines.append(
            f"{r['date']},f.md,1,{r.get('code', '600000')},{r.get('name', 'X')},{r['score']},"
            f"{'' if r.get('quant') is None else r['quant']},"
            f"{'' if r.get('ret') is None else r['ret']}\n"
        )
    path = directory / name
    path.write_text("".join(lines), encoding="utf-8")
    return path


def _tier_map(health):
    return {t["tier"]: t for t in health["tiers"]}


def test_empty_dir_returns_explicit_unavailable(tmp_path):
    svc = ScoringHealthService([tmp_path / "results"])
    health = svc.health()
    assert health["available"] is False
    assert "暂无回测数据" in health["message"]


def test_sqlite_takes_priority_over_csv(tmp_path):
    """backtest_recommendation 表有数据时优先于目录里的 CSV。"""
    _write_csv(tmp_path / "backtest", "recommendations.csv",
               [{"date": "2026-01-01", "score": 40, "quant": 0, "ret": -9.0}])
    btr.upsert_rows([{
        'report_date': '2026-07-01', 'rank': 1, 'code': '600519', 'name': 'X',
        'score': 90, 'quant_score': 80, 'return_5d': 4.0,
    }])

    health = ScoringHealthService([tmp_path]).health()
    assert health["available"] is True
    assert health["source"] == "sqlite"
    assert health["file"] == "backtest_recommendation"
    assert health["total_rows"] == 1
    assert health["date_range"]["start"] == "2026-07-01"
    assert health["baseline"]["full"]["avg_return"] == pytest.approx(4.0)


def test_current_research_universe_excludes_chinext_and_identified_st_rows(tmp_path):
    _write_csv(
        tmp_path,
        "backtest_rebuilt_20260103_000000.csv",
        [
            {"date": "2026-01-01", "code": "600000", "name": "浦发银行", "score": 72, "quant": 60, "ret": 1.0},
            {"date": "2026-01-02", "code": "300410", "name": "正业科技", "score": 72, "quant": 60, "ret": 50.0},
            {"date": "2026-01-03", "code": "600001", "name": "*ST 示例", "score": 72, "quant": 60, "ret": -50.0},
            {"date": "2026-01-04", "code": "600002", "name": "", "score": 72, "quant": 60, "ret": 99.0},
        ],
    )

    health = ScoringHealthService([tmp_path]).health()

    assert health["available"] is True
    assert health["total_rows"] == 1
    assert health["universe"]["id"] == "shenzhen_shanghai_mainboard_non_st"
    assert health["universe"]["input_rows"] == 4
    assert health["universe"]["included_rows"] == 1
    assert health["universe"]["excluded_rows"] == 3
    assert health["universe"]["excluded_by_reason"] == {
        "outside_sh_sz_mainboard": 1,
        "security_identity_unknown": 1,
        "st_security": 1,
    }


def test_direction_history_uses_only_current_research_universe():
    import pandas as pd

    history = pd.DataFrame(
        [
            {"code": "600000", "name": "浦发银行", "score": 72, "return_5d": 1.0, "report_date": "2026-01-01"},
            {"code": "300410", "name": "正业科技", "score": 72, "return_5d": 50.0, "report_date": "2026-01-01"},
            {"code": "600001", "name": "*ST 示例", "score": 72, "return_5d": -50.0, "report_date": "2026-01-01"},
            {"code": "600002", "name": "", "score": 72, "return_5d": 99.0, "report_date": "2026-01-01"},
        ]
    )

    prepared = ScoringHealthService.prepare_direction_history(history, as_of="2026-03-01")

    assert prepared["code_norm"].tolist() == ["600000"]
    assert prepared.attrs["research_universe"]["excluded_rows"] == 3
    assert prepared.attrs["research_universe"]["excluded_by_reason"]["security_identity_unknown"] == 1


def test_falls_back_to_backtest_recommendations_csv(tmp_path):
    rows = [
        {"date": "2026-06-10", "score": 90, "quant": 80, "ret": 3.0},
        {"date": "2026-06-10", "score": 72, "quant": 60, "ret": -1.0},
    ]
    _write_csv(tmp_path / "backtest", "recommendations.csv", rows)

    health = ScoringHealthService([tmp_path]).health()
    assert health["available"] is True
    assert health["file"] == "recommendations.csv"
    assert health["source"] == "recommendations"
    assert health["total_rows"] == 2
    assert health["baseline"]["full"]["win_rate"] == pytest.approx(0.5)
    assert health["daily"][0]["date"] == "2026-06-10"
    assert health["daily"][0]["win_rate"] is None
    assert health["daily"][0]["avg_return"] is None
    assert health["daily"][0]["annualized_return"] is None
    assert health["daily"][0]["rolling_annualized_return"] is None
    assert health["top_recent"] == [] and health["lag_recent"] == []


def test_prefers_newer_recommendations_over_older_rebuilt_csv(tmp_path):
    import os

    old_rebuilt = _write_csv(
        tmp_path,
        "backtest_rebuilt_20260401_000000.csv",
        [{"date": "2026-04-01", "score": 72, "quant": 60, "ret": -5.0}],
    )
    recommendations = _write_csv(
        tmp_path / "backtest",
        "recommendations.csv",
        [{"date": "2026-07-02", "score": 90, "quant": 80, "ret": 4.0}],
    )
    os.utime(old_rebuilt, (1, 1))
    os.utime(recommendations, (2, 2))

    health = ScoringHealthService([tmp_path]).health()

    assert health["source"] == "recommendations"
    assert health["file"] == "recommendations.csv"
    assert health["date_range"]["start"] == "2026-07-02"
    assert health["baseline"]["full"]["avg_return"] == pytest.approx(4.0)


def test_sample_rows_pad_code_when_identity_is_present(tmp_path):
    path = tmp_path / "backtest" / "recommendations.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "report_date,code,name,score,quant_score,return_5d\n"
        "2026-06-10,2183,测试股票,90,80,3.0\n"
        "2026-06-10,600000,浦发银行,72,60,-1.0\n",
        encoding="utf-8",
    )

    health = ScoringHealthService([tmp_path]).health()

    assert health["available"] is True
    assert health["top_recent"][0]["code"] == "002183"
    assert health["top_recent"][0]["name"] == "测试股票"
    assert health["lag_recent"][0]["code"] == "600000"
    assert {row["code"] for row in health["top_recent"]}.isdisjoint(
        {row["code"] for row in health["lag_recent"]}
    )


def test_tier_stats_full_and_recent_window(tmp_path):
    rows = []
    # 30 个交易日,每天一条 B 级(score=72):前 10 天亏,后 20 天赚
    for i in range(30):
        rows.append({
            "date": f"2026-01-{i + 1:02d}" if i < 27 else f"2026-02-{i - 26:02d}",
            "score": 72, "quant": 60, "ret": -1.0 if i < 10 else 2.0,
        })
    # 全量再加: S(88,+5) A(80,-2) C(40,+1,且 score<50 → 降级)
    rows.append({"date": "2026-01-01", "score": 88, "quant": 70, "ret": 5.0})
    rows.append({"date": "2026-01-01", "score": 80, "quant": 70, "ret": -2.0})
    rows.append({"date": "2026-01-01", "score": 40, "quant": 0, "ret": 1.0})
    _write_csv(tmp_path, "backtest_rebuilt_20260101_000000.csv", rows)

    health = ScoringHealthService([tmp_path]).health()
    assert health["available"] is True
    assert health["total_rows"] == 33
    assert health["date_range"]["days"] == 30
    tiers = _tier_map(health)

    # S: 1 条全胜
    assert tiers["S"]["full"]["n"] == 1
    assert tiers["S"]["full"]["win_rate"] == pytest.approx(1.0)
    # A: 1 条全亏
    assert tiers["A"]["full"]["win_rate"] == pytest.approx(0.0)
    # B 全量: 30 条,20 胜 → 2/3
    assert tiers["B"]["full"]["n"] == 30
    assert tiers["B"]["full"]["win_rate"] == pytest.approx(20 / 30, abs=1e-4)
    # B 最近1个月(按最后日期向前31天): i=2..29,20胜/28条
    assert health["recent_window_label"] == "最近1个月"
    assert tiers["B"]["recent"]["n"] == 28
    assert tiers["B"]["recent"]["win_rate"] == pytest.approx(20 / 28, abs=1e-4)
    assert tiers["B"]["recent"]["avg_return"] == pytest.approx(32 / 28, abs=1e-4)
    # C: 1 条
    assert tiers["C"]["full"]["n"] == 1
    # 降级: quant=0 一条 + score<50 同一条 → 1/33
    assert health["degraded"]["count"] == 1
    assert health["degraded"]["ratio"] == pytest.approx(1 / 33, abs=1e-4)
    # B 最近1个月胜率高于阈值 → 无退化警示
    assert health["warnings"]["b_tier_recent_degraded"] is False


def test_health_can_filter_custom_date_range(tmp_path):
    rows = [
        {"date": "2026-05-01", "score": 90, "quant": 80, "ret": 5.0},
        {"date": "2026-06-01", "score": 72, "quant": 60, "ret": -2.0},
    ]
    _write_csv(tmp_path, "backtest_rebuilt_20260601_000000.csv", rows)

    health = ScoringHealthService([tmp_path]).health(start_date="2026-06-01", end_date="2026-06-30")

    assert health["available"] is True
    assert health["total_rows"] == 1
    assert health["date_range"]["start"] == "2026-06-01"
    assert health["available_date_range"]["start"] == "2026-05-01"
    assert health["recent_window_label"] == "所选区间"
    assert health["filter"]["window"] == "custom"
    assert _tier_map(health)["B"]["full"]["n"] == 1


def test_health_recent_month_filter_uses_latest_available_date(tmp_path):
    rows = [
        {"date": "2026-04-01", "score": 90, "quant": 80, "ret": 5.0},
        {"date": "2026-06-01", "score": 72, "quant": 60, "ret": -2.0},
    ]
    _write_csv(tmp_path, "backtest_rebuilt_20260601_000000.csv", rows)

    health = ScoringHealthService([tmp_path]).health(recent_month=True)

    assert health["available"] is True
    assert health["total_rows"] == 1
    assert health["date_range"]["start"] == "2026-06-01"
    assert health["available_date_range"]["days"] == 2
    assert health["filter"]["window"] == "recent_month"


def test_b_tier_recent_degraded_warning(tmp_path):
    rows = [{"date": f"2026-03-{i + 1:02d}", "score": 72, "quant": 60, "ret": -1.0}
            for i in range(10)]
    _write_csv(tmp_path, "backtest_rebuilt_20260301_000000.csv", rows)

    health = ScoringHealthService([tmp_path]).health()
    assert health["tiers"][2]["tier"] == "B"
    assert health["warnings"]["b_tier_recent_degraded"] is True


def test_rows_without_returns_are_counted_but_not_evaluated(tmp_path):
    rows = [
        {"date": "2026-04-01", "score": 72, "quant": 60, "ret": 3.0},
        {"date": "2026-04-01", "score": 72, "quant": 60, "ret": None},  # 5日收益未出
    ]
    _write_csv(tmp_path, "backtest_rebuilt_20260401_000000.csv", rows)

    health = ScoringHealthService([tmp_path]).health()
    b = _tier_map(health)["B"]
    assert b["full"]["n"] == 2
    assert b["full"]["evaluable"] == 1
    assert b["full"]["win_rate"] == pytest.approx(1.0)


def test_picks_latest_csv_by_mtime(tmp_path):
    import os
    old = _write_csv(tmp_path, "backtest_rebuilt_20260101_000000.csv",
                     [{"date": "2026-01-01", "score": 90, "quant": 70, "ret": 1.0}])
    new = _write_csv(tmp_path, "backtest_rebuilt_20260501_000000.csv",
                     [{"date": "2026-05-01", "score": 72, "quant": 60, "ret": 1.0}])
    os.utime(old, (1, 1))

    health = ScoringHealthService([tmp_path]).health()
    assert health["file"] == new.name
    assert _tier_map(health)["B"]["full"]["n"] == 1
    assert _tier_map(health)["S"]["full"]["n"] == 0


def test_invalid_csv_degrades_to_unavailable(tmp_path):
    (tmp_path / "backtest_rebuilt_20260601_000000.csv").write_text(
        "foo,bar\n1,2\n", encoding="utf-8")
    health = ScoringHealthService([tmp_path]).health()
    assert health["available"] is False


def test_report_window_parity_block(tmp_path, monkeypatch):
    """report_window = markdown 报告「历史回测表现」同口径:
    以最新样本日为锚,预留最近10个交易日得 cutoff,再向前回看1个自然月;
    分档用 canonical S≥85/A 78-85/B 70-78/C<70。"""
    import webui.services.scoring_health_service as svc_mod
    monkeypatch.setattr(svc_mod, "_calendar_trade_days", lambda anchor: [])

    rows = []
    # 20 个样本日(交易日历不可用时以样本日作交易日代理)
    for i in range(20):
        rows.append({
            "date": f"2026-04-{i + 1:02d}",
            "score": 88, "quant": 70,
            "ret": -1.0 if i == 9 else 1.0,
        })
    # 80 分在报告口径下应落 A 档(78-85),而不是旧报告的 80-85 之外
    rows.append({"date": "2026-04-05", "score": 80, "quant": 70, "ret": 2.0})
    _write_csv(tmp_path, "backtest_rebuilt_20260420_000000.csv", rows)

    health = ScoringHealthService([tmp_path]).health()
    rw = health["report_window"]
    assert rw is not None
    # 20 日预留最后 10 日 → cutoff = 第 11 个自然样本日
    assert rw["cutoff"] == "2026-04-10"
    assert rw["window_start"] == "2026-03-10"
    tiers = {t["tier"]: t["stats"] for t in rw["tiers"]}
    # 窗口内 S = 04-01..04-10 共 10 条(9 胜 1 负),04-11 之后被预留期排除
    assert tiers["S"]["n"] == 10
    assert tiers["S"]["win_rate"] == pytest.approx(0.9)
    assert tiers["S"]["avg_return"] == pytest.approx(0.8)
    assert tiers["A"]["n"] == 1
    assert tiers["A"]["win_rate"] == pytest.approx(1.0)
    assert rw["baseline"]["n"] == 11


def _daily_map(health):
    return {r["date"]: r for r in health["daily"]}


def test_rolling_annualized_chains_report_days_geometrically(tmp_path):
    """达到样本门槛后，滚动年化才按报告日几何链乘。"""
    from datetime import date, timedelta

    from analysis.backtest_metrics import annualize_chained

    returns = [10.0, -10.0] * 10
    rows = []
    start = date(2026, 5, 1)
    for index, value in enumerate(returns):
        day = (start + timedelta(days=index)).isoformat()
        rows.extend(
            {"date": day, "score": 72, "quant": 60, "ret": value}
            for _ in range(2 * 30)
        )
    _write_csv(tmp_path, "backtest_rebuilt_20260520_000000.csv", rows)

    daily = _daily_map(ScoringHealthService([tmp_path]).health())

    expected = annualize_chained(returns, [2] * len(returns))
    assert expected == pytest.approx(-22.37, abs=1e-2)
    last_day = (start + timedelta(days=len(returns) - 1)).isoformat()
    assert daily[last_day]["rolling_annualized_return"] == pytest.approx(expected, abs=1e-2)
    # End-to-end daily counts are the original weights scaled by 30 to meet
    # the current daily display gate. The independently calculated expected
    # retains the original weights because uniform scaling leaves the chain unchanged.
    assert daily[last_day]["annualized_return"] is not None

    low_dir = tmp_path / "original-two-samples-per-day"
    low_rows = []
    for index, value in enumerate(returns):
        day = (start + timedelta(days=index)).isoformat()
        low_rows.extend({"date": day, "score": 72, "quant": 60, "ret": value} for _ in range(2))
    _write_csv(low_dir, "backtest_rebuilt_20260520_000000.csv", low_rows)
    low_daily = _daily_map(ScoringHealthService([low_dir]).health())
    assert low_daily[last_day]["avg_return"] is None
    assert low_daily[last_day]["annualized_return"] is None
    assert low_daily[last_day]["rolling_annualized_return"] is None


def test_rolling_annualized_is_none_on_days_without_evaluable_samples(tmp_path):
    """5 日收益尚未走完的报告日不得挂上一日的陈旧值(前端会画成假平线)。"""
    rows = [
        {"date": "2026-05-06", "score": 72, "quant": 60, "ret": 4.0},
        {"date": "2026-05-07", "score": 72, "quant": 60, "ret": None},
        {"date": "2026-05-08", "score": 72, "quant": 60, "ret": None},
    ]
    _write_csv(tmp_path, "backtest_rebuilt_20260508_000000.csv", rows)

    daily = _daily_map(ScoringHealthService([tmp_path]).health())

    assert daily["2026-05-06"]["avg_return"] is None
    assert daily["2026-05-06"]["annualized_return"] is None
    assert daily["2026-05-06"]["rolling_annualized_return"] is None
    assert daily["2026-05-07"]["evaluable"] == 0
    assert daily["2026-05-07"]["rolling_annualized_return"] is None
    assert daily["2026-05-08"]["rolling_annualized_return"] is None


def test_rolling_window_spans_report_days_not_only_valued_days(tmp_path):
    """窗口按最近 20 个报告日取(空天照样占位),旧值不能因为中间空天而赖在窗口里。"""
    rows = [{"date": "2026-05-01", "score": 72, "quant": 60, "ret": 30.0}
            for _ in range(30)]
    # 中间 20 个报告日无可评估样本 → 05-01 应被挤出窗口
    for i in range(2, 22):
        rows.append({"date": f"2026-05-{i:02d}", "score": 72, "quant": 60, "ret": None})
    rows.extend({"date": "2026-05-22", "score": 72, "quant": 60, "ret": 1.0}
                for _ in range(30))
    _write_csv(tmp_path, "backtest_rebuilt_20260522_000000.csv", rows)

    daily = _daily_map(ScoringHealthService([tmp_path]).health())
    last = daily["2026-05-22"]

    # 窗口中只有 05-22 有可评估收益；不足 20 个有效报告日，不做年化。
    assert last["rolling_annualized_return"] is None


def test_rolling_annualized_weights_days_by_evaluable_count(tmp_path):
    """达到最小日期和样本门槛后，按每日可评估股票数加权。"""
    from datetime import date, timedelta

    from analysis.backtest_metrics import annualize_chained

    start = date(2026, 5, 1)
    daily_returns = [10.0, -10.0] + [0.0] * 18
    daily_weights = [1, 10] + [2] * 18
    rows = []
    for index, (value, count) in enumerate(zip(daily_returns, daily_weights)):
        day = (start + timedelta(days=index)).isoformat()
        rows.extend(
            {"date": day, "score": 72, "quant": 60, "ret": value}
            for _ in range(count * 30)
        )
    _write_csv(tmp_path, "backtest_rebuilt_20260520_000000.csv", rows)

    daily = _daily_map(ScoringHealthService([tmp_path]).health())

    last_day = (start + timedelta(days=len(daily_returns) - 1)).isoformat()
    expected = annualize_chained(daily_returns, daily_weights)
    assert expected == pytest.approx(-64.21, abs=1e-2)
    assert daily[last_day]["rolling_annualized_return"] == pytest.approx(expected, abs=1e-2)

    low_dir = tmp_path / "original-unequal-daily-weights"
    low_rows = []
    for index, (value, count) in enumerate(zip(daily_returns, daily_weights)):
        day = (start + timedelta(days=index)).isoformat()
        low_rows.extend({"date": day, "score": 72, "quant": 60, "ret": value} for _ in range(count))
    _write_csv(low_dir, "backtest_rebuilt_20260520_000000.csv", low_rows)
    low_daily = _daily_map(ScoringHealthService([low_dir]).health())
    assert low_daily[last_day]["avg_return"] is None
    assert low_daily[last_day]["annualized_return"] is None
    assert low_daily[last_day]["rolling_annualized_return"] is None


def test_rolling_annualized_does_not_display_below_daily_sample_gate(tmp_path):
    """Twenty days with 29 rows each still do not meet the daily 30-row gate."""
    from datetime import date, timedelta

    start = date(2026, 6, 1)
    rows = []
    for index in range(20):
        day = (start + timedelta(days=index)).isoformat()
        rows.extend({"date": day, "score": 72, "quant": 60, "ret": 1.0} for _ in range(29))
    _write_csv(tmp_path, "backtest_rebuilt_20260620_000000.csv", rows)

    daily = _daily_map(ScoringHealthService([tmp_path]).health())
    last_day = (start + timedelta(days=19)).isoformat()
    assert daily[last_day]["evaluable"] == 29
    assert daily[last_day]["avg_return"] is None
    assert daily[last_day]["annualized_return"] is None
    assert daily[last_day]["rolling_annualized_return"] is None


def test_report_window_absent_when_history_too_short(tmp_path, monkeypatch):
    """样本日不足以预留 10 个交易日时不产出 report_window(与报告行为一致)。"""
    import webui.services.scoring_health_service as svc_mod
    monkeypatch.setattr(svc_mod, "_calendar_trade_days", lambda anchor: [])

    rows = [{"date": f"2026-04-{i + 1:02d}", "score": 88, "quant": 70, "ret": 1.0}
            for i in range(5)]
    _write_csv(tmp_path, "backtest_rebuilt_20260405_000000.csv", rows)

    health = ScoringHealthService([tmp_path]).health()
    assert health["available"] is True
    assert health["report_window"] is None


_CURRENT_SCORE_CONTRACT = "decision-framework-v2+approved-factor:current"
_CURRENT_SCORER_MANIFEST = "a" * 64


def _direction_rows(count, *, code="600000", name="浦发银行", contract=_CURRENT_SCORE_CONTRACT,
                    manifest=_CURRENT_SCORER_MANIFEST):
    rows = []
    for index in range(count):
        rows.append({
            "code": code,
            "name": name,
            "score": 72,
            "return_5d": 1.0 if index % 2 == 0 else -1.0,
            "report_date": "2026-01-05",
            "score_contract_version": contract,
            "scorer_manifest_hash": manifest,
        })
    return rows


def test_directional_forecast_preserves_baseline_without_contract_identity():
    import pandas as pd

    history = pd.DataFrame([
        {key: value for key, value in row.items()
         if key not in {"score_contract_version", "scorer_manifest_hash"}}
        for row in _direction_rows(20)
    ])
    prepared = ScoringHealthService.prepare_direction_history(history, as_of="2026-03-01")

    result = ScoringHealthService.directional_forecast("600000", 72, prepared)

    assert result["available"] is True
    assert result["sample_count"] == 20
    assert result["up_pct"] == pytest.approx(50.0)
    assert result["down_pct"] == pytest.approx(50.0)
    assert result["identity_filter_applied"] is False
    assert result["reason"] is None


def test_directional_forecast_uses_only_exact_score_identity_and_reports_denominator():
    import pandas as pd

    rows = _direction_rows(20)
    rows.extend([
        *_direction_rows(1, contract=None),
        *_direction_rows(1, manifest=None),
        *_direction_rows(1, contract=None, manifest=None),
        *_direction_rows(1, contract="older-contract"),
    ])
    prepared = ScoringHealthService.prepare_direction_history(
        pd.DataFrame(rows), as_of="2026-03-01",
    )

    result = ScoringHealthService.directional_forecast(
        "600000", 72, prepared,
        require_exact_contract=True,
        score_contract_version=_CURRENT_SCORE_CONTRACT,
        scorer_manifest_hash=_CURRENT_SCORER_MANIFEST,
    )

    assert result["available"] is True
    assert result["sample_count"] == 20
    assert result["identity_filter_applied"] is True
    assert result["history_input_count"] == 24
    assert result["identity_input_count"] == 24
    assert result["matching_identity_count"] == 20
    assert result["mature_matching_count"] == 20
    assert result["excluded_count"] == 4
    assert result["excluded_by_reason"] == {
        "history_both_identity_fields_missing": 1,
        "history_score_contract_version_missing": 1,
        "history_scorer_manifest_hash_missing": 1,
        "score_identity_mismatch": 1,
    }


def test_directional_forecast_does_not_reach_peer_threshold_with_other_contract_rows():
    import pandas as pd

    rows = _direction_rows(19)
    rows.extend(_direction_rows(10, code="600519", name="贵州茅台"))
    rows.extend([
        *_direction_rows(1, code="600519", name="贵州茅台", contract="older-contract"),
        *_direction_rows(1, code="600519", name="贵州茅台", manifest="b" * 64),
        *_direction_rows(1, code="600519", name="贵州茅台", contract=None),
        *_direction_rows(1, code="600519", name="贵州茅台", manifest=None),
        *_direction_rows(1, code="600519", name="贵州茅台", contract=None, manifest=None),
    ])
    prepared = ScoringHealthService.prepare_direction_history(
        pd.DataFrame(rows), as_of="2026-03-01",
    )

    result = ScoringHealthService.directional_forecast(
        "600000", 72, prepared,
        require_exact_contract=True,
        score_contract_version=_CURRENT_SCORE_CONTRACT,
        scorer_manifest_hash=_CURRENT_SCORER_MANIFEST,
    )

    assert result["available"] is False
    assert result["reason"] == "insufficient_matching_mature_history"
    assert result["sample_count"] == 29
    assert result["history_input_count"] == 34
    assert result["matching_identity_count"] == 29
    assert result["mature_matching_count"] == 29
    assert result["excluded_count"] == 5
    assert sum(result["excluded_by_reason"].values()) == 5


def test_directional_forecast_labels_v4_qfq_research_history_when_stock_samples_are_insufficient():
    import pandas as pd

    rows = []
    for code in ("600519", "600900", "000725", "600699"):
        rows.extend(_direction_rows(1, code=code))
    for row in rows:
        row["sample_source"] = "cross_source_verified_qfq_research_observation_v4"
    prepared = ScoringHealthService.prepare_direction_history(
        pd.DataFrame(rows), as_of="2026-03-01",
    )

    result = ScoringHealthService.directional_forecast(
        "600460", None, prepared,
        require_exact_contract=True,
        score_contract_version=_CURRENT_SCORE_CONTRACT,
        scorer_manifest_hash=_CURRENT_SCORER_MANIFEST,
    )

    assert result["available"] is False
    assert result["reason"] == "insufficient_matching_mature_history"
    assert result["matching_identity_count"] == 4
    assert result["sample_count"] == 0
    assert "前复权研判观察样本" in result["basis"]


def test_directional_forecast_does_not_label_mixed_sources_as_all_qfq():
    import pandas as pd

    rows = _direction_rows(1, code="600519", name="贵州茅台")
    rows.extend(_direction_rows(1, code="600000", name="浦发银行"))
    rows[0]["sample_source"] = "cross_source_verified_qfq_research_observation_v4"
    rows[1]["sample_source"] = "legacy_backtest"
    prepared = ScoringHealthService.prepare_direction_history(
        pd.DataFrame(rows), as_of="2026-03-01",
    )

    result = ScoringHealthService.directional_forecast(
        "600460", None, prepared,
        require_exact_contract=True,
        score_contract_version=_CURRENT_SCORE_CONTRACT,
        scorer_manifest_hash=_CURRENT_SCORER_MANIFEST,
    )

    assert result["available"] is False
    assert result["matching_identity_count"] == 2
    assert result["sample_count"] == 0
    assert result["basis"] == "混合来源历史样本"


def test_directional_forecast_fails_closed_when_history_identity_columns_are_missing():
    import pandas as pd

    history = pd.DataFrame([
        {key: value for key, value in row.items() if key != "scorer_manifest_hash"}
        for row in _direction_rows(20)
    ])

    result = ScoringHealthService.directional_forecast(
        "600000", 72, history,
        require_exact_contract=True,
        score_contract_version=_CURRENT_SCORE_CONTRACT,
        scorer_manifest_hash=_CURRENT_SCORER_MANIFEST,
    )

    assert result["available"] is False
    assert result["reason"] == "history_identity_columns_missing"
    assert result["identity_filter_applied"] is True
    assert result["history_input_count"] == 20
    assert result["identity_input_count"] == 20
    assert result["sample_count"] == 0
    assert result["excluded_count"] == 20
    assert result["excluded_by_reason"] == {"history_identity_columns_missing": 20}


def test_directional_forecast_fails_closed_when_current_identity_is_missing():
    import pandas as pd

    prepared = ScoringHealthService.prepare_direction_history(
        pd.DataFrame(_direction_rows(20)), as_of="2026-03-01",
    )

    result = ScoringHealthService.directional_forecast(
        "600000", 72, prepared,
        require_exact_contract=True,
        score_contract_version=None,
        scorer_manifest_hash=_CURRENT_SCORER_MANIFEST,
    )

    assert result["available"] is False
    assert result["reason"] == "current_score_identity_missing"
    assert result["identity_filter_applied"] is True
    assert result["identity_input_count"] == 20
    assert result["excluded_count"] == 20
    assert result["excluded_by_reason"] == {"current_score_identity_missing": 20}
