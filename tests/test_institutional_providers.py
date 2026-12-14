"""6 个 provider 骨架的接口与降级行为。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from data_store.schema import migrate


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = tmp_path / "kronos_test.sqlite"
    c = sqlite3.connect(str(path), isolation_level=None)
    migrate(c)
    _getter = lambda: c  # noqa: E731
    from data_store import connection
    monkeypatch.setattr(connection, "get_conn", _getter)
    # Patch the already-imported get_conn in each repo module
    from data_store import dragon_tiger_repo, hsgt_repo, holders_repo, survey_repo, fund_hold_repo, sentiment_repo
    monkeypatch.setattr(dragon_tiger_repo, "get_conn", _getter)
    monkeypatch.setattr(hsgt_repo, "get_conn", _getter)
    monkeypatch.setattr(holders_repo, "get_conn", _getter)
    monkeypatch.setattr(survey_repo, "get_conn", _getter)
    monkeypatch.setattr(fund_hold_repo, "get_conn", _getter)
    monkeypatch.setattr(sentiment_repo, "get_conn", _getter)
    # Adapter contract tests inject deterministic payloads. Keep source-rights
    # decisions isolated from host runtime settings; dedicated rights tests
    # override these no-op gates explicitly.
    from analysis.institutional import (
        cyq_provider, fund_holdings_provider, holders_provider,
        hsgt_provider, lhb_provider, survey_provider,
    )
    for provider_module in (
        cyq_provider, fund_holdings_provider, holders_provider,
        hsgt_provider, lhb_provider, survey_provider,
    ):
        if hasattr(provider_module, "require_source_rights"):
            monkeypatch.setattr(provider_module, "require_source_rights", lambda *_a, **_k: None)
    # 默认隔离 Tushare 回退源：这些 provider 单测验证「akshare 失败 → 降级」契约，
    # 不应依赖在线 Tushare token。需要验证 Tushare 路径的测试自行 monkeypatch get_pro
    # 注入假客户端（覆盖此处的 None）。
    from data_store import tushare_client
    monkeypatch.setattr(tushare_client, "get_pro", lambda: None)
    yield c
    c.close()


def test_lhb_provider_unavailable_when_db_empty(conn):
    from analysis.institutional.lhb_provider import LhbProvider
    p = LhbProvider(
        seat_registry=_stub_registry(),
        akshare_adapter=_NullAdapter(),
    )
    res = p.get("000001.SZ")
    assert res.data_status == "unavailable"
    assert res.data is None


def test_lhb_provider_returns_stale_from_db(conn):
    from data_store import dragon_tiger_repo
    dragon_tiger_repo.upsert_rows([{
        "ts_code": "000001.SZ", "trade_date": "2026-05-27",
        "inst_name": "华泰证券股份有限公司总部", "side": "buy",
        "net_amount": 1e8, "buy_amount": 1.2e8, "sell_amount": 2e7,
        "is_quant": 1, "quant_confidence": "high", "reason": "测试",
    }])

    from analysis.institutional.lhb_provider import LhbProvider
    p = LhbProvider(seat_registry=_stub_registry(), akshare_adapter=_NullAdapter())
    res = p.get("000001.SZ", days=90)
    assert res.data_status == "stale"
    assert res.data is not None
    assert res.data["quant_seat_appearances"] == 1


def test_hsgt_provider_skeleton(conn):
    from analysis.institutional.hsgt_provider import HsgtProvider
    p = HsgtProvider(akshare_adapter=_NullAdapter())
    res = p.get("000001.SZ")
    assert res.data_status == "unavailable"


def test_holders_provider_skeleton(conn):
    from analysis.institutional.holders_provider import HoldersProvider
    p = HoldersProvider(akshare_adapter=_NullAdapter())
    res = p.get("000001.SZ")
    assert res.data_status == "unavailable"


def test_holders_provider_fills_nan_holder_rank(conn):
    """回归：上游 top10_float 源的 `编号` 列存在但含 NaN 时，
    不应触发 `NOT NULL constraint failed: top10_floatholders.holder_rank`。

    复现路径：stock_main_stock_holder 等 fallback 源会返回带 `编号` 列但部分行为空，
    旧逻辑只在整列缺失时补号，NaN 行直落 upsert → NULL → 崩 综合分析。
    """
    from analysis.institutional.holders_provider import HoldersProvider

    class _Top10NaNRankAdapter:
        def fetch(self, key, *a, **kw):
            if key == "top10_float":
                return pd.DataFrame({
                    "截止日期": ["2026-03-31", "2026-03-31", "2026-03-31"],
                    "编号": [1, None, 3],          # 第二行缺编号
                    "股东名称": ["股东甲", "股东乙", "股东丙"],
                    "持股数量": [1e8, 8e7, 5e7],
                    "占流通股比例": [6.2, 5.0, 3.1],
                    "股本性质": ["流通A股", "流通A股", "流通A股"],
                })
            from data_store.akshare_adapter import AkshareUnavailable
            raise AkshareUnavailable("no gdhs in this test")

    p = HoldersProvider(akshare_adapter=_Top10NaNRankAdapter())
    res = p.get("000001.SZ")  # 旧逻辑在此抛 sqlite3.IntegrityError

    assert res.data_status == "stale"
    rows = res.data["top10_floatholders"]["rows"]
    assert len(rows) == 3
    assert all(r["holder_rank"] is not None for r in rows)
    assert sorted(r["holder_rank"] for r in rows) == [1, 2, 3]


def test_hsgt_missing_provider_fields_stay_null(conn):
    from analysis.institutional.hsgt_provider import HsgtProvider
    from data_store import hsgt_repo

    class _PartialHsgtAdapter:
        def fetch(self, key, *a, **kw):
            return pd.DataFrame({"持股日期": ["2026-12-04"], "持股数量": [None]})

    result = HsgtProvider(_PartialHsgtAdapter()).get("600460.SH")
    stored = hsgt_repo.get_by_code("600460.SH").iloc[0]
    assert pd.isna(stored["hold_vol"])
    assert pd.isna(stored["hold_ratio"])
    assert pd.isna(stored["market_cap"])
    assert result.data["latest"]["hold_vol"] is None
    assert result.data["latest"]["hold_ratio"] is None
    assert result.data["delta_30d_pct"] is None
    assert "缺少有效持股占比" in result.reason
    assert "本地可用的北向个股持股记录最新日期为 2026-12-04" in result.reason


def test_holders_missing_numeric_fields_stay_null(conn):
    from analysis.institutional.holders_provider import HoldersProvider
    from data_store import holders_repo

    class _PartialTop10Adapter:
        def fetch(self, key, *a, **kw):
            if key == "top10_float":
                return pd.DataFrame({
                    "截止日期": ["2026-09-30"], "编号": [1], "股东名称": ["股东甲"]
                })
            from data_store.akshare_adapter import AkshareUnavailable
            raise AkshareUnavailable("no holder number in this test")

    result = HoldersProvider(_PartialTop10Adapter()).get("600460.SH")
    stored = holders_repo.latest_top10("600460.SH").iloc[0]
    assert pd.isna(stored["hold_amount"])
    assert pd.isna(stored["hold_ratio"])
    assert pd.isna(stored["change_amount"])
    assert result.data["top10_floatholders"]["concentration"] is None
    assert result.data["top10_floatholders"]["ratio_rows_available"] == 0
    assert result.data["top10_floatholders"]["ratio_rows_total"] == 1
    assert "记录 1/10 行" in result.reason
    assert "未计算合计比例" in result.reason
    assert "最新报告期 2026-09-30" in result.reason


def test_holders_repo_reads_newest_complete_report_across_code_aliases(conn):
    from data_store import holders_repo

    legacy = [{
        "ts_code": "600460", "end_date": "2026-06-30", "holder_rank": i,
        "holder_name": f"旧报告股东{i}", "hold_amount": float(1000 - i),
        "hold_ratio": 1.0, "change_type": "流通股", "change_amount": None,
    } for i in range(1, 11)]
    current = [{
        "ts_code": "600460.SH", "end_date": "20260930", "holder_rank": i,
        "holder_name": f"新报告股东{i}", "hold_amount": float(2000 - i),
        "hold_ratio": 2.0, "change_type": "流通股", "change_amount": None,
    } for i in range(1, 11)]
    holders_repo.upsert_top10(legacy + current)

    latest = holders_repo.latest_top10("600460")
    assert len(latest) == 10
    assert latest["end_date"].tolist() == ["2026-09-30"] * 10
    assert set(latest["ts_code"]) == {"600460.SH"}
    assert set(latest["holder_name"]) == {f"新报告股东{i}" for i in range(1, 11)}

    holders_repo.upsert_holdernumber([{
        "ts_code": "600460", "end_date": "2026-06-30", "holder_num": 300,
        "avg_hold": 100.0, "pct_change": 1.0,
    }, {
        "ts_code": "600460.SH", "end_date": "20260930", "holder_num": 250,
        "avg_hold": 120.0, "pct_change": -16.67,
    }])
    history = holders_repo.get_holdernumber_history("600460.SH")
    assert history.iloc[0]["end_date"] == "2026-09-30"
    assert int(history.iloc[0]["holder_num"]) == 250


def test_holders_gdhs_refresh_does_not_rewrite_top10(conn, monkeypatch):
    from analysis.institutional import holders_provider as module
    from analysis.institutional.holders_provider import HoldersProvider
    from data_store import holders_repo

    holders_repo.upsert_top10([{
        "ts_code": "600460.SH", "end_date": "2026-09-30", "holder_rank": 1,
        "holder_name": "已保存股东", "hold_amount": 123456.0, "hold_ratio": 7.1234,
        "change_type": "流通股", "change_amount": None,
    }])

    calls = []
    monkeypatch.setattr(module, "require_source_rights", lambda *a, **k: calls.append((a, k)))

    class _GdhsOnlyAdapter:
        def fetch(self, key, *args, **kwargs):
            assert key == "gdhs"
            return pd.DataFrame({
                "股东户数统计截止日": ["2026-09-30"],
                "股东户数-本次": [234000],
                "户均持股数量": [500.0],
                "股东户数-增减比例": [-32.9],
            })

    HoldersProvider(_GdhsOnlyAdapter())._fetch_and_save(
        "600460.SH", purpose="historical_research", parts={"gdhs"},
    )
    top10 = holders_repo.latest_top10("600460.SH")
    history = holders_repo.get_holdernumber_history("600460.SH")
    assert top10.iloc[0]["hold_ratio"] == 7.1234
    assert history.iloc[0]["end_date"] == "2026-09-30"
    assert int(history.iloc[0]["holder_num"]) == 234000
    assert calls == [(("eastmoney", "fundamental", "historical_research"), {"frequency": "snapshot"})]


def test_lhb_missing_amounts_stay_null_and_net_is_not_double_counted(conn):
    from analysis.institutional.lhb_provider import LhbProvider
    from data_store import dragon_tiger_repo
    import datetime as dt

    class _LhbAggregateAdapter:
        def __init__(self, row):
            self.row = row

        def fetch(self, key, *a, **kw):
            return pd.DataFrame([self.row])

    today = dt.date.today().isoformat()
    missing = LhbProvider(
        seat_registry=_stub_registry(),
        akshare_adapter=_LhbAggregateAdapter({"代码": "600460", "上榜日期": today}),
    ).get("600460.SH", days=90)
    assert missing.data["net_inst_buy_30d"] is None
    assert missing.data["net_amount_rows_available"] == 0
    assert missing.data["net_amount_rows_total"] == 1
    stored_missing = dragon_tiger_repo.get_by_code("600460.SH")
    assert stored_missing["net_amount"].isna().all()
    assert stored_missing["buy_amount"].isna().all()
    assert stored_missing["sell_amount"].isna().all()

    # A stored local row suppresses auto-fetch; isolate the second source payload.
    conn.execute("DELETE FROM dragon_tiger_inst WHERE ts_code=?", ("600460.SH",))
    exact = LhbProvider(
        seat_registry=_stub_registry(),
        akshare_adapter=_LhbAggregateAdapter({
            "代码": "600460", "上榜日期": today,
            "机构买入总额": 100.0, "机构卖出总额": 30.0, "机构买入净额": 70.0,
        }),
    ).get("600460.SH", days=90)
    assert exact.data["net_inst_buy_30d"] == 70.0
    assert exact.data["net_amount_rows_available"] == 1
    assert exact.data["net_amount_rows_total"] == 1


def test_survey_provider_skeleton(conn):
    from analysis.institutional.survey_provider import SurveyProvider
    p = SurveyProvider(akshare_adapter=_NullAdapter())
    res = p.get("000001.SZ")
    assert res.data_status == "unavailable"


def test_survey_provider_does_not_store_unidentified_tushare_rows(conn, monkeypatch):
    from analysis.institutional.survey_provider import SurveyProvider
    from data_store import survey_repo, tushare_client

    class _IncompletePro:
        def stk_surv(self, **_kwargs):
            return pd.DataFrame({
                "ts_code": ["600460.SH", "600460.SH", "600001.SH"],
                "surv_date": ["20261203", "not-a-date", "20261203"],
                "rece_org": ["真实参与方", "日期无效", "错股票参与方"],
                "org_type": ["基金管理公司", "基金管理公司", "基金管理公司"],
            })

    monkeypatch.setattr(tushare_client, "get_pro", lambda: _IncompletePro())
    monkeypatch.setattr(tushare_client, "to_ts_code", lambda code: code)
    provider = SurveyProvider(_NullAdapter())
    provider._fetch_tushare("600460.SH", purpose="historical_research")

    saved = survey_repo.get_by_code("600460.SH")
    assert len(saved) == 1
    assert saved.iloc[0]["survey_date"] == "2026-12-03"
    assert saved.iloc[0]["inst_name"] == "真实参与方"
    assert saved.iloc[0]["source_id"] == "tushare_pro"
    assert saved.iloc[0]["source_record_id"]
    assert "2 行缺有效股票代码、调研日期或真实参与机构名称" in provider._last_error


def test_survey_provider_uses_eastmoney_adapter_first_and_persists_lineage(conn):
    from datetime import date, timedelta
    from analysis.institutional.survey_provider import SurveyProvider
    from data_store import survey_repo

    event_day = (date.today() - timedelta(days=3)).isoformat()
    notice_day = (date.today() - timedelta(days=2)).isoformat()

    class _EastmoneyAdapter:
        def __init__(self):
            self.calls = []

        def fetch(self, key, ts_code, *, start_date):
            self.calls.append((key, ts_code, start_date))
            return pd.DataFrame([{
                "SECUCODE": "600460.SH", "SECURITY_CODE": "600460",
                "RECEIVE_START_DATE": event_day, "NOTICE_DATE": notice_day,
                "RECEIVE_OBJECT": "华夏基金管理有限公司",
                "RECEIVE_WAY_EXPLAIN": "现场调研", "RECEIVE_PLACE": "公司会议室",
            }])

    adapter = _EastmoneyAdapter()
    result = SurveyProvider(adapter).get("600460.SH", days=90)

    assert result.data_status == "stale"
    assert len(adapter.calls) == 1
    assert adapter.calls[0][0:2] == ("jgdy_stock", "600460.SH")
    assert len(result.data["recent_90d"]) == 1
    saved = survey_repo.get_by_code("600460.SH", verified_only=True).iloc[0]
    assert saved["source_id"] == "eastmoney"
    assert saved["notice_date"] == notice_day
    assert saved["survey_date"] == event_day
    assert saved["source_record_id"]
    assert saved["raw_payload_json"]


def test_survey_provider_reports_eastmoney_verified_empty_without_fake_row(conn):
    from analysis.institutional.survey_provider import SurveyProvider
    from data_store import sentiment_repo, survey_repo

    class _EmptyAdapter:
        def __init__(self):
            self.calls = 0

        def fetch(self, key, ts_code, *, start_date):
            self.calls += 1
            assert key == "jgdy_stock"
            return pd.DataFrame(columns=["SECURITY_CODE", "RECEIVE_START_DATE"])

    adapter = _EmptyAdapter()
    provider = SurveyProvider(adapter)
    result = provider.get("600460.SH", days=90)

    assert result.data_status == "fresh"
    assert result.data["recent_90d"] == []
    assert result.data["coverage"]["status"] == "verified_empty"
    assert "成功查询、窗口内无记录" in result.reason
    assert survey_repo.get_by_code("600460.SH").empty
    cached, _updated = sentiment_repo.get("jgdy_query_coverage", "600460.SH")
    assert cached["status"] == "verified_empty"

    local = provider.get("600460.SH", days=90, allow_fetch=False)
    assert local.data_status == "fresh"
    assert local.data["coverage"]["source_id"] == "eastmoney"
    assert local.data["coverage"]["window_start"] == result.data["coverage"]["window_start"]
    local_bare_code = provider.get("600460", days=90, allow_fetch=False)
    assert local_bare_code.data_status == "fresh"
    assert local_bare_code.data["coverage"]["status"] == "verified_empty"
    assert adapter.calls == 1


def test_fund_holdings_provider_skeleton(conn):
    from analysis.institutional.fund_holdings_provider import FundHoldingsProvider
    p = FundHoldingsProvider(akshare_adapter=_NullAdapter())
    res = p.get("000001.SZ")
    assert res.data_status == "unavailable"


def test_cyq_provider_skeleton(conn):
    from analysis.institutional.cyq_provider import CyqProvider
    p = CyqProvider(akshare_adapter=_NullAdapter())
    res = p.get("000001.SZ")
    assert res.data_status == "unavailable"


def test_cyq_local_snapshot_mode_exposes_latest_sync_failure(conn, monkeypatch):
    from contextlib import contextmanager

    from analysis.institutional import cyq_provider
    from data_store import connection, sync_log_repo

    @contextmanager
    def _readonly_test_conn():
        yield conn

    monkeypatch.setattr(connection, "readonly_conn", _readonly_test_conn)
    monkeypatch.setattr(cyq_provider, "require_source_rights", lambda *_a, **_k: None)
    monkeypatch.setattr(sync_log_repo, "get_conn", lambda: conn)
    sync_log_repo.append(
        "cyq", "600460.SH", "2026-12-07T01:35:48", "failed", rows=0,
        error="Eastmoney 临时限流；Tushare Pro 未初始化",
    )

    class _NoFetchAdapter:
        def fetch(self, *_a, **_k):
            pytest.fail("local snapshot page must not retry the adapter")

    result = cyq_provider.CyqProvider(_NoFetchAdapter()).get(
        "600460.SH", allow_fetch=False,
    )

    assert result.data_status == "unavailable"
    assert "2026-12-07T01:35:48" in result.reason
    assert "Eastmoney 临时限流" in result.reason
    assert "Tushare Pro 未初始化" in result.reason


def test_cyq_provider_rights_denial_precedes_shared_cache_and_fetch(monkeypatch):
    """未获准时不能读取来源不明的共享缓存，也不能调用任一上游。"""
    from analysis.institutional import cyq_provider

    calls = []

    def deny(source_id, *_args, **_kwargs):
        calls.append(source_id)
        raise PermissionError(f"blocked {source_id}")

    class _ForbiddenAdapter:
        def fetch(self, *_args, **_kwargs):
            pytest.fail("rights denial must precede provider network access")

    monkeypatch.setattr(cyq_provider, "require_source_rights", deny)
    provider = cyq_provider.CyqProvider(akshare_adapter=_ForbiddenAdapter())
    monkeypatch.setattr(
        provider, "_cache_get",
        lambda _code: pytest.fail("rights denial must precede shared-cache reads"),
    )

    result = provider.get("600460.SH")

    assert calls == ["eastmoney", "tushare_pro"]
    assert result.data_status == "unavailable"
    assert "来源权限未通过" in result.reason


def test_cyq_provider_reports_eastmoney_and_tushare_blockers_separately(monkeypatch):
    from analysis.institutional import cyq_provider
    from data_store.akshare_adapter import AkshareUnavailable

    def rights(source_id, *_args, **_kwargs):
        if source_id == "tushare_pro":
            raise PermissionError("tushare source contract pending")

    class _RateLimitedAdapter:
        def fetch(self, *_args, **_kwargs):
            raise AkshareUnavailable("Eastmoney temporary IP rate limit")

    monkeypatch.setattr(cyq_provider, "require_source_rights", rights)
    provider = cyq_provider.CyqProvider(_RateLimitedAdapter())
    monkeypatch.setattr(provider, "_cache_get", lambda _code: None)

    result = provider.get("600460.SH", allow_fetch=True)

    assert result.data_status == "unavailable"
    assert "Eastmoney：Eastmoney temporary IP rate limit" in result.reason
    assert "Tushare Pro：来源权限未通过：tushare source contract pending" in result.reason
    assert result.reason.count("Eastmoney temporary IP rate limit") == 1


def test_cyq_eastmoney_cache_is_not_suppressed_by_blocked_tushare(monkeypatch):
    from analysis.institutional import cyq_provider

    def rights(source_id, *_args, **_kwargs):
        if source_id == "tushare_pro":
            raise PermissionError("tushare contract pending")

    class _ForbiddenAdapter:
        def fetch(self, *_args, **_kwargs):
            pytest.fail("fresh authorized Eastmoney cache should short-circuit fetch")

    monkeypatch.setattr(cyq_provider, "require_source_rights", rights)
    provider = cyq_provider.CyqProvider(_ForbiddenAdapter())
    monkeypatch.setattr(provider, "_latest_completed_session_date", lambda: "2026-12-07")
    monkeypatch.setattr(provider, "_cache_get", lambda _code: ({
        "as_of": "2026-12-07", "data_source": "eastmoney_stock_cyq_em",
    }, cyq_provider.time.time()))

    result = provider.get("600460.SH", allow_fetch=False)

    assert result.data_status == "fresh"
    assert result.data["data_source"] == "eastmoney_stock_cyq_em"


def test_cyq_cache_with_blocked_source_provenance_is_not_consumed(monkeypatch):
    from analysis.institutional import cyq_provider

    def rights(source_id, *_args, **_kwargs):
        if source_id == "tushare_pro":
            raise PermissionError("tushare contract pending")

    monkeypatch.setattr(cyq_provider, "require_source_rights", rights)
    provider = cyq_provider.CyqProvider(_BreakerAdapter("should-not-fetch-in-local-mode"))
    monkeypatch.setattr(provider, "_cache_get", lambda _code: ({
        "as_of": "2026-12-07", "data_source": "tushare_cyq_perf",
    }, cyq_provider.time.time()))
    monkeypatch.setattr(cyq_provider.sync_log_repo, "latest", lambda *_args: None)

    result = provider.get("600460.SH", allow_fetch=False)

    assert result.data_status == "unavailable"
    assert "发现筹码缓存但因来源/权限无法核验而拒绝使用" in result.reason
    assert "tushare_pro" in result.reason and "tushare contract pending" in result.reason


# ---------------------------------------------------------------------------
# E1: 真实单股抓取（fund / cyq）+ E3 原因透出
# ---------------------------------------------------------------------------

class _FundAdapter:
    """模拟 ak.stock_fund_stock_holder 的真实返回（茅台同款列）。"""
    def fetch(self, key, *a, **kw):
        assert key == "fund_stock_holder"
        return pd.DataFrame({
            "基金名称": ["基金A", "基金B", "基金C"],
            "基金代码": ["001", "002", "003"],
            "持仓数量": [100, 200, 300],
            "占流通股比例": [0.1, 0.2, 0.3],
            "持股市值": [1e7, 3e7, 2e7],
            "占净值比例": [1.0, 2.0, 1.5],
            "截止日期": ["2026-03-31", "2026-03-31", "2025-12-31"],  # 含旧报告期
        })


def test_fund_provider_fetches_and_saves(conn):
    from analysis.institutional.fund_holdings_provider import FundHoldingsProvider
    p = FundHoldingsProvider(akshare_adapter=_FundAdapter())
    res = p.get("600519.SH")
    assert res.data_status == "stale"
    assert res.data["period"] == "2026-03-31"      # 只留最新报告期
    rows = res.data["rows"]
    assert len(rows) == 2                            # 旧报告期 基金C 被剔除
    # 按持股市值降序：基金B(3e7) 在前
    assert rows[0]["fund_name"] == "基金B"
    assert res.data["total_nv_pct"] == 3.0           # 1.0 + 2.0
    assert rows[0]["ts_code"] == "600519"            # 与页面的六位代码键一致


class _BreakerAdapter:
    def __init__(self, msg):
        self._msg = msg
    def fetch(self, key, *a, **kw):
        from data_store.akshare_adapter import AkshareUnavailable
        raise AkshareUnavailable(self._msg)


def test_fund_provider_reason_surfaces_breaker(conn):
    from analysis.institutional.fund_holdings_provider import FundHoldingsProvider
    p = FundHoldingsProvider(
        akshare_adapter=_BreakerAdapter("circuit breaker open for fund_stock_holder"))
    res = p.get("600519.SH")
    assert res.data_status == "unavailable"
    assert "重仓基金" in res.reason
    assert "熔断" in res.reason                       # 英文异常被翻成中文条件


def test_fund_provider_checks_source_rights_before_fetch(conn, monkeypatch):
    from analysis.institutional import fund_holdings_provider
    from analysis.institutional.fund_holdings_provider import FundHoldingsProvider
    from data_store.source_rights_gate import RightsDecision, SourceRightsBlocked

    class _MustNotFetchAdapter:
        calls = 0
        def fetch(self, *_args, **_kwargs):
            self.calls += 1
            raise AssertionError("adapter must not run when source access is blocked")

    decision = RightsDecision(
        allowed=False,
        reason_code="SOURCE_ACCESS_NOT_CONFIRMED",
        source_id="eastmoney",
        dataset="fundamental",
        frequency="snapshot",
        purpose="historical_research",
        checked_at="2026-12-07T00:00:00+00:00",
    )
    monkeypatch.setattr(
        fund_holdings_provider,
        "require_source_rights",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(SourceRightsBlocked(decision)),
    )
    adapter = _MustNotFetchAdapter()
    result = FundHoldingsProvider(adapter).get(
        "600519.SH", purpose="historical_research",
    )

    assert result.data_status == "unavailable"
    assert "SOURCE_ACCESS_NOT_CONFIRMED" in result.reason
    assert adapter.calls == 0


def test_fund_provider_does_not_treat_missing_nv_ratio_as_zero(conn):
    from analysis.institutional.fund_holdings_provider import FundHoldingsProvider

    class _MissingRatioAdapter:
        def fetch(self, key, **_kwargs):
            assert key == "fund_stock_holder"
            return pd.DataFrame({
                "基金名称": ["基金A", "基金B"],
                "基金代码": ["001", "002"],
                "持仓数量": [100, 200],
                "持股市值": [1e7, 2e7],
                "占净值比例": [1.5, None],
                "截止日期": ["2026-09-30", "2026-09-30"],
            })

    result = FundHoldingsProvider(_MissingRatioAdapter()).get("600520.SH")

    assert result.data_status == "stale"
    assert len(result.data["rows"]) == 2
    assert result.data["total_nv_pct"] is None


class _CyqAdapter:
    def fetch(self, key, *a, **kw):
        assert key == "cyq"
        return pd.DataFrame({
            "日期": ["2026-05-28", "2026-05-29"],
            "获利比例": [0.80, 0.83],
            "平均成本": [12.0, 12.3],
            "90成本-低": [10.0, 10.1], "90成本-高": [14.0, 14.2], "90集中度": [0.16, 0.17],
            "70成本-低": [11.0, 11.1], "70成本-高": [13.0, 13.1], "70集中度": [0.08, 0.085],
        })


def test_cyq_provider_fetches_and_summarizes(conn, monkeypatch):
    from analysis.institutional.cyq_provider import CyqProvider
    p = CyqProvider(akshare_adapter=_CyqAdapter())
    monkeypatch.setattr(p, "_latest_completed_session_date", lambda: "2026-05-29")
    res = p.get("000001.SZ")
    assert res.data_status == "fresh"
    d = res.data
    assert d["as_of"] == "2026-05-29"                # 取最新一行
    assert d["profit_ratio_pct"] == 83.0             # 0.83 -> 83%
    assert d["concentration_90_pct"] == 17.0         # 0.17 -> 17%
    assert d["concentration_70_pct"] == 8.5          # 0.085 -> 8.5%
    assert d["avg_cost"] == 12.3
    assert len(d["trend_30d"]) == 2


def test_cyq_provider_keeps_but_marks_old_source_date_stale(conn, monkeypatch):
    from analysis.institutional.cyq_provider import CyqProvider

    provider = CyqProvider(akshare_adapter=_CyqAdapter())
    monkeypatch.setattr(provider, "_latest_completed_session_date", lambda: "2026-06-01")

    result = provider.get("000001.SZ")

    assert result.data_status == "stale"
    assert result.data["as_of"] == "2026-05-29"
    assert "与最新完整交易日 2026-06-01 不一致" in result.reason


def test_cyq_summary_sorts_reversed_vendor_rows_by_date():
    from analysis.institutional.cyq_provider import CyqProvider

    frame = pd.DataFrame({
        "日期": ["2026-06-01", "2026-05-29"],
        "获利比例": [0.31, 0.29], "平均成本": [11.35, 11.10],
        "90成本-低": [10.4, 10.0], "90成本-高": [12.6, 12.0], "90集中度": [0.0957, 0.09],
        "70成本-低": [10.8, 10.5], "70成本-高": [11.6, 11.5], "70集中度": [0.036, 0.045],
    })

    result = CyqProvider(akshare_adapter=None)._summarize(frame)

    assert result["as_of"] == "2026-06-01"
    assert result["profit_ratio_pct"] == 31.0
    assert result["trend_30d"][0]["date"] == "2026-05-29"
    assert result["trend_30d"][-1]["date"] == "2026-06-01"


def test_cyq_provider_fresh_cache_skips_fetch(conn, monkeypatch):
    """30min 内命中缓存：不再调 adapter（用会抛错的 adapter 验证未被调用）。"""
    from data_store import sentiment_repo
    sentiment_repo.set_("cyq_em", {
        "as_of": "2026-05-29", "concentration_90_pct": 15.0,
        "data_source": "eastmoney_stock_cyq_em",
    }, "000001.SZ")
    from analysis.institutional.cyq_provider import CyqProvider
    p = CyqProvider(akshare_adapter=_BreakerAdapter("should-not-be-called"))
    monkeypatch.setattr(p, "_latest_completed_session_date", lambda: "2026-05-29")
    res = p.get("000001.SZ")
    assert res.data_status == "fresh"
    assert res.data["concentration_90_pct"] == 15.0


def test_cyq_provider_bare_page_code_reads_canonical_collector_cache(conn, monkeypatch):
    """Page bare codes must read the same canonical cache key as the collector."""
    from data_store import sentiment_repo

    sentiment_repo.set_("cyq_em", {
        "as_of": "2026-12-08", "concentration_90_pct": 23.26,
        "profit_ratio_pct": 54.18,
        "data_source": "eastmoney_stock_cyq_em",
    }, "600460.SH")
    from analysis.institutional.cyq_provider import CyqProvider
    provider = CyqProvider(akshare_adapter=_BreakerAdapter("page must use local cache"))
    monkeypatch.setattr(provider, "_latest_completed_session_date", lambda: "2026-12-08")

    result = provider.get("600460", allow_fetch=False)

    assert result.data_status == "fresh"
    assert result.data["data_source"] == "eastmoney_stock_cyq_em"
    assert result.data["concentration_90_pct"] == 23.26


def test_cyq_provider_serves_stale_cache_on_fetch_failure(conn, monkeypatch):
    """缓存过期且取数失败时，降级返回旧缓存(stale)+原因，而非整体 unavailable。"""
    from data_store import sentiment_repo
    sentiment_repo.set_("cyq_em", {
        "as_of": "2026-05-20", "concentration_90_pct": 9.0,
        "data_source": "eastmoney_stock_cyq_em",
    }, "000001.SZ")
    from analysis.institutional import cyq_provider
    # 把时钟拨到 TTL 之外，迫使重新取数
    monkeypatch.setattr(cyq_provider.time, "time", lambda: 10 ** 12)
    p = cyq_provider.CyqProvider(
        akshare_adapter=_BreakerAdapter("all sources failed for cyq: timeout"))
    res = p.get("000001.SZ")
    assert res.data_status == "stale"
    assert res.data["concentration_90_pct"] == 9.0
    assert "筹码分布" in res.reason and "超时" in res.reason


def test_survey_provider_reason_explains_backfill(conn):
    from analysis.institutional.survey_provider import SurveyProvider
    res = SurveyProvider(akshare_adapter=_NullAdapter()).get("000001.SZ")
    assert res.data_status == "unavailable"
    # Tushare 回退（fixture 已置 None）与库均无 → 说明近 90 日确无调研记录
    assert "近 90 日无记录" in res.reason


class _NullAdapter:
    """M1 阶段：所有 akshare 调用直接抛 AkshareUnavailable。"""
    def fetch(self, key, *a, **kw):
        from data_store.akshare_adapter import AkshareUnavailable
        raise AkshareUnavailable("M1: not implemented")


def _stub_registry():
    from analysis.institutional.quant_seat_registry import QuantSeatRegistry
    repo_root = Path(__file__).resolve().parents[1]
    return QuantSeatRegistry(repo_root / "config" / "quant_seats.json")


# ---------------------------------------------------------------------------
# E7: Tushare 回退源（akshare 不可达时填补 数据不足）。各测试注入假 pro 客户端，
# 覆盖 conn fixture 里默认置 None 的 get_pro。
# ---------------------------------------------------------------------------

class _FakeProHolders:
    def top10_floatholders(self, ts_code, **kw):
        return pd.DataFrame({
            "ts_code": [ts_code] * 3,
            "end_date": ["20260331", "20260331", "20251231"],  # 含旧报告期
            "holder_name": ["股东甲", "股东乙", "旧股东"],
            "hold_amount": [1e8, 8e7, 5e7],
            "hold_ratio": [6.0, 4.8, 3.0],
            "hold_float_ratio": [6.2, 5.0, 3.1],
            "hold_change": [1e6, -2e6, 0],
            "holder_type": ["G", "P", "G"],
        })

    def stk_holdernumber(self, ts_code, **kw):
        return pd.DataFrame({
            "ts_code": [ts_code, ts_code],
            "end_date": ["20251231", "20260331"],
            "holder_num": [500000, 457610],
        })


def test_holders_provider_tushare_fallback(conn, monkeypatch):
    from data_store import tushare_client
    monkeypatch.setattr(tushare_client, "get_pro", lambda: _FakeProHolders())
    from analysis.institutional.holders_provider import HoldersProvider
    res = HoldersProvider(akshare_adapter=_NullAdapter()).get("000001.SZ")
    assert res.data_status == "stale"
    t10 = res.data["top10_floatholders"]
    assert t10["period"] == "2026-03-31"          # 只留最新报告期
    assert len(t10["rows"]) == 2                   # 旧报告期股东被剔除
    assert [r["holder_rank"] for r in t10["rows"]] == [1, 2]
    assert t10["rows"][0]["hold_ratio"] == 6.2     # 取流通股比例 hold_float_ratio
    assert res.data["holder_number"]["latest_num"] == 457610


class _FakeProCyq:
    def cyq_perf(self, ts_code, limit=60, **kw):
        return pd.DataFrame({
            "ts_code": [ts_code, ts_code],
            "trade_date": ["20260529", "20260601"],
            "cost_5pct": [10.0, 10.4], "cost_15pct": [10.5, 10.8],
            "cost_50pct": [11.0, 11.2], "cost_85pct": [11.5, 11.6],
            "cost_95pct": [12.0, 12.6], "weight_avg": [11.1, 11.35],
            "winner_rate": [28.66, 29.13],
        })


def test_cyq_provider_tushare_fallback(conn, monkeypatch):
    from data_store import tushare_client
    monkeypatch.setattr(tushare_client, "get_pro", lambda: _FakeProCyq())
    from analysis.institutional.cyq_provider import CyqProvider
    provider = CyqProvider(akshare_adapter=_NullAdapter())
    monkeypatch.setattr(provider, "_latest_completed_session_date", lambda: "2026-06-01")
    res = provider.get("000001.SZ")
    assert res.data_status == "fresh"
    d = res.data
    assert d["as_of"] == "2026-06-01"              # 最新一行（按 trade_date 升序取末行）
    assert d["profit_ratio_pct"] == 29.13          # winner_rate 直接为获利比例
    assert d["avg_cost"] == 11.35
    # 集中度 = (高位-低位)/(高位+低位)*100 = (12.6-10.4)/(12.6+10.4)*100 ≈ 9.57
    assert d["concentration_90_pct"] == 9.57
    assert len(d["trend_30d"]) == 2


class _FakeProSurvey:
    """调研日期取相对今天，避免写死日期随时间滑出查询窗口（原写死 20260324，
    2026-07 起已滑出 days=120 的窗口，该用例从那时起长期红）。"""
    def stk_surv(self, ts_code, **kw):
        import datetime as _d
        today = _d.date.today()
        return pd.DataFrame({
            "ts_code": [ts_code, ts_code],
            "name": ["平安银行", "平安银行"],
            "surv_date": [(today - _d.timedelta(days=5)).strftime("%Y%m%d"),
                          (today - _d.timedelta(days=60)).strftime("%Y%m%d")],
            "fund_visitors": ["--", "--"],
            "rece_place": ["深圳", "广州、深圳"],
            "rece_mode": ["业绩说明会,电话会议", "路演活动,实地会议"],
            "rece_org": ["华夏基金管理有限公司", "易方达基金管理有限公司"],
            "org_type": ["--", "--"],
            "comp_rece": ["--", "--"],
        })


def test_survey_provider_tushare_fallback(conn, monkeypatch):
    import datetime as _d
    today = _d.date.today()
    from data_store import tushare_client
    monkeypatch.setattr(tushare_client, "get_pro", lambda: _FakeProSurvey())
    from analysis.institutional.survey_provider import SurveyProvider
    res = SurveyProvider(akshare_adapter=_NullAdapter()).get("000001.SZ", days=120)
    assert res.data_status == "stale"
    events = res.data["recent_90d"]
    assert len(events) == 2
    recent = (today - _d.timedelta(days=5)).isoformat()
    e0 = next(e for e in events if e["survey_date"] == recent)
    assert e0["inst_name"] == "华夏基金管理有限公司"
    assert e0["reception"] == "业绩说明会,电话会议"


class _FakeProSurveyNaN:
    """真实 stk_surv 的缺失文本列返回 NaN(float) 而非空串。

    300684 实测 163 行里 rece_place 有 6 行 NaN、org_type 有 4 行 NaN。
    调研日期取相对今天，避免写死日期随时间滑出 90 日窗口。
    """
    def stk_surv(self, ts_code, **kw):
        import datetime as _d
        today = _d.date.today()
        d0 = (today - _d.timedelta(days=5)).strftime("%Y%m%d")
        d1 = (today - _d.timedelta(days=40)).strftime("%Y%m%d")
        return pd.DataFrame({
            "ts_code": [ts_code, ts_code],
            "name": ["中石科技", "中石科技"],
            "surv_date": [d0, d1],
            "fund_visitors": ["--", "--"],
            "rece_place": [float("nan"), "深圳"],          # 缺失接待地点
            "rece_mode": ["路演活动,现场", float("nan")],   # 缺失接待方式
            "rece_org": [float("nan"), "鹏华基金"],         # 缺失接待对象
            "org_type": ["基金管理公司", float("nan")],
            "comp_rece": ["--", "--"],
        })


def test_survey_provider_tolerates_nan_text_columns(conn, monkeypatch):
    """NaN 文本不崩溃，缺实际机构名称的行不会被机构类型补成有效记录。"""
    import datetime as _d
    today = _d.date.today()
    from data_store import tushare_client
    monkeypatch.setattr(tushare_client, "get_pro", lambda: _FakeProSurveyNaN())
    from analysis.institutional.survey_provider import SurveyProvider
    res = SurveyProvider(akshare_adapter=_NullAdapter()).get("000001.SZ", days=90)
    assert res.data_status == "stale"
    events = {e["survey_date"]: e for e in res.data["recent_90d"]}
    older = events[(today - _d.timedelta(days=40)).isoformat()]
    assert len(events) == 1                           # rece_org 缺失的近期行已剔除
    assert pd.isna(older["reception"])              # rece_mode NaN → 空
    assert older["topic"] == "深圳"
    assert older["inst_name"] == "鹏华基金"


class _FakeProLhb:
    def top_inst(self, trade_date, **kw):
        # 仅 20260601 这天 000001.SZ 上榜（机构专用买入），其余日期空
        if trade_date != "20260601":
            return pd.DataFrame(columns=[
                "trade_date", "ts_code", "exalter", "buy", "sell", "net_buy", "side", "reason"])
        return pd.DataFrame({
            "trade_date": ["20260601", "20260601"],
            "ts_code": ["000001.SZ", "600000.SH"],   # 含他票，验证全市场落库
            "exalter": ["机构专用", "某营业部"],
            "buy": [2e7, 1e7], "sell": [0.0, 5e6],
            "net_buy": [2e7, 5e6], "side": ["0", "0"],
            "reason": ["日涨幅偏离值达7%", "日涨幅偏离值达7%"],
        })


def test_lhb_provider_tushare_backfill(conn, monkeypatch):
    from data_store import tushare_client
    from analysis.institutional import lhb_provider
    monkeypatch.setattr(tushare_client, "get_pro", lambda: _FakeProLhb())
    monkeypatch.setattr(tushare_client, "recent_trade_dates", lambda n=20: ["20260601", "20260529"])
    monkeypatch.setattr(lhb_provider, "_backfilled_dates", set())  # 隔离进程级回填标记
    p = lhb_provider.LhbProvider(seat_registry=_stub_registry(), akshare_adapter=_NullAdapter())
    res = p.get("000001.SZ", days=90)
    assert res.data_status == "stale"
    assert res.data["history_90d"]                       # 000001 落库可读
    assert res.data["highlight_seats"][0]["inst_name"] == "机构专用"
    # 全市场落库：他票 600000 也应可读（同一次回填）
    from data_store import dragon_tiger_repo
    assert not dragon_tiger_repo.get_by_code("600000.SH").empty

