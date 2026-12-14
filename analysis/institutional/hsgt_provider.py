"""陆股通个股持股 provider。"""
from __future__ import annotations

import logging

import pandas as pd

from analysis.institutional.base import BaseProvider, ProviderResult, humanize_unavailable, optional_float
from data_store import hsgt_repo
from data_store.akshare_adapter import AkshareUnavailable
from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

logger = logging.getLogger(__name__)


class HsgtProvider(BaseProvider):
    def __init__(self, akshare_adapter):
        self._adapter = akshare_adapter
        self._last_error: str | None = None

    def _fetch_and_save(self, ts_code: str, *, purpose: str = "current_review") -> None:
        self._last_error = None
        symbol = ts_code.split(".")[0]
        try:
            require_source_rights(
                "eastmoney", "fundamental", purpose, frequency="snapshot",
            )
        except SourceRightsBlocked as exc:
            self._last_error = f"来源权限门禁阻止北向持股采集：{exc.reason_code}"
            logger.info("hsgt rights blocked for %s: %s", ts_code, exc.reason_code)
            return
        try:
            df = self._adapter.fetch("hsgt_hold", symbol=symbol)
        except AkshareUnavailable as exc:
            self._last_error = str(exc)
            logger.warning("hsgt fetch failed for %s: %s", ts_code, exc)
            return
        if df is None or df.empty:
            return
        col_map = {
            "持股日期": "trade_date",
            "持股数量": "hold_vol",
            "持股数量占A股百分比": "hold_ratio",
            "持股市值": "market_cap",
        }
        df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
        df["ts_code"] = ts_code
        if "trade_date" in df.columns:
            df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.strftime("%Y-%m-%d")
        for col in ("hold_vol", "hold_ratio", "market_cap"):
            if col not in df.columns:
                df[col] = None
            df[col] = df[col].map(optional_float)
        rows = df[list(hsgt_repo._FIELDS)].to_dict("records")
        hsgt_repo.upsert_rows(rows)
        logger.info("hsgt: saved %d rows for %s", len(rows), ts_code)

    def get(self, ts_code: str, allow_fetch: bool = True, **kwargs) -> ProviderResult:
        purpose = str(kwargs.get("purpose") or "current_review")
        df = hsgt_repo.get_by_code(ts_code)
        if df.empty and allow_fetch:
            self._fetch_and_save(ts_code, purpose=purpose)
            df = hsgt_repo.get_by_code(ts_code)
        if df.empty:
            return ProviderResult.unavailable(
                reason=(humanize_unavailable("北向持股", self._last_error)
                        if allow_fetch else "本页采用本地快照模式；后台采集尚无该股北向持股记录")
            )
        df = df.sort_values("trade_date")
        latest = df.iloc[-1]
        trend = [
            {"trade_date": str(row.trade_date), "hold_ratio": optional_float(row.hold_ratio)}
            for row in df.tail(30).itertuples(index=False)
        ]
        baseline_idx = max(0, len(df) - 30)
        latest_ratio = optional_float(latest["hold_ratio"])
        baseline_ratio = optional_float(df.iloc[baseline_idx]["hold_ratio"])
        delta = (latest_ratio - baseline_ratio
                 if latest_ratio is not None and baseline_ratio is not None else None)
        latest_volume = optional_float(latest["hold_vol"])
        reason = (
            f"本地可用的北向个股持股记录最新日期为 {latest['trade_date']}；"
            "该日频来源不能代表当前持仓。"
        )
        if latest_ratio is None:
            reason += "最新记录缺少有效持股占比，未生成变化值。"
        return ProviderResult(
            data={
                "latest": {
                    "hold_vol": latest_volume,
                    "hold_ratio": latest_ratio,
                    "trade_date": str(latest["trade_date"]),
                },
                "trend_30d": trend,
                "delta_30d_pct": delta,
            },
            data_status="stale",
            last_updated=str(latest["trade_date"]),
            reason=reason,
        )
