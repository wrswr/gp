"""多日持续资金流入候选扫描。

基于本地已落库的 Tushare 资金流日频快照，统计全市场最近若干个
有数据交易日的主力净流入连续性。这里的“主力资金”是供应商按成交规模分类
计算的估算值，不表示可识别的账户，也不是交易所 Level-2 实时逐笔数据。
"""
from __future__ import annotations

from typing import Any, Iterable

from data_store import moneyflow_repo


class CapitalFlowMonitorService:
    def __init__(self, repository=moneyflow_repo):
        self.repository = repository

    def persistence_radar(
        self,
        *,
        days: int = 5,
        min_consecutive_days: int = 3,
        min_daily_amount_wan: float = 3000,
        limit: int = 12,
        codes: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """返回最近 N 个完整交易日中持续净流入的 A 股候选。"""
        days = max(3, min(20, int(days or 5)))
        min_consecutive_days = max(2, min(days, int(min_consecutive_days or 3)))
        min_daily_amount_wan = max(0.0, min(1000000.0, float(min_daily_amount_wan or 0)))
        limit = max(1, min(100, int(limit or 12)))
        wanted = {str(code).strip().split(".")[0] for code in (codes or []) if str(code).strip()}

        latest = self.repository.latest_date(0)
        if not latest:
            if wanted:
                fallback = self._efinance_persistence_radar(
                    wanted, days=days, min_consecutive_days=min_consecutive_days,
                    min_daily_amount_wan=min_daily_amount_wan, limit=limit,
                )
                if fallback is not None:
                    return fallback
            return self._empty("unavailable", days, min_consecutive_days,
                               "本地暂无资金流日数据。输入股票代码可尝试 efinance 逐股历史资金流兜底；留空全市场扫描需要 Tushare 全市场快照。")

        # 多取一些日期以便跳过不完整快照，避免截断数据制造虚假的连续天数。
        raw = self.repository.get_market_window(latest, min(days + 15, 60), snapshot_top_n=0)
        if raw is None or raw.empty:
            if wanted:
                fallback = self._efinance_persistence_radar(
                    wanted, days=days, min_consecutive_days=min_consecutive_days,
                    min_daily_amount_wan=min_daily_amount_wan, limit=limit,
                )
                if fallback is not None:
                    return fallback
            return self._empty("unavailable", days, min_consecutive_days,
                               "资金流快照暂不可用。")

        date_counts = raw.groupby("trade_date")["ts_code"].nunique().sort_index()
        typical = int(date_counts.median()) if len(date_counts) else 0
        coverage_floor = max(2000, int(typical * 0.5))
        complete_dates = [str(d) for d, count in date_counts.items() if int(count) >= coverage_floor]
        partial_dates = [str(d) for d, count in date_counts.items() if int(count) < coverage_floor]
        selected_dates = complete_dates[-days:]
        if len(selected_dates) < min_consecutive_days:
            if wanted:
                fallback = self._efinance_persistence_radar(
                    wanted, days=days, min_consecutive_days=min_consecutive_days,
                    min_daily_amount_wan=min_daily_amount_wan, limit=limit,
                )
                if fallback is not None:
                    return fallback
            return {
                **self._empty("insufficient_data", days, min_consecutive_days,
                              "完整资金流快照不足以判断连续性；输入股票代码可尝试 efinance 逐股兜底。"),
                "as_of": selected_dates[-1] if selected_dates else str(date_counts.index[-1]),
                "observed_days": len(selected_dates),
                "coverage_floor": coverage_floor,
                "partial_dates": partial_dates[-5:],
                "rows_per_day": {str(d): int(date_counts.loc[d]) for d in date_counts.index[-days:]},
            }

        work = raw[raw["trade_date"].astype(str).isin(selected_dates)].copy()
        if wanted:
            work["code"] = work["ts_code"].astype(str).str.split(".").str[0]
            work = work[work["code"].isin(wanted)]

        by_code: dict[str, list[dict[str, Any]]] = {}
        for row in work.to_dict(orient="records"):
            code = str(row.get("ts_code") or "").split(".")[0]
            if not code:
                continue
            net = self._number(row.get("net_amount"))
            by_code.setdefault(code, []).append({
                "date": str(row.get("trade_date") or ""),
                "net_amount": net,
                "amount_unit": str(row.get("amount_unit") or "万元"),
                "pct_change": self._number(row.get("pct_change")),
                "name": str(row.get("name") or ""),
            })

        candidates = []
        for code, daily in by_code.items():
            daily.sort(key=lambda item: item["date"])
            observed = {item["date"]: item for item in daily}
            # 缺少某日记录时不把空缺当成“净流入日”，当前连续天数也在缺口处中断。
            series = [observed.get(date) for date in selected_dates]
            positive_days = sum(1 for item in series if item and item["net_amount"] is not None and item["net_amount"] > 0)
            large_flow_days = sum(1 for item in series if item and item["net_amount"] is not None and item["net_amount"] > 0 and item["net_amount"] >= min_daily_amount_wan)
            streak = 0
            for item in reversed(series):
                if item is None or item["net_amount"] is None or item["net_amount"] <= 0 or item["net_amount"] < min_daily_amount_wan:
                    break
                streak += 1
            cumulative = sum(item["net_amount"] for item in series if item and item["net_amount"] is not None)
            if not wanted and streak < min_consecutive_days:
                continue
            last = next((item for item in reversed(series) if item), None) or {}
            candidates.append({
                "code": code,
                "name": last.get("name") or "",
                "consecutive_days": streak,
                "positive_days": positive_days,
                "large_flow_days": large_flow_days,
                "observed_days": sum(item is not None for item in series),
                "window_days": len(selected_dates),
                "cumulative_net_amount": round(cumulative, 2),
                "latest_net_amount": last.get("net_amount"),
                "latest_pct_change": last.get("pct_change"),
                "amount_unit": last.get("amount_unit") or "万元",
                "as_of": selected_dates[-1],
                "daily": series,
                "qualifies": streak >= min_consecutive_days,
            })

        candidates.sort(key=lambda item: (
            item["consecutive_days"], item["cumulative_net_amount"], item["large_flow_days"]
        ), reverse=True)
        return {
            "status": "ready",
            "source": "Tushare 资金流（日频估算）",
            "as_of": selected_dates[-1],
            "window_days": days,
            "observed_days": len(selected_dates),
            "min_consecutive_days": min_consecutive_days,
            "min_daily_amount_wan": min_daily_amount_wan,
            "count": len(candidates),
            "items": candidates[:limit],
            "requested_codes": sorted(wanted),
            "missing_codes": sorted(wanted - set(by_code)),
            "coverage": {
                "complete_dates": selected_dates,
                "partial_dates": partial_dates[-5:],
                "rows_per_day": {str(d): int(date_counts.loc[d]) for d in date_counts.index[-days:]},
                "minimum_rows": coverage_floor,
            },
            "limitations": "按供应商日频成交规模分类估算主力净流入；非逐笔 Level-2 实时数据，无法识别或确认具体账户及其吸筹意图。",
        }

    def _efinance_persistence_radar(
        self,
        codes: set[str],
        *,
        days: int,
        min_consecutive_days: int,
        min_daily_amount_wan: float,
        limit: int,
    ) -> dict[str, Any] | None:
        """Per-stock efinance fallback; return None when the provider yields no usable rows.

        efinance provides historical money-flow data for an individual ticker,
        but not a full-market historical flow snapshot. Therefore this path is
        only used for explicit code queries and never fabricates a market-wide
        scan from OHLCV data.
        """
        from data_store.efinance_fallback import fetch_efinance_moneyflow_history

        requested = sorted(codes)
        fetched: dict[str, list[dict[str, Any]]] = {}
        for code in requested:
            frame = fetch_efinance_moneyflow_history(code, limit=max(days + 10, 20))
            if frame is None or frame.empty:
                continue
            rows = []
            for row in frame.to_dict(orient="records"):
                date = str(row.get("date") or "")[:10]
                net_yuan = self._number(row.get("net_amount"))
                if not date or net_yuan is None:
                    continue
                # Discard today's still-forming daily total before the close.
                try:
                    from datetime import datetime
                    if date == datetime.now().strftime("%Y-%m-%d") and datetime.now().strftime("%H:%M") < "15:30":
                        continue
                except Exception:  # noqa: BLE001 — a date guard must not break fallback retrieval
                    pass
                rows.append({
                    "date": date,
                    # efinance returns CNY; the radar and UI use 万元.
                    "net_amount": net_yuan / 10000.0,
                    "amount_unit": "万元",
                    "pct_change": self._number(row.get("pct_change")),
                    "name": str(row.get("name") or ""),
                })
            if rows:
                fetched[code] = rows

        all_dates = sorted({row["date"] for rows in fetched.values() for row in rows})
        if not all_dates:
            return {
                **self._empty(
                    "unavailable", days, min_consecutive_days,
                    "Tushare 本地快照不可用，efinance 也未返回这些代码的历史资金流；请检查网络/数据源状态，或确认代码有可用行情。",
                ),
                "source": "efinance（东方财富单股历史资金流兜底）",
                "requested_codes": requested,
                "missing_codes": requested,
            }
        selected_dates = all_dates[-days:]
        candidates = []
        for code in requested:
            daily = fetched.get(code, [])
            if not daily:
                continue
            observed = {row["date"]: row for row in daily}
            series = [observed.get(date) for date in selected_dates]
            positive_days = sum(1 for row in series if row and row["net_amount"] > 0)
            large_flow_days = sum(
                1 for row in series
                if row and row["net_amount"] > 0 and row["net_amount"] >= min_daily_amount_wan
            )
            streak = 0
            for row in reversed(series):
                if row is None or row["net_amount"] <= 0 or row["net_amount"] < min_daily_amount_wan:
                    break
                streak += 1
            cumulative = sum(row["net_amount"] for row in series if row is not None)
            last = next((row for row in reversed(series) if row), {})
            candidates.append({
                "code": code,
                "name": last.get("name", ""),
                "consecutive_days": streak,
                "positive_days": positive_days,
                "large_flow_days": large_flow_days,
                "observed_days": sum(row is not None for row in series),
                "window_days": len(selected_dates),
                "cumulative_net_amount": round(cumulative, 2),
                "latest_net_amount": last.get("net_amount"),
                "latest_pct_change": last.get("pct_change"),
                "amount_unit": "万元",
                "as_of": selected_dates[-1],
                "daily": series,
                "qualifies": streak >= min_consecutive_days,
                "source": "efinance",
            })
        candidates.sort(key=lambda item: (
            item["consecutive_days"], item["cumulative_net_amount"], item["large_flow_days"]
        ), reverse=True)
        missing = sorted(set(requested) - set(fetched))
        row_counts = {
            date: sum(1 for rows in fetched.values() if any(row["date"] == date for row in rows))
            for date in selected_dates
        }
        limitations = (
            "数据源：efinance 单股历史资金流（东方财富口径，日频，金额为成交规模分类估算）；"
            "不是 Level-2 逐笔数据，不能识别具体账户。此兜底只查询输入代码，不支持留空全市场扫描。"
        )
        return {
            "status": "ready",
            "source": "efinance（东方财富单股历史资金流）",
            "as_of": selected_dates[-1],
            "window_days": days,
            "observed_days": len(selected_dates),
            "min_consecutive_days": min_consecutive_days,
            "min_daily_amount_wan": min_daily_amount_wan,
            "count": len(candidates),
            "items": candidates[:limit],
            "requested_codes": requested,
            "missing_codes": missing,
            "coverage": {
                "complete_dates": selected_dates,
                "partial_dates": [],
                "rows_per_day": row_counts,
                "minimum_rows": 1,
            },
            "limitations": limitations,
        }

    @staticmethod
    def _number(value):
        try:
            if value is None:
                return None
            number = float(value)
            return number if number == number and abs(number) != float("inf") else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _empty(status: str, days: int, min_days: int, reason: str) -> dict[str, Any]:
        return {
            "status": status,
            "source": "Tushare 资金流（日频估算）",
            "as_of": None,
            "window_days": days,
            "observed_days": 0,
            "min_consecutive_days": min_days,
            "count": 0,
            "items": [],
            "reason": reason,
            "limitations": "按供应商日频成交规模分类估算主力净流入；非逐笔 Level-2 实时数据，无法识别或确认具体账户及其吸筹意图。",
        }
