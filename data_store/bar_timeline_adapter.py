"""Default exchange-bar timeline resolution with explicit fail-closed evidence.

The isolated application currently has a trade-day calendar, but it does not
have a point-in-time, security-level suspension/resumption history or an
authoritative completed-minute-bar watermark.  A weekday/calendar lookup alone
cannot establish which 5-minute bars should exist for an individual security.
This adapter therefore reports the missing evidence and never labels a guessed
timeline as trusted.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TimelineResolution:
    state: str
    reason: str
    source: str | None = None
    version: str | None = None
    keys: tuple[str, ...] = ()
    as_of: str | None = None


class StockBarTimelineAdapter:
    """Resolve an instrument timeline only when every required evidence source exists."""

    def __init__(self, *, calendar_repository: Any = None, suspension_repository: Any = None,
                 watermark_repository: Any = None):
        self.calendar_repository = calendar_repository
        self.suspension_repository = suspension_repository
        self.watermark_repository = watermark_repository

    def resolve(self, code: str, period: str, limit: int) -> TimelineResolution:
        missing = []
        if self.calendar_repository is None:
            missing.append("交易日历仓储")
        if self.suspension_repository is None:
            missing.append("证券级停复牌历史")
        if self.watermark_repository is None:
            missing.append("已完成分钟K权威水位")
        if missing:
            return TimelineResolution(
                state="unknown",
                reason="缺少" + "、".join(missing) + "；不以工作日推测或缓存尾部推算期望K线。",
            )

        # Repositories must expose this explicit PIT contract. Do not infer a
        # schema/API from legacy day-only calendar tables.
        resolver = getattr(self.calendar_repository, "resolve_stock_bar_timeline", None)
        if not callable(resolver):
            return TimelineResolution(
                state="unknown",
                reason="日历仓储未实现证券级 PIT 时间轴合同。",
            )
        try:
            result = resolver(
                code=str(code).zfill(6), period=str(period), limit=int(limit),
                suspension_repository=self.suspension_repository,
                watermark_repository=self.watermark_repository,
            )
        except Exception as exc:
            return TimelineResolution(state="unknown", reason=f"权威时间轴解析失败：{type(exc).__name__}。")
        if not isinstance(result, dict):
            return TimelineResolution(state="unknown", reason="权威时间轴合同返回格式未知。")
        keys = result.get("keys")
        source = str(result.get("source") or "").strip()
        version = str(result.get("version") or "").strip()
        from data_store.kline_range_contract import normalize_bar_key

        as_of = normalize_bar_key(result.get("as_of"))
        if (result.get("trusted") is not True or not isinstance(keys, (list, tuple))
                or not keys or not source or not version):
            return TimelineResolution(state="unknown", reason="时间轴缺少可信标记、键或版本；拒绝推测。",
                                      source=source or None, version=version or None)
        if as_of is None:
            return TimelineResolution(state="unknown", reason="权威时间轴缺少可核验 as_of 水位；拒绝推测。",
                                      source=source, version=version)
        normalized_keys = tuple(normalize_bar_key(key) for key in keys)
        if (any(key is None for key in normalized_keys)
                or tuple(sorted(normalized_keys)) != normalized_keys
                or len(set(normalized_keys)) != len(normalized_keys)
                or any(key > as_of for key in normalized_keys if key is not None)):
            return TimelineResolution(state="unknown", reason="时间轴键无效、乱序、重复或晚于 as_of 水位。",
                                      source=source, version=version)
        return TimelineResolution(state="trusted", reason="权威证券级 PIT 时间轴已解析。",
                                  source=source, version=version,
                                  keys=tuple(key for key in normalized_keys if key is not None), as_of=as_of)

    def __call__(self, code: str, period: str, limit: int):
        """StockKlineService callback; only a validated authoritative timeline passes."""
        from data_store.kline_range_contract import TrustedBarTimeline

        resolution = self.resolve(code, period, limit)
        if resolution.state != "trusted":
            return None
        return TrustedBarTimeline(resolution.keys, resolution.source or "unknown",
                                  resolution.version or "unknown", trusted=True, as_of=resolution.as_of)
