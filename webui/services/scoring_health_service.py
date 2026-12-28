"""评分算法健康度服务。

数据源优先级(2026-07-09「全部走 SQLite」):
1. SQLite ``backtest_recommendation`` 表(与 auto_backtest 写侧同库);
2. 表空时回退扫描 results 目录(results_dir() + 额外搜索目录)中最新一份
   存量回测 CSV:``backtest_rebuilt_*.csv`` 或 ``backtest/recommendations.csv``。

计算:

- S/A/B/C 分档样本数、5 日胜率、平均收益(全量 + 最近 20 个交易日两组)
- 降级 run 占比(quant_score==0 或 score<50;降级=取数失败封顶,污染样本)
- 数据日期范围 / 基线胜率
- 逐日与滚动年化收益:口径见 ``analysis.backtest_metrics``(与报告「年化估算」
  同一实现——当日等权组合取算术均值,跨报告日几何链乘复利)

两处都无数据时返回 ``{"available": False}`` 的明确空态,前端显示「暂无回测数据」。
"""
from __future__ import annotations

import calendar
import json
import logging
import math
import time
from pathlib import Path

import pandas as pd

from analysis.backtest_metrics import annualize_chained, annualize_cycle_return
from webui.services.paths import results_dir

TIER_ORDER = ("S", "A", "B", "C")
# 与报告/记忆中的置信度档位一致:S>=85, A>=78, B>=70, C<70
TIER_THRESHOLDS = ((85.0, "S"), (78.0, "A"), (70.0, "B"))
RECENT_DAYS = 20
RECENT_MONTH_DAYS = 31
MIN_ANNUALIZATION_STOCK_SAMPLES = 30
MIN_ANNUALIZATION_REPORT_DAYS = 20
MIN_METRIC_DISPLAY_SAMPLES = 30
B_RECENT_WINRATE_WARN = 0.45
# 与 opportunity_report_generator「历史回测表现」同口径:预留最近 N 个交易日
REPORT_RESERVE_TRADE_DAYS = 10
_LOGGER = logging.getLogger(__name__)


def _tier(score: float) -> str:
    """Return the existing report tier using the canonical thresholds above."""
    for threshold, name in TIER_THRESHOLDS:
        if score >= threshold:
            return name
    return "C"
_VERIFIED_RESEARCH_5D_DEFINITION = (
    "research_observation_after_close_verified_qfq_anchor_close_to_fifth_following_exchange_close;"
    "frozen_input_qfq_provenance_required;one_known_qfq_contract_for_anchor_and_target;"
    "full_score_and_verified_scorer_manifest_required;cross_source_consensus_allowed;v4"
)
_LEGACY_VERIFIED_RESEARCH_5D_DEFINITION = (
    "research_observation_after_close_verified_qfq_anchor_close_to_fifth_following_exchange_close;"
    "frozen_input_qfq_provenance_required;one_known_qfq_contract_for_anchor_and_target;"
    "full_score_and_verified_scorer_manifest_required;v3"
)


def _clean_cell(value) -> str:
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"nan", "none", "null"} else text


def _clean_code(value) -> str:
    text = _clean_cell(value)
    if not text:
        return ""
    if text.endswith(".0"):
        text = text[:-2]
    digits = "".join(ch for ch in text if ch.isdigit())
    if 1 <= len(digits) <= 6:
        return digits.zfill(6)
    return text


def _filter_current_research_universe(frame: pd.DataFrame):
    """Exclude records outside the current SH/SZ main-board non-ST scope."""
    from data_store.stock_universe import (
        CURRENT_STOCK_UNIVERSE,
        CURRENT_STOCK_UNIVERSE_LABEL,
        current_stock_universe_rejection,
    )

    result = frame.copy()
    codes = result["code"] if "code" in result.columns else pd.Series("", index=result.index)
    names = result["name"] if "name" in result.columns else pd.Series("", index=result.index)
    keep = []
    rejected: dict[str, int] = {}
    unknown_name_values = {"", "unknown", "未知", "名称待更新", "行情待更新", "--", "-"}
    for code, name in zip(codes, names):
        clean_name = _clean_cell(name)
        reason = current_stock_universe_rejection(_clean_code(code), clean_name)
        if not reason and clean_name.strip().lower() in unknown_name_values:
            # A code prefix proves the board, not that the security was non-ST
            # on the sample date. Keep unknown identity out of the non-ST
            # validation denominator instead of silently treating it as clear.
            reason = "security_identity_unknown"
        keep.append(not reason)
        if reason:
            rejected[reason] = rejected.get(reason, 0) + 1

    mask = pd.Series(keep, index=result.index, dtype=bool)
    scoped = result.loc[mask].copy()
    scoped.attrs.update(result.attrs)
    scoped.attrs["research_universe"] = {
        "id": CURRENT_STOCK_UNIVERSE,
        "label": CURRENT_STOCK_UNIVERSE_LABEL,
        "input_rows": int(len(result)),
        "included_rows": int(mask.sum()),
        "excluded_rows": int((~mask).sum()),
        "excluded_by_reason": rejected,
    }
    return scoped, scoped.attrs["research_universe"]


def _stats(frame: pd.DataFrame) -> dict:
    evaluable = frame[frame["return_5d"].notna()]
    n = int(len(evaluable))
    if n == 0:
        return {"n": int(len(frame)), "evaluable": 0, "win_rate": None, "avg_return": None}
    return {
        "n": int(len(frame)),
        "evaluable": n,
        "win_rate": round(float((evaluable["return_5d"] > 0).mean()), 4),
        "avg_return": round(float(evaluable["return_5d"].mean()), 4),
    }


def _rolling_annualized_return(rows: list[dict], end_index: int | None = None) -> float | None:
    """Compute the existing weighted geometric chain after its display gates."""
    if not rows:
        return None
    end = len(rows) - 1 if end_index is None else end_index
    if end < 0 or end >= len(rows) or rows[end].get("avg_return") is None:
        return None
    window = rows[max(0, end + 1 - RECENT_DAYS):end + 1]
    evaluable_days = sum(
        item.get("avg_return") is not None and item.get("evaluable", 0) > 0
        for item in window
    )
    evaluable_samples = sum(
        item.get("evaluable", 0) for item in window
        if item.get("avg_return") is not None
    )
    if (evaluable_days < MIN_ANNUALIZATION_REPORT_DAYS
            or evaluable_samples < MIN_ANNUALIZATION_STOCK_SAMPLES):
        return None
    return annualize_chained(
        [item["avg_return"] for item in window],
        [item["evaluable"] for item in window],
    )


def _direction_source_label(frame: pd.DataFrame) -> str:
    source = "cross_source_verified_qfq_research_observation_v4"
    if "sample_source" not in frame.columns or frame.empty:
        return ""
    values = frame["sample_source"].map(_clean_cell).tolist()
    if values and all(value == source for value in values):
        return "前复权研判观察样本"
    if any(value == source for value in values):
        return "混合来源历史样本"
    return ""


def _calendar_trade_days(anchor: pd.Timestamp) -> list[str]:
    """交易日历(YYYY-MM-DD 升序, <= anchor);拿不到或过陈旧(落后 anchor 20 天以上)返回 []。"""
    try:
        from data.cache.data_cache import get_trade_calendar

        anchor_ymd = anchor.strftime("%Y%m%d")
        days = sorted(str(d) for d in get_trade_calendar() if str(d) <= anchor_ymd)
        if days and days[-1] >= (anchor - pd.Timedelta(days=20)).strftime("%Y%m%d"):
            return [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in days]
    except Exception:  # noqa: BLE001 — 无缓存上下文时回退样本日代理
        pass
    return []


def _shift_one_month_back(anchor: pd.Timestamp) -> pd.Timestamp:
    """与报告生成器 _shift_one_month_back 一致:回退一个日历月,月末夹紧。"""
    year, month = anchor.year, anchor.month - 1
    if month == 0:
        year, month = year - 1, 12
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return pd.Timestamp(year=year, month=month, day=day)


def _report_window_block(df: pd.DataFrame) -> dict | None:
    """markdown 报告「历史回测表现」同口径统计块。

    以最新样本日为锚,预留最近 10 个交易日得 cutoff(等 5/10 日收益验证完),
    再向前回看 1 个自然月;分档沿用 canonical S/A/B/C。交易日历不可用时以
    样本日期为交易日代理(报告每个交易日落一批推荐,近似成立)。
    """
    valid = df[df["_report_dt"].notna()]
    if valid.empty:
        return None
    anchor = valid["_report_dt"].max()
    trade_days = _calendar_trade_days(anchor)
    if not trade_days:
        trade_days = sorted(valid["_report_dt"].dt.strftime("%Y-%m-%d").unique())
    if len(trade_days) <= REPORT_RESERVE_TRADE_DAYS:
        return None
    cutoff = pd.Timestamp(trade_days[-(REPORT_RESERVE_TRADE_DAYS + 1)])
    window_start = _shift_one_month_back(cutoff)
    sub = valid[(valid["_report_dt"] >= window_start) & (valid["_report_dt"] <= cutoff)]
    return {
        "window_start": window_start.strftime("%Y-%m-%d"),
        "cutoff": cutoff.strftime("%Y-%m-%d"),
        "reserve_trade_days": REPORT_RESERVE_TRADE_DAYS,
        "baseline": _stats(sub),
        "tiers": [{"tier": tier, "stats": _stats(sub[sub["tier"] == tier])} for tier in TIER_ORDER],
    }


class ScoringHealthService:
    def __init__(self, search_dirs=None):
        # 默认仅 results_dir()(桌面/打包/CLI 的统一报告目录);调用方可附加目录。
        self._search_dirs = [Path(p) for p in (search_dirs or [results_dir()])]

    def latest_csv(self) -> Path | None:
        candidates: list[Path] = []
        for directory in self._search_dirs:
            try:
                if directory.exists():
                    candidates.extend(p for p in directory.glob("backtest_rebuilt_*.csv") if p.is_file())
                    recommendations = directory / "backtest" / "recommendations.csv"
                    if recommendations.is_file():
                        candidates.append(recommendations)
            except OSError:
                continue
        if not candidates:
            return None
        return max(candidates, key=lambda p: p.stat().st_mtime)

    def _load_frame(self):
        """加载回测样本帧:SQLite 优先,空表回退存量 CSV。

        Returns:
            (df, src) — src 是 {"file","path","source"};两处都没有时 (None, None)。
            CSV 读取失败时抛出原异常由调用方降级。
        """
        try:
            from data_store import backtest_recommendation_repo as _btr
            from data_store import connection as _db_conn
            db_df = _btr.load_df()
            if len(db_df) > 0:
                return db_df, {
                    "file": "backtest_recommendation",
                    "path": str(_db_conn.db_path()),
                    "source": "sqlite",
                }
        except Exception:  # noqa: BLE001 — 无 data_store 上下文时按 CSV 兜底
            pass
        path = self.latest_csv()
        if path is None:
            return None, None
        df = pd.read_csv(path, encoding="utf-8-sig")
        return df, {
            "file": path.name,
            "path": str(path),
            "source": "recommendations" if path.name == "recommendations.csv" else "rebuilt",
        }

    @staticmethod
    def prepare_direction_history(history: pd.DataFrame | None, as_of=None) -> pd.DataFrame | None:
        """Prepare mature, current-universe historical outcomes for read-only display.

        A five-day outcome enters this descriptive history only after five
        following exchange sessions have closed. With an absent/stale local
        calendar, retain the historical conservative 14-calendar-day buffer.
        """
        required = {"code", "score", "return_5d", "report_date"}
        if history is None or history.empty or not required.issubset(history.columns):
            return None

        history_input_count = int(len(history))
        frame, universe = _filter_current_research_universe(history)
        frame["code_norm"] = frame["code"].map(_clean_code)
        frame["score"] = pd.to_numeric(frame["score"], errors="coerce")
        frame["return_5d"] = pd.to_numeric(frame["return_5d"], errors="coerce")
        frame = frame[
            frame["code_norm"].ne("")
            & frame["score"].map(lambda value: pd.notna(value) and math.isfinite(float(value)))
            & frame["return_5d"].map(lambda value: pd.notna(value) and math.isfinite(float(value)))
        ].copy()
        dates = pd.to_datetime(frame["report_date"], errors="coerce").dt.normalize()

        try:
            cutoff = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.now()
            if cutoff.tzinfo is not None:
                cutoff = cutoff.tz_convert("Asia/Shanghai").tz_localize(None)
            cutoff = cutoff.normalize()
        except (TypeError, ValueError, OverflowError):
            frame = frame.iloc[0:0].copy()
            frame.attrs.update({
                "direction_history_prepared": True,
                "direction_history_input_count": history_input_count,
                "direction_history_mature_count": 0,
                "research_universe": universe,
                "direction_history_reason": "as_of_invalid",
            })
            return frame

        open_days = []
        try:
            from data_store import calendar_repo

            for value in calendar_repo.open_days():
                text = str(value)
                parsed = pd.to_datetime(
                    text, format="%Y%m%d" if len(text) == 8 else None, errors="coerce",
                )
                if pd.notna(parsed) and parsed.normalize() < cutoff:
                    open_days.append(parsed.normalize())
            open_days = sorted(set(open_days))
            if open_days and open_days[-1] < cutoff - pd.Timedelta(days=14):
                open_days = []
        except Exception:  # noqa: BLE001 — conservative fallback if calendar unavailable
            open_days = []

        if open_days:
            matured = dates < open_days[-5] if len(open_days) >= 5 else pd.Series(
                False, index=frame.index, dtype=bool,
            )
        else:
            matured = dates <= (cutoff - pd.Timedelta(days=14))
        frame = frame[matured.fillna(False)].copy()
        frame.attrs.update({
            "direction_history_prepared": True,
            "direction_history_input_count": history_input_count,
            "direction_history_mature_count": int(len(frame)),
            "direction_history_as_of": cutoff.strftime("%Y-%m-%d"),
            "research_universe": universe,
        })
        return frame

    @staticmethod
    def directional_forecast(
        code: str,
        score: float | None,
        history: pd.DataFrame | None,
        *,
        require_exact_contract: bool = False,
        score_contract_version: str | None = None,
        scorer_manifest_hash: str | None = None,
    ) -> dict:
        """Read-only empirical five-day direction frequencies, never a scorer input."""
        empty = {
            "available": False,
            "up_pct": None,
            "down_pct": None,
            "flat_pct": None,
            "sample_count": 0,
            "basis": "",
            "direction_hit_pct": None,
            "message": "历史样本不足，暂不显示五日方向样本频率。",
            "reason": "history_unavailable",
            "identity_filter_applied": bool(require_exact_contract),
            "history_input_count": int(len(history)) if isinstance(history, pd.DataFrame) else 0,
            "identity_input_count": 0,
            "matching_identity_count": 0,
            "mature_matching_count": 0,
            "excluded_count": 0,
            "excluded_by_reason": {},
        }
        if history is None or not isinstance(history, pd.DataFrame) or history.empty:
            return empty
        frame = (
            history
            if history.attrs.get("direction_history_prepared") is True
            else ScoringHealthService.prepare_direction_history(history)
        )
        if frame is None:
            if require_exact_contract:
                required_identity = {"score_contract_version", "scorer_manifest_hash"}
                if not required_identity.issubset(history.columns):
                    count = int(len(history))
                    return {
                        **empty,
                        "reason": "history_identity_columns_missing",
                        "identity_input_count": count,
                        "excluded_count": count,
                        "excluded_by_reason": {"history_identity_columns_missing": count},
                    }
            return empty

        history_input_count = int(frame.attrs.get("direction_history_input_count", len(history)))
        identity_input_count = int(len(frame))
        base = {
            **empty,
            "history_input_count": history_input_count,
            "identity_input_count": identity_input_count,
            "mature_matching_count": 0,
        }
        if frame.empty:
            return {**base, "reason": frame.attrs.get("direction_history_reason", "insufficient_mature_history")}

        matching = frame
        excluded_by_reason: dict[str, int] = {}
        if require_exact_contract:
            current_contract = _clean_cell(score_contract_version)
            current_manifest = _clean_cell(scorer_manifest_hash)
            if not current_contract or not current_manifest:
                count = len(frame)
                return {
                    **base,
                    "reason": "current_score_identity_missing",
                    "excluded_count": count,
                    "excluded_by_reason": {"current_score_identity_missing": count},
                }
            required_identity = {"score_contract_version", "scorer_manifest_hash"}
            if not required_identity.issubset(frame.columns):
                count = len(frame)
                return {
                    **base,
                    "reason": "history_identity_columns_missing",
                    "excluded_count": count,
                    "excluded_by_reason": {"history_identity_columns_missing": count},
                }

            keep = []
            for _, row in frame.iterrows():
                row_contract = _clean_cell(row.get("score_contract_version"))
                row_manifest = _clean_cell(row.get("scorer_manifest_hash"))
                if not row_contract and not row_manifest:
                    reason = "history_both_identity_fields_missing"
                elif not row_contract:
                    reason = "history_score_contract_version_missing"
                elif not row_manifest:
                    reason = "history_scorer_manifest_hash_missing"
                elif row_contract != current_contract or row_manifest != current_manifest:
                    reason = "score_identity_mismatch"
                else:
                    reason = ""
                keep.append(not reason)
                if reason:
                    excluded_by_reason[reason] = excluded_by_reason.get(reason, 0) + 1
            matching = frame.loc[pd.Series(keep, index=frame.index, dtype=bool)].copy()

        matching_count = int(len(matching))
        base.update({
            "matching_identity_count": matching_count,
            "mature_matching_count": matching_count,
            "excluded_count": int(identity_input_count - matching_count),
            "excluded_by_reason": excluded_by_reason,
        })
        normalized_code = _clean_code(code)
        own = matching[matching["code_norm"] == normalized_code]
        valid_score = score is not None and pd.notna(score) and math.isfinite(float(score))
        if len(own) >= 20:
            sample, basis, required = own, "该股历史回测", 20
        elif not valid_score:
            basis = _direction_source_label(matching)
            return {
                **base,
                "reason": "insufficient_matching_mature_history",
                "sample_count": 0,
                "basis": basis,
            }
        else:
            tier = _tier(float(score))
            peers = matching[matching["score"].map(_tier) == tier]
            research_label = _direction_source_label(peers)
            if research_label:
                research_label += "；"
            if len(peers) < 30:
                return {
                    **base,
                    "reason": "insufficient_matching_mature_history",
                    "sample_count": int(len(peers)),
                    "basis": f"{research_label}{tier}级历史样本",
                }
            sample = peers
            basis = f"{research_label}{tier}级历史回测（非该股专属）"
            required = 30

        returns = sample["return_5d"]
        count = int(len(returns))
        up_count = int((returns > 0).sum())
        down_count = int((returns < 0).sum())
        flat_count = count - up_count - down_count
        dominant = max(up_count, down_count)
        return {
            **base,
            "available": count >= required,
            "up_pct": round(up_count / count * 100, 1),
            "down_pct": round(down_count / count * 100, 1),
            "flat_pct": round(flat_count / count * 100, 1),
            "sample_count": count,
            "basis": basis,
            "direction_hit_pct": round(dominant / count * 100, 1),
            "message": "仅统计查询时点之前已走完5个交易日的历史研判结果；当前研判不使用未来行情，未来走势仅为预测。",
            "reason": None if count >= required else "insufficient_matching_mature_history",
        }

    def health(self, start_date: str | None = None, end_date: str | None = None,
               recent_month: bool = False) -> dict:
        try:
            df, src = self._load_frame()
        except Exception as exc:  # noqa: BLE001 — 读取失败按空态降级
            return {"available": False, "message": f"回测数据读取失败: {exc}"}
        if df is None:
            return {"available": False, "message": "暂无回测数据(SQLite backtest_recommendation 为空,且未找到 backtest_rebuilt_*.csv 或 backtest/recommendations.csv)"}
        required = {"report_date", "score", "return_5d"}
        if df.empty or not required.issubset(df.columns):
            return {"available": False, "message": "回测数据缺少必需列(report_date/score/return_5d)"}

        df, universe = _filter_current_research_universe(df)
        if df.empty:
            return {
                "available": False,
                "message": "当前沪深主板非 ST 股票池内没有可用回测记录。",
                "file": src["file"],
                "source": src["source"],
                "universe": universe,
            }
        df["score"] = pd.to_numeric(df["score"], errors="coerce")
        df["return_5d"] = pd.to_numeric(df["return_5d"], errors="coerce")
        if "quant_score" in df.columns:
            df["quant_score"] = pd.to_numeric(df["quant_score"], errors="coerce")
        else:
            df["quant_score"] = pd.NA
        df = df[df["score"].notna()]
        if df.empty:
            return {"available": False, "message": "回测数据无有效评分行"}
        df["tier"] = df["score"].apply(_tier)
        df["degraded"] = (df["quant_score"].fillna(-1) == 0) | (df["score"] < 50)

        df["report_date"] = df["report_date"].astype(str)
        df["_report_dt"] = pd.to_datetime(df["report_date"], errors="coerce")
        # 报告同口径块在任何用户区间过滤之前、按全量数据计算(口径固定,便于对数)
        report_window = _report_window_block(df)
        all_dates = sorted(str(d) for d in df["report_date"].dropna().unique())
        all_valid_dates = df["_report_dt"].dropna()
        requested_start = pd.to_datetime(start_date, errors="coerce") if start_date else pd.NaT
        requested_end = pd.to_datetime(end_date, errors="coerce") if end_date else pd.NaT
        filter_start = requested_start if pd.notna(requested_start) else None
        filter_end = requested_end if pd.notna(requested_end) else None
        if recent_month and filter_start is None and filter_end is None and not all_valid_dates.empty:
            filter_end = all_valid_dates.max()
            filter_start = filter_end - pd.Timedelta(days=RECENT_MONTH_DAYS)

        filtered_by_range = filter_start is not None or filter_end is not None
        explicit_range = (start_date is not None or end_date is not None)
        if filter_start is not None:
            df = df[df["_report_dt"].notna() & (df["_report_dt"] >= filter_start)]
        if filter_end is not None:
            df = df[df["_report_dt"].notna() & (df["_report_dt"] <= filter_end)]
        if df.empty:
            return {
                "available": False,
                "message": "所选区间无有效回测样本",
                "file": src["file"],
                "source": src["source"],
                "available_date_range": {
                    "start": all_dates[0] if all_dates else None,
                    "end": all_dates[-1] if all_dates else None,
                    "days": len(all_dates),
                },
                "filter": {
                    "start_date": filter_start.strftime("%Y-%m-%d") if filter_start is not None else "",
                    "end_date": filter_end.strftime("%Y-%m-%d") if filter_end is not None else "",
                    "window": "recent_month" if recent_month else "custom",
                },
                "universe": universe,
            }
        dates = sorted(str(d) for d in df["report_date"].dropna().unique())
        valid_dates = df["_report_dt"].dropna()
        if filtered_by_range:
            recent = df
        elif not valid_dates.empty:
            recent_start = valid_dates.max() - pd.Timedelta(days=RECENT_MONTH_DAYS)
            recent = df[df["_report_dt"].notna() & (df["_report_dt"] >= recent_start)]
        else:
            recent_dates = set(dates[-RECENT_DAYS:])
            recent = df[df["report_date"].isin(recent_dates)]

        tiers = []
        for tier in TIER_ORDER:
            tiers.append({
                "tier": tier,
                "full": _stats(df[df["tier"] == tier]),
                "recent": _stats(recent[recent["tier"] == tier]),
            })

        b_recent = _stats(recent[recent["tier"] == "B"])
        b_recent_wr = b_recent.get("win_rate")
        degraded_count = int(df["degraded"].sum())
        recent_degraded = int(recent["degraded"].sum()) if len(recent) else 0

        def _daily(frame: pd.DataFrame) -> list[dict]:
            rows = []
            for date, group in frame.groupby(frame["report_date"].astype(str), sort=True):
                stats = _stats(group)
                displayable = stats["evaluable"] >= MIN_METRIC_DISPLAY_SAMPLES
                avg_return = stats["avg_return"] if displayable else None
                rows.append({
                    "date": date,
                    "n": stats["n"],
                    "evaluable": stats["evaluable"],
                    "win_rate": stats["win_rate"] if displayable else None,
                    "avg_return": avg_return,
                    "annualized_return": (
                        annualize_cycle_return(avg_return)
                        if displayable and stats["evaluable"] >= MIN_ANNUALIZATION_STOCK_SAMPLES
                        else None
                    ),
                    "avg_score": round(float(group["score"].mean()), 2) if len(group) else None,
                })
            # 滚动年化:窗口取最近 RECENT_DAYS 个「报告日」(无样本的空天照样占位,
            # 旧值不会因为中间空天而赖在窗口里),窗口内按可评估样本数加权几何链乘。
            # 当日 5 日收益尚未走完时不出数,否则前端会把上一日的陈旧值画成假平线。
            for index, row in enumerate(rows):
                row["rolling_annualized_return"] = _rolling_annualized_return(rows, index)
            return rows

        ranked_recent = recent[recent["return_5d"].notna()].copy()
        ranked_recent["_code_sort"] = ranked_recent["code"].map(_clean_code)
        unique_codes = int(ranked_recent["_code_sort"].replace("", pd.NA).dropna().nunique())
        if unique_codes < 2:
            # A single symbol cannot honestly be both a contributor and a drag.
            top_rows = ranked_recent.iloc[0:0]
            lag_rows = ranked_recent.iloc[0:0]
        else:
            side_size = min(8, max(1, unique_codes // 2))
            best_by_code = ranked_recent.sort_values("return_5d", ascending=False).drop_duplicates("_code_sort")
            top_rows = best_by_code.head(side_size)
            top_codes = set(top_rows["_code_sort"])
            worst_by_code = ranked_recent.sort_values("return_5d", ascending=True).drop_duplicates("_code_sort")
            lag_rows = worst_by_code[~worst_by_code["_code_sort"].isin(top_codes)].head(side_size)

        def _sample_rows(frame: pd.DataFrame) -> list[dict]:
            out = []
            for _, row in frame.iterrows():
                code = _clean_code(row.get("code"))
                name = _clean_cell(row.get("name"))
                out.append({
                    "date": str(row.get("report_date") or ""),
                    "code": code,
                    "name": name or code,
                    "score": round(float(row.get("score")), 2) if pd.notna(row.get("score")) else None,
                    "tier": str(row.get("tier") or ""),
                    "return_5d": round(float(row.get("return_5d")), 4) if pd.notna(row.get("return_5d")) else None,
                })
            return out

        return {
            "available": True,
            "file": src["file"],
            "path": src["path"],
            "source": src["source"],
            "universe": universe,
            "available_date_range": {
                "start": all_dates[0] if all_dates else None,
                "end": all_dates[-1] if all_dates else None,
                "days": len(all_dates),
            },
            "date_range": {
                "start": dates[0] if dates else None,
                "end": dates[-1] if dates else None,
                "days": len(dates),
            },
            "recent_window_days": int(recent["report_date"].nunique()) if len(recent) else 0,
            "recent_window_label": "所选区间" if explicit_range else "最近1个月",
            "rolling_window_days": RECENT_DAYS,
            "filter": {
                "start_date": filter_start.strftime("%Y-%m-%d") if filter_start is not None else "",
                "end_date": filter_end.strftime("%Y-%m-%d") if filter_end is not None else "",
                "window": "recent_month" if recent_month and start_date is None and end_date is None else ("custom" if filtered_by_range else "all"),
            },
            "total_rows": int(len(df)),
            "baseline": {"full": _stats(df), "recent": _stats(recent)},
            "tiers": tiers,
            "minimum_metric_samples": MIN_METRIC_DISPLAY_SAMPLES,
            "report_window": report_window,
            "degraded": {
                "count": degraded_count,
                "ratio": round(degraded_count / len(df), 4) if len(df) else 0.0,
                "recent_count": recent_degraded,
                "recent_ratio": round(recent_degraded / len(recent), 4) if len(recent) else 0.0,
            },
            "daily": _daily(df),
            "top_recent": _sample_rows(top_rows),
            "lag_recent": _sample_rows(lag_rows),
            "warnings": {
                # B 级近 20 日胜率 < 45% → 退化警示(前端显示徽章)
                "b_tier_recent_degraded": bool(b_recent_wr is not None and b_recent_wr < B_RECENT_WINRATE_WARN),
            },
        }
