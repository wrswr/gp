"""重仓基金 provider。"""
from __future__ import annotations

import logging

import pandas as pd

from analysis.institutional.base import BaseProvider, ProviderResult, humanize_unavailable, optional_float
from data_store import fund_hold_repo
from data_store.akshare_adapter import AkshareUnavailable
from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

logger = logging.getLogger(__name__)

# 单股可能被上千只基金持有（茅台 ~997 只），仅留最新报告期、按持股市值取前 N，
# 避免灌爆 fund_hold_detail；前 N 已覆盖绝大部分集中持仓。
_MAX_FUNDS = 50


class FundHoldingsProvider(BaseProvider):
    def __init__(self, akshare_adapter):
        self._adapter = akshare_adapter
        self._last_error: str | None = None

    def _fetch_and_save(self, ts_code: str, *, purpose: str = "current_review") -> None:
        """单股真实抓取：ak.stock_fund_stock_holder(symbol=code) 返回持有该股的基金列表。

        列：基金名称/基金代码/持仓数量/占流通股比例/持股市值/占净值比例/截止日期。
        """
        self._last_error = None
        # The review API and the existing fund_hold_detail rows use the six-digit
        # stock key. Keep this consistent when a batch script passes 600460.SH.
        stock_key = str(ts_code or "").strip().upper().split(".", 1)[0]
        symbol = stock_key
        try:
            require_source_rights(
                "eastmoney", "fundamental", purpose, frequency="snapshot",
            )
        except SourceRightsBlocked as exc:
            self._last_error = f"来源权限门禁阻止基金持仓采集：{exc.reason_code}"
            logger.info("fund_hold rights blocked for %s: %s", ts_code, exc.reason_code)
            return
        try:
            df = self._adapter.fetch("fund_stock_holder", symbol=symbol)
        except AkshareUnavailable as exc:
            self._last_error = str(exc)
            logger.warning("fund_hold fetch failed for %s: %s", ts_code, exc)
            return
        if df is None or df.empty:
            return
        col_map = {
            "基金代码": "fund_code", "基金名称": "fund_name",
            "持仓数量": "hold_shares", "持股市值": "market_value",
            "占净值比例": "nv_ratio", "截止日期": "end_date",
        }
        df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
        if "end_date" in df.columns:
            parsed = pd.to_datetime(df["end_date"], errors="coerce")
            df["end_date"] = parsed.dt.strftime("%Y-%m-%d")
            df = df[df["end_date"].notna()]
        else:
            # A report period is essential PIT provenance; never invent one.
            return
        if df.empty:
            return
        latest = df["end_date"].max()
        df = df[df["end_date"] == latest].copy()
        for col in ("hold_shares", "market_value", "nv_ratio"):
            if col in df.columns:
                df[col] = df[col].map(optional_float)
        for col in ("fund_code", "fund_name"):
            if col in df.columns:
                df[col] = df[col].map(
                    lambda value: None if pd.isna(value) else (str(value).strip() or None)
                )
        if "fund_code" not in df.columns:
            return
        df = df[df["fund_code"].notna()]
        if df.empty:
            return
        if "market_value" in df.columns:
            df = df.sort_values("market_value", ascending=False, na_position="last").head(_MAX_FUNDS)
        df = df.copy()
        df["ts_code"] = stock_key
        for col in ("end_date", "fund_code", "fund_name", "hold_shares", "market_value", "nv_ratio"):
            if col not in df.columns:
                df[col] = None
        rows = df[list(fund_hold_repo._FIELDS)].to_dict("records")
        if rows:
            fund_hold_repo.upsert_rows(rows)
            logger.info("fund_hold: saved %d rows for %s", len(rows), ts_code)

    def get(self, ts_code: str, allow_fetch: bool = True, **kwargs) -> ProviderResult:
        purpose = str(kwargs.get("purpose") or "current_review")
        stock_key = str(ts_code or "").strip().upper().split(".", 1)[0]
        period = fund_hold_repo.latest_period(stock_key)
        if period is None and allow_fetch:
            self._fetch_and_save(ts_code, purpose=purpose)
            period = fund_hold_repo.latest_period(stock_key)
        if period is None:
            return ProviderResult.unavailable(
                reason=(humanize_unavailable("重仓基金", self._last_error)
                        if allow_fetch else "本页采用本地快照模式；后台采集尚无基金持仓记录")
            )
        df = fund_hold_repo.get_by_code(stock_key, period)
        nv_values = [optional_float(value) for value in df["nv_ratio"].tolist()] if not df.empty else []
        total_nv = (
            round(sum(nv_values), 6)
            if nv_values and all(value is not None for value in nv_values)
            else None
        )
        return ProviderResult(
            data={
                "period": period,
                "rows": df.to_dict("records"),
                "total_nv_pct": total_nv,
            },
            data_status="stale",
            last_updated=period,
            reason=(
                f"基金重仓为定期报告快照，最新报告期 {period}；"
                "只代表该报告期披露持仓，不代表当前实时持仓。"
            ),
        )
