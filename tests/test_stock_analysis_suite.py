import time

import numpy as np
import pandas as pd
import pytest

from analysis.stock_analysis_suite import StockAnalysisSuite


def _fake_ohlcv(n: int = 120) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    close = 10.0 + rng.normal(0, 0.2, n).cumsum() * 0.1
    return pd.DataFrame({
        "timestamps": pd.date_range("2026-01-01", periods=n, freq="D"),
        "open": close * 0.99, "high": close * 1.02,
        "low": close * 0.98, "close": close,
        "volume": rng.integers(1e6, 5e6, n).astype(float),
        "amount": close * rng.integers(1e6, 5e6, n).astype(float),
    })


def test_radar_main_force_phase_formula():
    """0.5 * control_degree + 0.3 * continuity_score + 0.2 * retail_normalized."""
    from analysis.stock_analysis_suite import compute_main_force_phase_score
    score = compute_main_force_phase_score(
        control_degree=80.0,
        recent_main_positive_days=4,
        main_net=-1_000_000.0,
        retail_net=600_000.0,
    )
    # 0.5*80 + 0.3*(4*20) + 0.2*min(100, abs(600000/1000000)*100) = 40 + 24 + 12 = 76
    assert score == 76


def test_volume_price_game_uses_net_model_votes_not_missing_buys():
    """少量多空票 + 大量观望不应被判成强空/空头占优。"""
    from analysis.stock_analysis_suite import compute_volume_price_game_score

    suite = StockAnalysisSuite()
    score = compute_volume_price_game_score(4, 30, 5)
    assert score == 48
    assert suite._label_vp(score) == "多空胶着"

    radar = suite._compute_radar({
        "models": {
            "buy_signal_count": 4,
            "sell_signal_count": 5,
            "hold_signal_count": 21,
            "total": 30,
        },
    })
    assert radar["volume_price_game"]["score"] == 48
    assert radar["volume_price_game"]["label"] == "多空胶着"


def test_quant_matrix_posture_observation_dominant_is_not_strong_bear():
    suite = StockAnalysisSuite()
    section = suite._collect_quant_matrix("688322.SH", {
        "buy_signal_count": 4, "sell_signal_count": 5, "hold_signal_count": 21,
        "total": 30, "per_model": [],
    })
    assert section["current_posture"] == "观望主导"


def test_radar_handles_all_missing():
    suite = StockAnalysisSuite()
    radar = suite._compute_radar({})  # all analyzer outputs missing
    for key in ("main_force_phase", "market_cycle", "volume_price_game", "chip_structure", "performance"):
        assert radar[key]["score"] is None
        assert "数据不足" in radar[key]["label"]


def test_chip_radar_does_not_score_local_price_volume_estimate():
    suite = StockAnalysisSuite()
    frame = pd.DataFrame({"timestamps": [pd.Timestamp("2026-12-04")]})
    radar = suite._compute_radar({
        "ohlcv": frame,
        "chip": {"details": {
            "concentration_90": 41.0,
            "profit_ratio": None,
            "price_volume_distribution_estimate": {
                "available": True,
                "as_of": "2026-12-04",
                "profit_ratio_estimate_pct": 31.7,
            },
        }},
        "chip_control": {
            "data_status": "derived_estimate",
            "cyq_data_status": "unavailable",
            "cyq_distribution": None,
        },
    })

    chip = radar["chip_structure"]
    assert chip["score"] is None
    assert chip["available"] is False
    assert chip["data_status"] == "unavailable"
    assert chip["diagnostic_status"] == "derived_estimate"
    assert "估算仅作诊断，不计入筹码评分" in chip["reason"]


def test_chip_radar_uses_fresh_same_day_supplier_snapshot():
    from analysis.stock_analysis_suite import compute_chip_structure_score

    suite = StockAnalysisSuite()
    frame = pd.DataFrame({"timestamps": [pd.Timestamp("2026-12-04")]})
    radar = suite._compute_radar({
        "ohlcv": frame,
        "chip": {"details": {"concentration_90": 99.0}},
        "chip_control": {
            "data_status": "fresh",
            "cyq_data_status": "fresh",
            "cyq_distribution": {
                "data_source": "eastmoney_stock_cyq_em",
                "as_of": "2026-12-04",
                "concentration_90_pct": 12.5,
                "profit_ratio_pct": 55.0,
            },
        },
    })

    chip = radar["chip_structure"]
    assert chip["score"] == compute_chip_structure_score(12.5, 55.0)
    assert chip["data_source"] == "eastmoney_stock_cyq_em"
    assert chip["data_as_of"] == "2026-12-04"
    assert chip["formal_score_eligible"] is False


def test_chip_radar_rejects_stale_or_wrong_day_supplier_snapshot():
    suite = StockAnalysisSuite()
    frame = pd.DataFrame({"timestamps": [pd.Timestamp("2026-12-04")]})
    radar = suite._compute_radar({
        "ohlcv": frame,
        "chip": {"details": {}},
        "chip_control": {
            "data_status": "stale",
            "cyq_data_status": "stale",
            "cyq_distribution": {
                "data_source": "eastmoney_stock_cyq_em",
                "as_of": "2026-12-03",
                "concentration_90_pct": 12.5,
                "profit_ratio_pct": 55.0,
            },
        },
    })

    assert radar["chip_structure"]["score"] is None
    assert "供应商状态 stale" in radar["chip_structure"]["reason"]


def test_capital_flow_deep_signal_shows_observation_date_and_source():
    suite = StockAnalysisSuite()
    signals = suite._build_deep_signals({
        "capital_flow": {
            "signals": ["🚨 大单大幅净流出8251万"],
            "details": {"order_analysis": {
                "data_as_of": "2026-12-04",
                "data_source": "pingan_terminal",
            }},
        },
    })

    assert signals == [{
        "text": "🚨 大单大幅净流出8251万（数据日 2026-12-04 / pingan_terminal）",
        "tone": "info",
        "tag": "资金",
        "data_as_of": "2026-12-04",
        "data_source": "pingan_terminal",
    }]


def test_capital_flow_deep_signal_marks_missing_observation_date():
    suite = StockAnalysisSuite()
    signals = suite._build_deep_signals({
        "capital_flow": {
            "signals": ["资金净流出"],
            "details": {"order_analysis": {"data_source": "pingan_terminal"}},
        },
    })

    assert "数据日期未提供，时点不可核验" in signals[0]["text"]
    assert signals[0]["data_as_of"] is None


def test_suite_caches_payload_for_ttl():
    suite = StockAnalysisSuite(ttl_seconds=60)
    calls = []

    def fake_compute(code: str):
        calls.append(code)
        return {"code": code, "value": len(calls)}

    suite._compute_full_payload = fake_compute  # type: ignore[attr-defined]
    r1 = suite.get_full_payload("000001")
    r2 = suite.get_full_payload("000001")
    assert r1 == r2 == {"code": "000001", "value": 1}
    assert calls == ["000001"]


def test_suite_recomputes_after_ttl():
    suite = StockAnalysisSuite(ttl_seconds=0.05)
    calls = []
    suite._compute_full_payload = lambda code: calls.append(code) or {"v": len(calls)}  # type: ignore[attr-defined]
    suite.get_full_payload("000001")
    time.sleep(0.1)
    suite.get_full_payload("000001")
    assert len(calls) == 2


def test_suite_shares_concurrent_computation_for_same_stock():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    suite = StockAnalysisSuite(ttl_seconds=60)
    started, release, second_entered = Event(), Event(), Event()
    calls = []

    def compute(code):
        calls.append(code)
        started.set()
        assert release.wait(5)
        return {"code": code}

    def second_request():
        second_entered.set()
        return suite.get_full_payload("600460")

    suite._compute_full_payload = compute
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(suite.get_full_payload, "600460")
        try:
            assert started.wait(5)
            second = pool.submit(second_request)
            assert second_entered.wait(5)
        finally:
            release.set()
        assert first.result(timeout=5) == second.result(timeout=5)
    assert calls == ["600460"]


def test_compute_overview_assembles_full_payload():
    suite = StockAnalysisSuite()
    fake_inputs = {
        "chip": {"details": {"main_force_control": 80, "concentration_90": 15.9, "profit_ratio": 50},
                  "signals": ["主力筹码集中"]},
        "capital_flow": {"details": {"order_analysis": {"main_net_inflow": -1e6, "retail_net_inflow": 6e5},
                                       "positive_days_5d": 4},
                          "signals": ["主力撤离"]},
        "market_regime": "sideways",
        "capital_flow_ratio": 0.42,
        "models": {"buy_signal_count": 16, "sell_signal_count": 8, "hold_signal_count": 6, "total": 30},
        "fundamental": {"pe": 4.8, "roe": 14.2, "pe_industry_rank": 10.0, "net_profit_yoy": 12.0},
        "sentiment": {"confidence_label": "中"},
        "quality": {"volume_label": "量价正常", "chip_label": "中等"},
    }
    suite._collect_inputs = lambda code: fake_inputs  # type: ignore[attr-defined]
    overview = suite.compute_overview("000001")
    assert "radar" in overview
    prob = overview["scenario_probability"]
    assert prob["bullish"] + prob["bearish"] + prob["sideways"] == 100
    assert any(s["label"] == "主力阶段" for s in overview["key_signals"])
    assert len(overview["key_signals"]) == 6
    assert isinstance(overview["deep_signals"], list)
    assert overview["radar"]["main_force_phase"]["score"] is not None


def test_key_signals_include_ma_alignment_when_ohlcv_available():
    suite = StockAnalysisSuite()
    signals = suite._build_key_signals({"ohlcv": _fake_ohlcv(80)}, {})
    tech = next(s for s in signals if s["label"] == "技术趋势")
    assert tech["value"] in ("多头排列", "空头排列", "均线交织")


def test_key_signals_detect_bullish_ma_alignment():
    suite = StockAnalysisSuite()
    close = np.arange(1.0, 81.0)
    df = pd.DataFrame({
        "timestamps": pd.date_range("2026-01-01", periods=80, freq="D"),
        "open": close, "high": close * 1.01, "low": close * 0.99,
        "close": close, "volume": np.ones(80), "amount": close,
    })
    signals = suite._build_key_signals({"ohlcv": df}, {})
    assert {"label": "技术趋势", "value": "多头排列", "tone": "info"} in signals


def test_compute_risk_control_with_atr_and_levels():
    suite = StockAnalysisSuite()
    df = _fake_ohlcv(120)
    suite._load_ohlcv = lambda code: df  # type: ignore[attr-defined]
    rc = suite.compute_risk_control("000001")
    assert rc["available"] is True
    assert rc["execution_plan"]["stop_loss"]["price"] > 0
    assert len(rc["scaled_entry"]) == 5
    assert sum(item["position_pct"] for item in rc["scaled_entry"]) == 100
    assert len(rc["tiered_take_profit"]) == 4
    assert sum(item["sell_pct"] for item in rc["tiered_take_profit"]) == 100
    assert all("price" in item for item in rc["tiered_take_profit"])
    assert isinstance(rc["deep_signals"], list)


def test_compute_risk_control_rebases_price_levels_to_realtime_quote():
    suite = StockAnalysisSuite()
    df = _fake_ohlcv(120)
    historical_close = round(float(df["close"].iloc[-1]), 2)
    suite._load_ohlcv = lambda code: df  # type: ignore[attr-defined]

    rc = suite.compute_risk_control("000001", current_price=66.66)

    assert historical_close != 66.66
    assert rc["scaled_entry"][0]["price"] == 66.66
    assert rc["tiered_take_profit"][1]["price"] == 76.66
    assert rc["tiered_take_profit"][2]["price"] == 86.66
    assert rc["tiered_take_profit"][3]["price"] == 99.99
    assert rc["execution_plan"]["stop_loss"]["price"] < 66.66
    assert rc["price_basis"] == {
        "source": "realtime_quote",
        "current_price": 66.66,
        "ohlcv_close": historical_close,
    }


def test_compute_risk_control_insufficient_data():
    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: _fake_ohlcv(30)  # < 60 bars
    rc = suite.compute_risk_control("000001")
    assert rc["available"] is False
    assert "数据不足" in rc["reason"]


import re


def _rally_ohlcv(n: int = 130) -> pd.DataFrame:
    """持续上涨创新高的暴涨股：从 ~30 一路涨到 ~200，仅有小幅回调。

    用于复现 #1（回撤反转）与 #2（创新高股上行空间被算成 0%）。
    """
    rng = np.random.default_rng(7)
    base = np.linspace(30.0, 200.0, n)
    close = base + rng.normal(0, 0.6, n)  # 叠加小幅噪声，真实回撤仅几个百分点
    return pd.DataFrame({
        "timestamps": pd.date_range("2026-01-01", periods=n, freq="D"),
        "open": close * 0.995, "high": close * 1.02,
        "low": close * 0.98, "close": close,
        "volume": rng.integers(1e6, 5e6, n).astype(float),
        "amount": close * rng.integers(1e6, 5e6, n).astype(float),
    })


def _dd_value(deep_signals, label):
    for s in deep_signals:
        if label in s.get("text", "") and "回撤" in s.get("text", ""):
            m = re.search(r"(-?\d+\.?\d*)%", s["text"])
            if m:
                return float(m.group(1))
    return None


def test_windowed_max_drawdown_not_inverted_for_rally():
    """持续创新高的暴涨股，60/120 日最大回撤应接近 0，而不是把涨幅当跌幅报成 -85%。"""
    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: _rally_ohlcv(130)  # type: ignore[attr-defined]
    rc = suite.compute_risk_control("000001")
    dd60 = _dd_value(rc["deep_signals"], "60日")
    dd120 = _dd_value(rc["deep_signals"], "120日")
    assert dd60 is not None and dd120 is not None
    # 真实回撤=峰值后的最大跌幅；单边上涨只有小回调，绝不应≈-85%
    assert dd60 > -10.0, f"60日回撤被反转: {dd60}%"
    assert dd120 > -10.0, f"120日回撤被反转: {dd120}%"


def test_expected_return_positive_at_new_high():
    """创新高股票不应因『目标=近60日高点』而显示 0% 上行空间 / 盈亏比 1:0.0。"""
    suite = StockAnalysisSuite()
    df = _rally_ohlcv(130)
    current = float(df["close"].to_numpy()[-1])
    suite._load_ohlcv = lambda code: df  # type: ignore[attr-defined]
    rc = suite.compute_risk_control("000001")
    plan = rc["execution_plan"]
    assert plan["risk_reward"]["scenario_upside_pct"] > 0.0, "新高股上行空间被算成 0%"
    ratio = float(plan["risk_reward"]["ratio"].split(":")[1])
    assert ratio > 0.0, f"盈亏比被算成 {plan['risk_reward']['ratio']}"
    # 第一止盈位应高于现价（不能等于现价）
    assert rc["tiered_take_profit"][0]["price"] > current, "第一止盈位 = 现价"


def test_main_force_label_low_score_not_distribution():
    """低分(主要由高波动→低控盘驱动)不应断言『主力撤离』(出货)，仅描述控盘弱。"""
    suite = StockAnalysisSuite()
    assert "撤离" not in suite._label_main_force(20)
    assert suite._label_main_force(20) == "主力控盘弱"
    # 其它档位语义不变
    assert suite._label_main_force(75) == "强势主导"
    assert suite._label_main_force(55) == "中等偏强"
    assert suite._label_main_force(35) == "弱势承接"


def test_chip_label_renamed_to_distribution_width():
    """『集中度』实为成本分布宽度(可>100%)，标签须改名以免被误读成『极度分散=出货』。"""
    suite = StockAnalysisSuite()
    rows = suite._build_key_signals({"chip": {"details": {"concentration_90": 104.33}}}, {})
    labels = {r["label"] for r in rows}
    assert "筹码分布宽度" in labels
    assert "筹码集中度" not in labels


def test_derived_price_volume_chip_width_is_not_presented_as_vendor_chip_data():
    suite = StockAnalysisSuite()
    rows = suite._build_key_signals({
        "chip": {"details": {
            "concentration_90": 41.01,
            "price_volume_distribution_estimate": {
                "available": True,
                "data_source": "local_qfq_ohlcv",
                "caveat": "历史成交价量衰减估算，不是当前持仓成本",
            },
        }},
    }, {})
    chip_signal = next(row for row in rows if "成本带宽度" in row["label"])
    assert chip_signal["label"] == "价量估算成本带宽度"
    assert "仅诊断，不计评分" in chip_signal["value"]
    assert chip_signal["tone"] == "warn"
    assert "不是当前持仓成本" in chip_signal["reason"]


def test_performance_section_has_prosperity_blocks():
    suite = StockAnalysisSuite()
    radar = suite._compute_radar({
        "fundamental": {
            "pe": 25.0, "roe": 16.0, "pe_industry_rank": 30.0,
            "net_profit_yoy": 40.0, "revenue_yoy": 30.0, "gross_margin": 22.0,
            "gross_margin_prev": 20.0, "industry_rank_pct": 75.0,
        },
        "sector": {"change_pct": 2.5, "moneyflow_net": 4.0e8},
    })
    perf = radar["performance"]
    assert "industry_prosperity" in perf and "business_prosperity" in perf
    assert perf["industry_prosperity"]["score"] is not None
    assert perf["business_prosperity"]["score"] is not None
    assert any(r["label"] == "营收YoY" for r in perf["business_prosperity"]["rows"])


def test_performance_prosperity_degrades_without_data():
    suite = StockAnalysisSuite()
    radar = suite._compute_radar({})   # 空 inputs
    perf = radar["performance"]
    # 既有 performance 仍降级 _missing，且不报错
    assert perf.get("data_status") in ("unavailable", None) or "score" in perf


def test_related_news_section_empty_is_unavailable(monkeypatch):
    suite = StockAnalysisSuite()
    from data_store import stock_related_news_repo
    monkeypatch.setattr(stock_related_news_repo, "latest_for_code",
                        lambda code: {"items": [], "fetched_at": None})
    sec = suite._collect_related_news("601702")
    assert sec["data_status"] == "unavailable"
    assert sec["tiers"] == {}


def test_related_news_section_groups_by_tier(monkeypatch):
    suite = StockAnalysisSuite()
    from data_store import stock_related_news_repo
    monkeypatch.setattr(stock_related_news_repo, "latest_for_code", lambda code: {
        "items": [
            {"tier": "direct", "title": "A", "url": "u1", "source": "金十",
             "published_at": "2026-06-20", "relation_reason": "命中", "sentiment": "pos"},
            {"tier": "board", "title": "B", "url": "u2", "source": "东财",
             "published_at": "2026-06-20", "relation_reason": "板块", "sentiment": None},
        ],
        "fetched_at": "2026-06-20T11:00:00",
    })
    sec = suite._collect_related_news("601702")
    assert sec["data_status"] in ("fresh", "stale")
    assert [n["title"] for n in sec["tiers"]["direct"]] == ["A"]
    assert [n["title"] for n in sec["tiers"]["board"]] == ["B"]


def test_related_news_freshness_respects_utc_offsets_and_invalid_times():
    from datetime import datetime, timezone
    from analysis.stock_analysis_suite import _related_news_freshness

    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert _related_news_freshness("2026-11-22T11:54:00+00:00", now=now)[0] == "stale"
    assert _related_news_freshness("2026-12-03T11:30:00+00:00", now=now) == ("fresh", None)
    status, reason = _related_news_freshness("not-a-timestamp", now=now)
    assert status == "stale"
    assert reason and "无法确认" in reason




from pathlib import Path

def test_collect_cached_reports_finds_latest(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "opportunity_top10_20260523_101500.md").write_text("test", encoding="utf-8")
    (reports / "batch_analysis_000001_20260523.md").write_text("test", encoding="utf-8")
    suite = StockAnalysisSuite()
    out = suite.collect_cached_reports("000001", base_dir=reports)
    assert out["opportunity"]["found"] is True
    assert out["opportunity"]["path"].endswith("opportunity_top10_20260523_101500.md")
    assert out["opportunity"]["updated_at"] is not None
    assert out["batch_analysis"]["found"] is True


def test_collect_cached_reports_no_match(tmp_path):
    suite = StockAnalysisSuite()
    out = suite.collect_cached_reports("999999", base_dir=tmp_path)
    assert out["opportunity"]["found"] is False
    assert out["opportunity"]["path"] is None
    assert out["opportunity"]["updated_at"] is None
    assert out["batch_analysis"]["found"] is False


def test_collect_cached_reports_returns_most_recent(tmp_path):
    """Multiple opportunity reports — pick the one with latest mtime."""
    import time
    reports = tmp_path / "reports"
    reports.mkdir()
    older = reports / "opportunity_top10_20260520_100000.md"
    newer = reports / "opportunity_top10_20260523_101500.md"
    older.write_text("old", encoding="utf-8")
    time.sleep(0.01)
    newer.write_text("new", encoding="utf-8")
    suite = StockAnalysisSuite()
    out = suite.collect_cached_reports("000001", base_dir=reports)
    assert out["opportunity"]["path"].endswith("opportunity_top10_20260523_101500.md")


def test_collect_inputs_pulls_from_all_analyzers(monkeypatch):
    from analysis import stock_analysis_suite as mod

    class _Chip:
        def analyze(self, code, df):
            return {"details": {"main_force_control": 70, "concentration_90": 15.9, "profit_ratio": 50},
                    "signals": ["持仓集中"]}

    class _Cap:
        def analyze(self, code, df):
            return {"details": {"order_analysis": {"main_net_inflow": -1e6, "retail_net_inflow": 6e5},
                                "positive_days_5d": 4},
                    "signals": ["主力撤离"]}

    class _Fundam:
        def __init__(self, code, minimal_api_mode=True): pass
        def get_comprehensive_data(self):
            return {
                "financial_indicators": {"pe": 4.8, "roe": "N/A"},
                "industry_comparison": {"pe_rank": 10.0},
                "financial_reports": {
                    "net_profit_yoy": 12.0,
                    "roe": 9.3,
                    "data_source": "东方财富财务报表",
                    "report_date": "2026-09-30",
                    "published_at": "2026-10-31",
                },
            }

    monkeypatch.setattr(mod, "ChipAnalyzer", _Chip)
    monkeypatch.setattr(mod, "CapitalFlowAnalyzer", _Cap)
    monkeypatch.setattr(mod, "FundamentalDataCollector", _Fundam)

    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: _fake_ohlcv(120)  # type: ignore[attr-defined]
    suite._classify_market_regime = lambda: ("sideways", 0.42)  # type: ignore[attr-defined]
    suite._run_quant_models = lambda code, df: {"buy_signal_count": 16, "sell_signal_count": 8, "hold_signal_count": 6, "total": 30}  # type: ignore[attr-defined]

    inputs = suite._collect_inputs("000001")
    assert inputs["chip"]["details"]["main_force_control"] == 70
    assert inputs["market_regime"] == "sideways"
    assert inputs["models"]["buy_signal_count"] == 16
    assert inputs["fundamental"]["pe"] == 4.8
    assert inputs["fundamental"]["roe"] == 9.3
    assert inputs["fundamental"]["roe_source"] == "东方财富财务报表"
    assert inputs["fundamental"]["report_period"] == "2026-09-30"
    assert inputs["fundamental"]["published_at"] == "2026-10-31"
    assert inputs["capital_flow"]["details"]["order_analysis"]["main_net_inflow"] == -1e6


def test_local_index_regime_fills_missing_market_cycle_without_overriding_primary(monkeypatch):
    import datetime as dt
    from analysis import sector_api, stock_analysis_suite as mod
    from webui.services import market_seasonality_service

    local = {
        "status": "available", "level": "caution", "as_of": "2026-12-08",
        "sources": ["sina", "tongdaxin_terminal"], "evidence_ids": ["idx-a", "idx-b"],
    }
    monkeypatch.setattr(market_seasonality_service, "read_local_index_regime", lambda _day: local)
    monkeypatch.setattr(sector_api, "get_sector_sentiment", lambda _code: {})

    class _Fundamental:
        def __init__(self, *args, **kwargs):
            pass

        def get_comprehensive_data(self):
            return {}

    monkeypatch.setattr(mod, "FundamentalDataCollector", _Fundamental)
    suite = StockAnalysisSuite(auto_fetch=True)
    suite._load_ohlcv = lambda _code: None
    suite._classify_market_regime = lambda _code: ("unknown", None)
    suite._market_regime_metadata = {}
    suite._expected_latest_trading_day = lambda: dt.date(2026, 12, 8)

    inputs = suite._collect_inputs("600460")
    assert inputs["local_index_regime"] == local
    fallback = suite._compute_radar(inputs)["market_cycle"]
    assert fallback["data_status"] == "partial"
    assert fallback["data_as_of"] == "2026-12-08"
    assert fallback["source"] == "sina / tongdaxin_terminal"
    assert fallback["reason_codes"] == ["index_trend_only"]

    primary_inputs = {
        "market_regime": "bull", "capital_flow_ratio": 0.8,
        "market_data_as_of": "2026-12-08", "market_data_source": "verified_primary",
        "local_index_regime": local,
    }
    primary = suite._compute_radar(primary_inputs)["market_cycle"]
    assert primary["data_source"] == "verified_primary"
    assert primary.get("data_status") != "partial"


def test_collect_inputs_passes_pb_to_fundamental(monkeypatch):
    """panel features 消费 fundamental.pb,_collect_inputs 必须透传(此前漏传)。"""
    from analysis import stock_analysis_suite as mod

    class _Fundam:
        def __init__(self, code, minimal_api_mode=True): pass
        def get_comprehensive_data(self):
            return {"financial_indicators": {"pe": 9.5, "pb": 1.3, "roe": 11.0},
                    "industry_comparison": {}, "financial_reports": {}}

    monkeypatch.setattr(mod, "FundamentalDataCollector", _Fundam)

    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: (_ for _ in ()).throw(RuntimeError("no ohlcv"))  # type: ignore[attr-defined]
    suite._classify_market_regime = lambda: ("sideways", 0.5)  # type: ignore[attr-defined]

    inputs = suite._collect_inputs("000001")
    assert inputs["fundamental"]["pb"] == 1.3


def test_fundamental_local_daily_basic_without_provenance_is_not_used(monkeypatch):
    """Online failure must not promote an unattributed legacy snapshot to current-review data."""
    from analysis import stock_analysis_suite as mod
    from data_store import daily_basic_repo

    class _Boom:
        def __init__(self, code, minimal_api_mode=True): pass
        def get_comprehensive_data(self):
            raise RuntimeError("network down")

    monkeypatch.setattr(mod, "FundamentalDataCollector", _Boom)
    monkeypatch.setattr(
        daily_basic_repo, "get_latest_fresh_for_code",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("无行级来源血缘的 daily_basic 不应被当前研判读取")
        ),
    )

    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: (_ for _ in ()).throw(RuntimeError("no ohlcv"))  # type: ignore[attr-defined]
    suite._classify_market_regime = lambda: ("sideways", 0.5)  # type: ignore[attr-defined]

    inputs = suite._collect_inputs("000001")
    assert inputs["fundamental_error"]  # 采集确实失败
    assert "pe" not in inputs.get("fundamental", {})
    assert "pb" not in inputs.get("fundamental", {})


def test_compute_full_payload_assembles_overview_and_risk(monkeypatch, tmp_path):
    """Smoke test: _compute_full_payload returns the spec §5.1 shape."""
    from analysis import stock_analysis_suite as mod

    class _Chip:
        def analyze(self, code, df):
            return {"details": {"main_force_control": 70, "concentration_90": 15.9, "profit_ratio": 50}, "signals": []}

    class _Cap:
        def analyze(self, code, df):
            return {"details": {"order_analysis": {"main_net_inflow": -1e6, "retail_net_inflow": 6e5},
                                "positive_days_5d": 4}, "signals": []}

    class _Fundam:
        def __init__(self, code, minimal_api_mode=True): pass
        def get_comprehensive_data(self):
            return {"financial_indicators": {"pe": 4.8, "roe": 14.2}, "industry_comparison": {"pe_rank": 10.0}, "financial_reports": {"net_profit_yoy": 12.0}}

    monkeypatch.setattr(mod, "ChipAnalyzer", _Chip)
    monkeypatch.setattr(mod, "CapitalFlowAnalyzer", _Cap)
    monkeypatch.setattr(mod, "FundamentalDataCollector", _Fundam)

    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: _fake_ohlcv(120)  # type: ignore[attr-defined]
    suite._classify_market_regime = lambda: ("sideways", 0.42)  # type: ignore[attr-defined]
    suite._run_quant_models = lambda code, df: {"buy_signal_count": 16, "sell_signal_count": 8, "hold_signal_count": 6, "total": 30}  # type: ignore[attr-defined]

    payload = suite._compute_full_payload("000001")
    assert "overview" in payload
    assert "risk_control" in payload
    assert "cached_reports" in payload
    assert payload["ai_interpretation"]["status"] == "disabled"
    assert payload["ai_interpretation"]["reason"] == "third_party_ai_judgment_disabled"
    assert payload["overview"]["radar"]["main_force_phase"]["score"] is not None
    assert payload["risk_control"]["available"] is True
    assert "stub_tabs" in payload
    assert "warnings" in payload


_OPTIONAL_SECTIONS = {
    "_collect_main_force_deep": "main_force_deep",
    "_collect_institutional_holdings": "institutional_holdings",
    "_collect_chip_control": "chip_control",
    "_collect_quant_matrix": "quant_matrix",
    "_collect_limit_up_patterns": "limit_up_screening",
    "_collect_related_news": "related_news",
    "_collect_outcome_markers": "outcome_markers",
    "_collect_analysis_overlay": "analysis_overlay",
}


@pytest.mark.parametrize("failing", sorted(_OPTIONAL_SECTIONS))
def test_single_section_failure_does_not_kill_whole_payload(failing):
    """任一子模块抛异常只能降级它自己，不能把整个套件(含综合总览)打没。

    实测回归：机构调研 provider 遇 Tushare NaN 抛 AttributeError，异常从
    _collect_institutional_holdings 一路冒到 get_suite，整页只剩
    {success: False, error}，用户在「综合总览」tab 上看到一条报错。
    """
    suite = StockAnalysisSuite.__new__(StockAnalysisSuite)
    suite._collect_inputs = lambda code: {}  # type: ignore[attr-defined]
    suite.compute_overview = lambda code, inputs=None: {"radar": {}}  # type: ignore[attr-defined]
    suite.compute_risk_control = lambda code: {"available": False}  # type: ignore[attr-defined]
    suite.collect_cached_reports = lambda code: {}  # type: ignore[attr-defined]
    suite._collect_panel = lambda code, inputs, sections: {"personas": []}  # type: ignore[attr-defined]
    for name in _OPTIONAL_SECTIONS:
        setattr(suite, name, (lambda *a, **kw: {"data_status": "stale"}))

    def _boom(*a, **kw):
        raise AttributeError("'float' object has no attribute 'replace'")

    setattr(suite, failing, _boom)

    payload = suite._compute_full_payload("300684")

    # 综合总览仍在
    assert payload["overview"] == {"radar": {}}
    # 失败的那块降级成不可用，并在 warnings 里留痕
    section_key = _OPTIONAL_SECTIONS[failing]
    assert payload[section_key].get("data_status") == "unavailable"
    assert any(section_key in w for w in payload["warnings"])


def test_build_llm_payload_contains_required_sections():
    suite = StockAnalysisSuite()
    suite_data = {
        "overview": {
            "radar": {
                "main_force_phase": {"score": 62, "label": "中等偏强"},
                "market_cycle":     {"score": 35, "label": "震荡期"},
                "volume_price_game":{"score": 53, "label": "多空胶着"},
                "chip_structure":   {"score": 28, "label": "结构偏差"},
                "performance":      {"score": 71, "label": "估值修复"},
            },
            "key_signals": [{"label": "大盘周期", "value": "震荡期"}],
            "deep_signals": [{"text": "主力撤离", "tag": "资金"}],
            "scenario_probability": {"bullish": 34, "bearish": 32, "sideways": 34},
        },
        "risk_control": {"available": True, "execution_plan": {"stop_loss": {"price": 10.43, "drop_pct": 2.3}}},
    }
    payload = suite.build_llm_payload("000001", "平安银行", suite_data)
    text = payload["prompt"]
    for keyword in ["核心定性", "价值与安全边际", "主力博弈", "多因子量化", "情绪周期", "预期差", "操盘建议"]:
        assert keyword in text, f"prompt missing section: {keyword}"
    assert "平安银行" in text and "000001" in text
    assert payload["model_full_key"] is None


def test_build_llm_payload_includes_fresh_deep_sections():
    """spec §4.3.4: 控盘度 / 量化矩阵等 fresh 字段应进入 prompt。"""
    suite = StockAnalysisSuite()
    suite_data = {
        "overview": {"radar": {}, "key_signals": [], "deep_signals": [],
                     "scenario_probability": {}},
        "risk_control": {},
        "chip_control": {"data_status": "fresh", "control_degree": 78,
                         "control_label": "高控", "concentration_90": 11.5},
        "quant_matrix": {"data_status": "fresh", "current_posture": "震荡偏多",
                         "multi_period_resonance": {"bull": 18, "bear": 6, "neutral": 6}},
    }
    text = suite.build_llm_payload("000001", "平安银行", suite_data)["prompt"]
    assert "高控" in text and "78" in text
    assert "震荡偏多" in text


def test_build_llm_payload_skips_unavailable_sections():
    """spec §4.3.4: unavailable 字段不得进入 prompt（避免 LLM 编造）。"""
    suite = StockAnalysisSuite()
    suite_data = {
        "overview": {"radar": {}, "key_signals": [], "deep_signals": [],
                     "scenario_probability": {}},
        "risk_control": {},
        "chip_control": {"data_status": "unavailable", "reason": "no data"},
        "quant_matrix": {"data_status": "unavailable", "reason": "no data"},
    }
    text = suite.build_llm_payload("000001", "平安银行", suite_data)["prompt"]
    # 降级数据不应把占位/原因塞进 prompt
    assert "no data" not in text
    assert "震荡偏多" not in text


def test_llm_interpret_stock_markdown_returns_raw_text(monkeypatch):
    from analysis.llm_service import LLMAnalyzer
    analyzer = LLMAnalyzer()

    captured = {}

    def fake_call(prompt, model_cfg, max_tokens=3000):
        captured["prompt"] = prompt
        return True, "## 1. 核心定性\n平安银行...\n## 2. 价值与安全边际\n...", {"total_tokens": 3651}

    monkeypatch.setattr(analyzer, "_call_provider_raw", fake_call)
    ok, markdown, tokens = analyzer.interpret_stock_markdown(
        {"prompt": "TEST_PROMPT"}, model_full_key=None,
    )
    assert ok is True
    assert markdown.startswith("## 1. 核心定性")
    assert tokens == 3651
    assert captured["prompt"] == "TEST_PROMPT"


def test_llm_interpret_stock_markdown_empty_prompt():
    from analysis.llm_service import LLMAnalyzer
    analyzer = LLMAnalyzer()
    ok, msg, tokens = analyzer.interpret_stock_markdown({"prompt": ""}, model_full_key=None)
    assert ok is False
    assert tokens is None
    assert "prompt" in msg.lower() or msg


def test_trigger_ai_interpretation_is_disabled_before_llm_or_file_write(tmp_path, monkeypatch):
    suite = StockAnalysisSuite(reports_root=tmp_path)
    calls = []
    monkeypatch.setattr("analysis.stock_analysis_suite.LLMAnalyzer", lambda: calls.append("constructed"))

    out = suite.trigger_ai_interpretation("000001", name="平安银行")
    assert out["success"] is False
    assert out["status"] == "disabled"
    assert out["reason"] == "third_party_ai_judgment_disabled"
    assert calls == []
    assert list(tmp_path.iterdir()) == []


def test_trigger_ai_interpretation_failure_path_is_also_disabled(tmp_path, monkeypatch):
    suite = StockAnalysisSuite(reports_root=tmp_path)
    calls = []
    monkeypatch.setattr("analysis.stock_analysis_suite.LLMAnalyzer", lambda: calls.append("constructed"))

    out = suite.trigger_ai_interpretation("000001", name="平安银行")
    assert out["success"] is False
    assert out["status"] == "disabled"
    assert out["reason"] == "third_party_ai_judgment_disabled"
    assert calls == []
    assert list(tmp_path.iterdir()) == []


def test_trigger_ai_interpretation_force_refresh_cannot_read_or_rewrite_ai_cache(tmp_path, monkeypatch):
    suite = StockAnalysisSuite(reports_root=tmp_path)
    calls = []

    def fake_compute(code):
        calls.append(code)
        return {"overview": {}, "risk_control": {}}

    suite._compute_full_payload = fake_compute  # type: ignore[attr-defined]

    llm_calls = []
    monkeypatch.setattr("analysis.stock_analysis_suite.LLMAnalyzer", lambda: llm_calls.append("constructed"))

    out = suite.trigger_ai_interpretation("000001", name="x", force_refresh=True)
    assert out["status"] == "disabled"
    assert out["reason"] == "third_party_ai_judgment_disabled"
    assert calls == []
    assert llm_calls == []


# --- M1 扩展测试 ---


def test_payload_has_four_new_top_level_keys():
    """payload 必含 main_force_deep / institutional_holdings / chip_control / quant_matrix，
    且骨架阶段 data_status 均为 unavailable。"""
    from analysis.institutional.base import ProviderResult

    class _Stub:
        def get(self, ts_code, **kw):
            return ProviderResult.unavailable(reason="stub")

    suite = StockAnalysisSuite(
        institutional_providers={
            "lhb": _Stub(), "hsgt": _Stub(), "holders": _Stub(),
            "survey": _Stub(), "fund": _Stub(), "cyq": _Stub(),
        },
    )
    # Bypass real data loading
    suite._compute_full_payload_inner = suite._compute_full_payload
    def _mock_compute(code):
        # Call the real method but stub _collect_inputs
        return suite._build_payload_with_institutional(code)
    suite._compute_full_payload = _mock_compute

    payload = suite._build_payload_with_institutional("000001")

    for key in ("main_force_deep", "institutional_holdings",
                "chip_control", "quant_matrix"):
        assert key in payload, f"missing top-level key: {key}"
        assert payload[key]["data_status"] == "unavailable"
        assert "last_updated" in payload[key]
        assert "reason" in payload[key]


def test_overview_radar_has_two_new_axes():
    from analysis.institutional.base import ProviderResult

    class _Stub:
        def get(self, ts_code, **kw):
            return ProviderResult.unavailable(reason="stub")

    suite = StockAnalysisSuite(
        institutional_providers={
            "lhb": _Stub(), "hsgt": _Stub(), "holders": _Stub(),
            "survey": _Stub(), "fund": _Stub(), "cyq": _Stub(),
        },
    )
    radar = suite._compute_radar({})
    assert "control_degree" in radar
    assert "quant_activity" in radar
    assert radar["control_degree"]["score"] == 0
    assert radar["quant_activity"]["score"] == 0


def test_radar_control_degree_uses_chip_main_force_control():
    """有 chip 数据时，radar.control_degree.score = ChipAnalyzer 的 main_force_control
    （spec §0.1: 控盘度已计算但此前被硬编码为 0，本次接线）。"""
    suite = StockAnalysisSuite()
    inputs = {
        "chip": {"details": {"main_force_control": 78, "concentration_90": 12.0,
                              "profit_ratio": 50}, "signals": []},
    }
    radar = suite._compute_radar(inputs)
    assert radar["control_degree"]["score"] == 78
    assert radar["control_degree"]["label"] != "未知"


def test_collect_chip_control_passes_through_chip_metrics():
    """传入 chip details 时，chip_control 应透传控盘度与集中度，data_status=fresh，
    并给出 control_label（低控/中控/高控）。"""
    suite = StockAnalysisSuite()
    chip = {"details": {"main_force_control": 75, "concentration_90": 11.5,
                        "profit_ratio": 50}, "signals": []}
    section = suite._collect_chip_control("000001", chip=chip)
    assert section["data_status"] == "fresh"
    assert section["control_degree"] == 75
    assert section["concentration_90"] == 11.5
    assert section["control_label"] == "高控"


def test_collect_chip_control_prefers_supplier_snapshot_over_local_estimate():
    """真实供应商快照可用时，不能被本地价量估算的早退分支挡住。"""
    from analysis.institutional.base import ProviderResult

    class _CyqProvider:
        def __init__(self):
            self.calls = []

        def get(self, ts_code, allow_fetch=True):
            self.calls.append((ts_code, allow_fetch))
            return ProviderResult(
                data={
                    "data_source": "eastmoney_stock_cyq_em",
                    "as_of": "2026-12-04",
                    "retrieved_at": "2026-12-04T18:00:00+08:00",
                    "concentration_90_pct": 12.5,
                    "concentration_70_pct": 7.5,
                },
                data_status="fresh",
                last_updated="2026-12-04",
            )

    provider = _CyqProvider()
    suite = StockAnalysisSuite(institutional_providers={"cyq": provider}, auto_fetch=False)
    chip = {"details": {
        "main_force_control": None,
        "concentration_90": 14.0,
        "price_volume_distribution_estimate": {
            "available": True,
            "as_of": "2026-12-04",
            "data_source": "local_qfq_ohlcv",
            "profit_ratio_estimate_pct": 55.0,
            "cost_90_low_estimate": 8.0,
            "cost_90_high_estimate": 12.0,
            "average_traded_price_estimate": 10.0,
        },
    }}

    section = suite._collect_chip_control("600460.SH", chip=chip)

    assert provider.calls == [("600460.SH", False)]
    assert section["data_status"] == "fresh"
    assert section["cyq_distribution"]["data_source"] == "eastmoney_stock_cyq_em"
    assert section["concentration_70"] == 7.5
    assert section["control_degree"] is None


def test_collect_chip_control_unavailable_without_chip():
    """无 chip 数据（如 cyq provider 也无）时仍降级为 unavailable，向后兼容。"""
    suite = StockAnalysisSuite()
    section = suite._collect_chip_control("000001", chip=None)
    assert section["data_status"] == "unavailable"
    assert section["control_degree"] is None


def test_collect_chip_control_does_not_retry_failed_provider():
    """缺少估算卡片时复用首次 provider 结果，不能对限流源重复请求。"""
    from analysis.institutional.base import ProviderResult

    class _UnavailableCyqProvider:
        def __init__(self):
            self.calls = []

        def get(self, ts_code, allow_fetch=True):
            self.calls.append((ts_code, allow_fetch))
            return ProviderResult.unavailable(reason="上游限流")

    provider = _UnavailableCyqProvider()
    suite = StockAnalysisSuite(institutional_providers={"cyq": provider}, auto_fetch=True)
    section = suite._collect_chip_control(
        "600460.SH",
        chip={"details": {"main_force_control": None,
                           "price_volume_distribution_estimate": {"available": False}}},
    )

    assert provider.calls == [("600460.SH", True)]
    assert section["data_status"] == "unavailable"
    assert section["reason"] == "上游限流"


def test_collect_quant_matrix_from_local_models():
    """30 模型投票本地已算，quant_matrix 应据此产出 signals_matrix（日线列）+
    多周期共振计数 + 当前态势，data_status=fresh。多周期热力/30日命中率留 M4。"""
    suite = StockAnalysisSuite()
    models = {
        "buy_signal_count": 18, "sell_signal_count": 6, "hold_signal_count": 6,
        "total": 30,
        "per_model": [
            {"model": "macd_axis_golden_cross", "signal": 1},
            {"model": "atr_momentum", "signal": -1},
            {"model": "turtle_trading_system", "signal": 0},
        ],
    }
    section = suite._collect_quant_matrix("000001.SZ", models=models)
    assert section["data_status"] == "fresh"
    # 信号矩阵：逐模型条目（日线周期）
    assert isinstance(section["signals_matrix"], list)
    assert len(section["signals_matrix"]) == 3
    assert {"model", "period", "signal"} <= set(section["signals_matrix"][0].keys())
    # 多周期共振计数
    assert section["multi_period_resonance"] == {"bull": 18, "bear": 6, "neutral": 6}
    # 当前态势：18/30 买入 → 偏多
    assert section["current_posture"] in (
        "强势多头", "震荡偏多", "震荡", "震荡偏空", "强势空头")
    # M4 留空但 key 存在
    assert "hit_rate_30d" in section


def test_collect_quant_matrix_unavailable_without_models():
    """无本地模型结果（如 OHLCV 加载失败）时降级 unavailable。"""
    suite = StockAnalysisSuite()
    section = suite._collect_quant_matrix("000001.SZ", models=None)
    assert section["data_status"] == "unavailable"


def test_quant_matrix_posture_strong_bull():
    """买入占比高 → 强势多头。"""
    suite = StockAnalysisSuite()
    models = {"buy_signal_count": 26, "sell_signal_count": 2,
              "hold_signal_count": 2, "total": 30, "per_model": []}
    section = suite._collect_quant_matrix("000001.SZ", models=models)
    assert section["current_posture"] == "强势多头"



# --- Phase 1 panel 集成测试 ---


def test_compute_full_payload_includes_panel(monkeypatch):
    """payload 必含 panel 顶层 key，且 51 人 / 16 指标 / 7 流派齐全；既有 key 不丢。"""
    from analysis import stock_analysis_suite as mod

    class _Chip:
        def analyze(self, code, df):
            return {"details": {"main_force_control": 72, "concentration_90": 15.9,
                                "profit_ratio": 50}, "signals": []}

    class _Cap:
        def analyze(self, code, df):
            return {"details": {"order_analysis": {"main_net_inflow": 1.2e8,
                    "super_large_net": 8e7, "retail_net_inflow": -3e7},
                    "positive_days_5d": 3}, "signals": []}

    class _Fundam:
        def __init__(self, code, minimal_api_mode=True): pass
        def get_comprehensive_data(self):
            return {"financial_indicators": {"pe": 18.0, "roe": 22.0},
                    "industry_comparison": {"pe_rank": 28.0},
                    "financial_reports": {"net_profit_yoy": 35.0}}

    monkeypatch.setattr(mod, "ChipAnalyzer", _Chip)
    monkeypatch.setattr(mod, "CapitalFlowAnalyzer", _Cap)
    monkeypatch.setattr(mod, "FundamentalDataCollector", _Fundam)

    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: _fake_ohlcv(120)  # type: ignore[attr-defined]
    suite._classify_market_regime = lambda: ("bull", 0.6)  # type: ignore[attr-defined]
    suite._run_quant_models = lambda code, df: {"buy_signal_count": 18, "sell_signal_count": 6, "hold_signal_count": 6, "total": 30, "per_model": []}  # type: ignore[attr-defined]

    payload = suite._compute_full_payload("000001")
    # 既有 key 不丢（向后兼容）
    for key in ("overview", "risk_control", "main_force_deep", "quant_matrix"):
        assert key in payload
    # 新 panel key
    assert "panel" in payload
    panel = payload["panel"]
    assert len(panel["analysts"]) == 60
    assert len(panel["indicators"]) == 16
    assert len(panel["schools"]) == 7
    consensus = panel["consensus"]
    assert consensus["data_insufficient"] > 0
    assert sum(consensus[key] for key in ("bull", "neutral", "bear", "data_insufficient")) == 60


def test_collect_panel_degrades_on_failure(monkeypatch):
    """build_panel 抛异常时，panel 降级 unavailable 且不影响 payload 其它部分。"""
    suite = StockAnalysisSuite()
    import analysis.panel as panel_mod
    monkeypatch.setattr(panel_mod, "build_panel",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    section = suite._collect_panel("000001", {}, {})
    assert section["data_status"] == "unavailable"
    assert section["analysts"] == []


# --- P0-A: analysis_overlay 集成 ---


def test_payload_includes_analysis_overlay_key_backward_compatible(monkeypatch):
    """payload 必含 analysis_overlay 顶层 key（默认未生成→unavailable/reviewed=False），既有 key 不丢。"""
    from analysis import stock_analysis_suite as mod
    from data_store import kv_repo

    monkeypatch.setattr(kv_repo, "get", lambda ns, key: None)  # kv 空

    class _Chip:
        def analyze(self, code, df):
            return {"details": {"main_force_control": 70, "concentration_90": 15.9, "profit_ratio": 50}, "signals": []}

    class _Cap:
        def analyze(self, code, df):
            return {"details": {"order_analysis": {"main_net_inflow": -1e6, "retail_net_inflow": 6e5},
                                "positive_days_5d": 4}, "signals": []}

    class _Fundam:
        def __init__(self, code, minimal_api_mode=True): pass
        def get_comprehensive_data(self):
            return {"financial_indicators": {"pe": 4.8, "roe": 14.2}, "industry_comparison": {"pe_rank": 10.0}, "financial_reports": {"net_profit_yoy": 12.0}}

    monkeypatch.setattr(mod, "ChipAnalyzer", _Chip)
    monkeypatch.setattr(mod, "CapitalFlowAnalyzer", _Cap)
    monkeypatch.setattr(mod, "FundamentalDataCollector", _Fundam)

    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: _fake_ohlcv(120)  # type: ignore[attr-defined]
    payload = suite._compute_full_payload("000001")

    for key in ("overview", "risk_control", "panel", "ai_interpretation"):
        assert key in payload  # 向后兼容
    ov = payload["analysis_overlay"]
    assert ov["data_status"] == "unavailable"
    assert ov["reviewed"] is False


def test_collect_analysis_overlay_excludes_persisted_third_party_judgment(monkeypatch):
    from data_store import kv_repo

    monkeypatch.setattr(kv_repo, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("historical AI cache read")))

    suite = StockAnalysisSuite()
    ov = suite._collect_analysis_overlay("000001")
    assert ov["reviewed"] is False
    assert ov["data_status"] == "unavailable"
    assert ov["reason"].startswith("third_party_ai_judgment_disabled")


def test_trigger_panel_overlay_is_disabled_before_llm_and_cache_write(monkeypatch):
    from analysis.stock_analysis_suite import StockAnalysisSuite
    from data_store import kv_repo

    saved = []
    calls = []
    monkeypatch.setattr(kv_repo, "set_", lambda *a, **k: saved.append((a, k)))
    suite = StockAnalysisSuite.__new__(StockAnalysisSuite)
    suite.get_full_payload = lambda code: (_ for _ in ()).throw(AssertionError("data fetch before AI block"))

    result = suite.trigger_panel_overlay("000001", tier="deep", llm_caller=lambda prompt: calls.append(prompt))
    assert result["success"] is False
    assert result["overlay"]["reason"] == "third_party_ai_judgment_disabled"
    assert result["merged_panel"] == {}
    assert calls == []
    assert saved == []


def test_trigger_panel_overlay_blocked_does_not_persist_external_judgment(monkeypatch):
    from analysis.stock_analysis_suite import StockAnalysisSuite
    from data_store import kv_repo

    saved = []
    calls = []
    monkeypatch.setattr(kv_repo, "set_", lambda *a, **k: saved.append((a, k)))
    suite = StockAnalysisSuite.__new__(StockAnalysisSuite)
    suite.get_full_payload = lambda code: (_ for _ in ()).throw(AssertionError("data fetch before AI block"))

    result = suite.trigger_panel_overlay("000001", tier="deep", llm_caller=lambda prompt: calls.append(prompt))
    assert result["success"] is False
    assert result["overlay"]["reviewed"] is False
    assert result["overlay"]["reason"] == "third_party_ai_judgment_disabled"
    assert calls == []
    assert saved == []


def test_trigger_panel_overlay_lite_returns_unavailable(monkeypatch):
    from data_store import kv_repo
    monkeypatch.setattr(kv_repo, "set_", lambda *a, **k: None)
    monkeypatch.setattr(kv_repo, "get", lambda ns, key: None)

    from analysis import stock_analysis_suite as mod

    class _Chip:
        def analyze(self, code, df):
            return {"details": {"main_force_control": 70, "concentration_90": 15.9, "profit_ratio": 50}, "signals": []}

    class _Cap:
        def analyze(self, code, df):
            return {"details": {"order_analysis": {"main_net_inflow": -1e6, "retail_net_inflow": 6e5},
                                "positive_days_5d": 4}, "signals": []}

    class _Fundam:
        def __init__(self, code, minimal_api_mode=True): pass
        def get_comprehensive_data(self):
            return {"financial_indicators": {"pe": 4.8, "roe": 14.2}, "industry_comparison": {"pe_rank": 10.0}, "financial_reports": {"net_profit_yoy": 12.0}}

    monkeypatch.setattr(mod, "ChipAnalyzer", _Chip)
    monkeypatch.setattr(mod, "CapitalFlowAnalyzer", _Cap)
    monkeypatch.setattr(mod, "FundamentalDataCollector", _Fundam)

    suite = StockAnalysisSuite()
    suite._load_ohlcv = lambda code: _fake_ohlcv(120)  # type: ignore[attr-defined]
    called = []
    result = suite.trigger_panel_overlay("000001", tier="lite",
                                         llm_caller=lambda p: called.append(p) or (True, "{}"))
    assert called == []                                     # lite 不调 LLM
    assert result["success"] is False
    assert result["overlay"]["reviewed"] is False


# --- E4: 基本面假阴性修复（'N/A' 字符串毒丸 → 业绩维度被吞成「数据不足」）---


def test_performance_survives_na_roe_string():
    """真实采集器对 roe 返回 'N/A' 字符串；旧逻辑在 compute_performance_score
    里 `'N/A' >= 15` 抛 TypeError 被 except 吞成 _missing「数据不足」（E4 假阴性）。
    修复：消费侧把 'N/A'/非数值强制为 None，有真实净利同比时业绩维度应正常评分。"""
    suite = StockAnalysisSuite()
    inputs = {
        "fundamental": {
            "pe": 4.8,
            "roe": "N/A",            # 字符串毒丸（采集器历史默认值）
            "pe_industry_rank": None,
            "net_profit_yoy": 12.0,  # 真实净利同比 → 应可评分
        }
    }
    radar = suite._compute_radar(inputs)
    perf = radar["performance"]
    assert perf["score"] is None
    assert perf["partial_score"] is not None
    assert perf["input_coverage"]["available"] == 1


def test_performance_still_missing_when_all_na():
    """三项全为 'N/A'/None（确无基本面）时仍须「数据不足」，不得凭空造分（防过度纠正）。"""
    suite = StockAnalysisSuite()
    inputs = {"fundamental": {"pe": "N/A", "roe": "N/A",
                              "pe_industry_rank": "N/A", "net_profit_yoy": "N/A"}}
    radar = suite._compute_radar(inputs)
    assert radar["performance"]["score"] is None
    assert "数据不足" in radar["performance"]["label"]



def test_compute_risk_control_does_not_turn_missing_atr_into_zero_stop(monkeypatch):
    from analysis import stock_analysis_suite as module

    suite = StockAnalysisSuite()
    df = _fake_ohlcv(120)
    suite._load_ohlcv = lambda code: df  # type: ignore[attr-defined]
    monkeypatch.setattr(module.TechnicalAnalysis, 'calculate_atr',
                        lambda *args, **kwargs: pd.Series([np.nan] * len(df)))
    result = suite.compute_risk_control('600460')
    assert result['available'] is False
    assert 'ATR(20)' in result['reason']


def test_local_key_indicators_fill_fundamentals_with_pit_provenance(monkeypatch):
    import json
    import sqlite3
    from contextlib import contextmanager

    from analysis import stock_analysis_suite as module
    from data_store import connection

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE financial_statement (code TEXT, statement_type TEXT, report_date TEXT, "
        "source TEXT, items_json TEXT, created_at TEXT)"
    )
    conn.execute(
        "INSERT INTO financial_statement VALUES(?,?,?,?,?,?)",
        (
            "600460", "key_indicators", "2026-09-30", "eastmoney_f10_zyzb",
            json.dumps({
                "roe": 4.38, "revenue_yoy": 12.61, "net_profit_yoy": 52.91,
                "published_at": "2026-10-31", "received_at": "2026-12-04T22:08:34+00:00",
                "source_url": "https://data.eastmoney.com/bbsj/600460.html",
            }),
            "2026-12-04T20:15:55+00:00",
        ),
    )

    from data_store.sqlite_atomic import execute_statements
    from data_store.schema import _MIGRATIONS
    from data_store.financial_report_pit_repo import append_financial_observation
    execute_statements(conn, next(sql for version, sql in _MIGRATIONS if version == 51))
    digest = append_financial_observation(conn, code="600460", statement_type="key_indicators",
        report_date="2026-09-30", source="eastmoney_f10_zyzb", contract_version="fixture-v1",
        source_url="https://data.eastmoney.com/bbsj/600460.html",
        published_at="2026-10-31T10:00:00+08:00", received_at="2026-12-04T22:08:34+00:00",
        payload={"roe": 4.38, "revenue_yoy": 12.61, "net_profit_yoy": 52.91})
    @contextmanager
    def _readonly_conn():
        yield conn

    monkeypatch.setattr(connection, "readonly_conn", _readonly_conn)
    out = {"fundamental": {"pe": 54.01, "pb": 3.11}}
    module.StockAnalysisSuite._augment_fundamental_from_local(
        "600460", out, as_of_date="2026-12-04", received_at_cutoff="2026-12-05T08:00:00+08:00",
    )

    fundamental = out["fundamental"]
    assert fundamental["roe"] == 4.38
    assert fundamental["revenue_yoy"] == 12.61
    assert fundamental["net_profit_yoy"] == 52.91
    assert fundamental["report_period"] == "2026-09-30"
    assert fundamental["field_provenance"]["net_profit_yoy"]["source"] == "eastmoney_f10_zyzb"
    assert fundamental["field_provenance"]["net_profit_yoy"]["evidence_id"] == f"financial_report_observation:{digest}"
    assert fundamental["evidence_ids"] == [f"financial_report_observation:{digest}"]
    assert fundamental["source_ids"] == ["eastmoney_f10_zyzb"]
    assert "pe_industry_rank" not in fundamental


def test_local_key_indicators_reject_publication_after_review_cutoff(monkeypatch):
    import json
    import sqlite3
    from contextlib import contextmanager

    from analysis import stock_analysis_suite as module
    from data_store import connection

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE financial_statement (code TEXT, statement_type TEXT, report_date TEXT, "
        "source TEXT, items_json TEXT, created_at TEXT)"
    )
    conn.execute(
        "INSERT INTO financial_statement VALUES(?,?,?,?,?,?)",
        (
            "600460", "key_indicators", "2026-09-30", "eastmoney_f10_zyzb",
            json.dumps({
                "roe": 4.38, "published_at": "2026-12-05",
                "source_url": "https://data.eastmoney.com/bbsj/600460.html",
            }),
            "2026-12-05T00:00:00+00:00",
        ),
    )

    @contextmanager
    def _readonly_conn():
        yield conn

    monkeypatch.setattr(connection, "readonly_conn", _readonly_conn)
    out = {"fundamental": {"pe": 54.01, "pb": 3.11}}
    module.StockAnalysisSuite._augment_fundamental_from_local(
        "600460", out, as_of_date="2026-12-04",
    )

    assert out["fundamental"].get("roe") is None
    assert "field_provenance" not in out["fundamental"]
