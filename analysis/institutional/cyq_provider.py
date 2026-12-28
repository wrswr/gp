"""供应商筹码分布 provider（AkShare/Eastmoney，Tushare 回退）。

读/写 sentiment_cache（cache_type=cyq_em, identifier=ts_code, TTL 30min）。
产出全市场估算的 90/70 成本区间与获利比例；不代表具体账户的真实持仓成本。
"""
from __future__ import annotations

import logging
import re
import time
import datetime as dt

import pandas as pd

from analysis.institutional.base import BaseProvider, ProviderResult, humanize_unavailable
from data_store import sentiment_repo, sync_log_repo
from data_store.akshare_adapter import AkshareUnavailable
from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

logger = logging.getLogger(__name__)

_CACHE_TYPE = "cyq_em"
_TTL_SECONDS = 30 * 60


def _f(v) -> float | None:
    try:
        if v is None:
            return None
        f = float(v)
        return f if f == f else None  # NaN -> None
    except (TypeError, ValueError):
        return None


def _pct(v) -> float | None:
    """获利比例/集中度在 akshare cyq_em 中为 0–1 小数；统一转成百分数。"""
    f = _f(v)
    if f is None:
        return None
    return round(f * 100, 2) if abs(f) <= 1.5 else round(f, 2)


class CyqProvider(BaseProvider):
    def __init__(self, akshare_adapter):
        self._adapter = akshare_adapter
        self._last_error: str | None = None

    def _cache_get(self, ts_code: str):
        # sentiment_cache 仅作加速，读失败不应拖垮在线取数。
        try:
            return sentiment_repo.get(_CACHE_TYPE, ts_code)
        except Exception:  # noqa: BLE001
            return None

    def _cache_set(self, ts_code: str, data: dict) -> None:
        try:
            sentiment_repo.set_(_CACHE_TYPE, data, ts_code)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _latest_completed_session_date() -> str | None:
        """Return the most recent locally verified, fully closed A-share session."""
        try:
            from zoneinfo import ZoneInfo
            from data_store.official_calendar import calendar_rows

            now = dt.datetime.now(ZoneInfo("Asia/Shanghai"))
            today = now.date()
            rows, _ = calendar_rows((today - dt.timedelta(days=45)).isoformat(), today.isoformat())
            if not rows:
                return None
            today_key = today.strftime("%Y%m%d")
            include_today = now.time() >= dt.time(15, 5)
            completed = [day for day, is_open in rows if is_open and (day < today_key or include_today)]
            if not completed:
                return None
            key = completed[-1]
            return f"{key[:4]}-{key[4:6]}-{key[6:8]}"
        except Exception:  # fail closed when the local calendar cannot be verified
            return None

    def _snapshot_staleness_reason(self, data_as_of: object) -> str | None:
        value = str(data_as_of or "").strip()
        if len(value) >= 10:
            value = value[:10]
        elif len(value) == 8 and value.isdigit():
            value = f"{value[:4]}-{value[4:6]}-{value[6:8]}"
        try:
            parsed = dt.date.fromisoformat(value)
        except (TypeError, ValueError):
            return "供应商筹码快照未提供可核验的数据日期"
        expected = self._latest_completed_session_date()
        if not expected:
            return "本地官方交易日历无法确认最新完整交易日，筹码快照暂不作为当前数据"
        if parsed.isoformat() != expected:
            return f"供应商筹码数据日 {parsed.isoformat()} 与最新完整交易日 {expected} 不一致"
        return None

    @staticmethod
    def _safe_sync_error(value: object) -> str:
        text = str(value or "").strip()
        text = re.sub(
            r"(?i)(api[_-]?key|access[_-]?token|token|password|passwd|secret)\s*[:=]\s*[^&\s,;]+",
            r"\1=[redacted]",
            text,
        )
        text = re.sub(r"(?i)(bearer\s+)[^\s,;]+", r"\1[redacted]", text)
        text = re.sub(
            r"(?i)([?&](?:key|token|api_key|access_token)=)[^&\s]+",
            r"\1[redacted]",
            text,
        )
        return text[:500]

    def _summarize(self, df) -> dict | None:
        """把 stock_cyq_em 表归一化成精简快照 + 近 30 日趋势。"""
        if df is None or getattr(df, "empty", True):
            return None
        date_col = "日期" if "日期" in df.columns else df.columns[0]
        ordered = df.copy()
        ordered["_cyq_parsed_date"] = pd.to_datetime(ordered[date_col], errors="coerce")
        ordered = ordered.loc[ordered["_cyq_parsed_date"].notna()]
        if ordered.empty:
            return None
        ordered = ordered.sort_values("_cyq_parsed_date", kind="stable")
        ordered = ordered.drop_duplicates("_cyq_parsed_date", keep="last")
        latest = ordered.iloc[-1]
        data = {
            "as_of": latest.get("_cyq_parsed_date").date().isoformat(),
            "profit_ratio_pct": _pct(latest.get("获利比例")),
            "avg_cost": _f(latest.get("平均成本")),
            "concentration_90_pct": _pct(latest.get("90集中度")),
            "concentration_70_pct": _pct(latest.get("70集中度")),
            "cost_90_low": _f(latest.get("90成本-低")),
            "cost_90_high": _f(latest.get("90成本-高")),
            "cost_70_low": _f(latest.get("70成本-低")),
            "cost_70_high": _f(latest.get("70成本-高")),
        }
        trend = []
        for _, r in ordered.tail(30).iterrows():
            trend.append({
                "date": r.get("_cyq_parsed_date").date().isoformat(),
                "profit_ratio_pct": _pct(r.get("获利比例")),
                "concentration_90_pct": _pct(r.get("90集中度")),
            })
        data["trend_30d"] = trend
        return data

    def _summarize_tushare(self, df) -> dict | None:
        """把 Tushare cyq_perf 归一化成与 akshare 一致的快照 + 近 30 日趋势。

        cyq_perf 给的是成本分位（cost_5/15/50/85/95pct，单位元）与 winner_rate(0–100)，
        没有现成「集中度」字段——按通用筹码集中度公式 (高位-低位)/(高位+低位) 估算
        （值越小越集中）。winner_rate 即获利比例。
        """
        if df is None or getattr(df, "empty", True):
            return None
        df = df.sort_values("trade_date").reset_index(drop=True)

        def _conc(low, high):
            lo, hi = _f(low), _f(high)
            if lo is None or hi is None or (lo + hi) == 0:
                return None
            return round(abs(hi - lo) / (hi + lo) * 100, 2)

        latest = df.iloc[-1]
        data = {
            "as_of": tushare_client.yyyymmdd_to_iso(latest.get("trade_date")),
            "profit_ratio_pct": _f(latest.get("winner_rate")),
            "avg_cost": _f(latest.get("weight_avg")),
            "concentration_90_pct": _conc(latest.get("cost_5pct"), latest.get("cost_95pct")),
            "concentration_70_pct": _conc(latest.get("cost_15pct"), latest.get("cost_85pct")),
            "cost_90_low": _f(latest.get("cost_5pct")),
            "cost_90_high": _f(latest.get("cost_95pct")),
            "cost_70_low": _f(latest.get("cost_15pct")),
            "cost_70_high": _f(latest.get("cost_85pct")),
        }
        trend = []
        for r in df.tail(30).itertuples(index=False):
            trend.append({
                "date": tushare_client.yyyymmdd_to_iso(getattr(r, "trade_date", "")),
                "profit_ratio_pct": _f(getattr(r, "winner_rate", None)),
                "concentration_90_pct": _conc(getattr(r, "cost_5pct", None), getattr(r, "cost_95pct", None)),
            })
        data["trend_30d"] = trend
        return data

    def _fetch_tushare(self, ts_code: str) -> dict | None:
        pro = None  # Tushare removed
        if pro is None:
            self._last_error = (
                "Tushare Pro 未初始化（可能未启用、未配置有效 Token 或依赖不可用）；"
                "未发起 cyq_perf 请求"
            )
            return None
        try:
            df = pro.cyq_perf(ts_code=tushare_client.to_ts_code(ts_code), limit=60)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"Tushare cyq_perf 请求失败：{exc}"
            logger.warning("tushare cyq fetch failed for %s: %s", ts_code, exc)
            return None
        data = self._summarize_tushare(df)
        if data is None:
            self._last_error = "Tushare cyq_perf 已请求但没有返回可用的该股筹码记录"
        return data

    def get(self, ts_code: str, allow_fetch: bool = True, **kwargs) -> ProviderResult:
        self._last_error = None
        # Cache and sync rows are stored under the canonical TuShare code, while
        # the page orchestrator commonly calls providers with a bare six-digit
        # code. Normalize before every cache/sync lookup so adapter snapshots
        # written by the collector are visible to page reads.
        ts_code = tushare_client.to_ts_code(ts_code)
        symbol = ts_code.split(".")[0]

        # The cache is shared by the provider chain. Read it only when at least
        # one possible origin is authorized, then admit it only if its recorded
        # source is authorized. A blocked fallback must not suppress a valid
        # cache from the independent primary source, and unknown provenance is
        # never treated as permission to consume the payload.
        source_access: dict[str, tuple[bool, str | None]] = {}
        for source_id in ("eastmoney", "tushare_pro"):
            try:
                require_source_rights(
                    source_id, "sentiment", "current_review", frequency="snapshot",
                )
                source_access[source_id] = (True, None)
            except SourceRightsBlocked as exc:
                source_access[source_id] = (False, str(exc))
            except Exception as exc:  # fail closed on malformed policy too
                source_access[source_id] = (False, str(exc))

        any_source_allowed = any(allowed for allowed, _reason in source_access.values())
        cache_candidate = self._cache_get(ts_code) if any_source_allowed else None
        cache_source_aliases = {
            "eastmoney_stock_cyq_em": "eastmoney",
            "tushare_cyq_perf": "tushare_pro",
        }
        cached_source = cache_source_aliases.get(
            str((cache_candidate or ({}, 0))[0].get("data_source") or "").strip().lower()
        )
        cached = (
            cache_candidate
            if cached_source and source_access.get(cached_source, (False, None))[0]
            else None
        )

        cached_freshness_reason = self._snapshot_staleness_reason(cached[0].get("as_of")) if cached else None
        if cached and (time.time() - cached[1]) < _TTL_SECONDS and not cached_freshness_reason:
            return ProviderResult(
                data=cached[0], data_status="fresh",
                last_updated=cached[0].get("as_of"),
            )

        data = None
        source = ""
        eastmoney_error: str | None = None
        tushare_error: str | None = None
        if allow_fetch:
            eastmoney_allowed, eastmoney_reason = source_access["eastmoney"]
            if eastmoney_allowed:
                try:
                    df = self._adapter.fetch("cyq", symbol=symbol)
                    data = self._summarize(df)
                    source = "eastmoney_stock_cyq_em"
                except AkshareUnavailable as exc:
                    eastmoney_error = str(exc)
                    self._last_error = eastmoney_error
            else:
                eastmoney_error = eastmoney_reason
                self._last_error = eastmoney_reason

        if data is None and allow_fetch:
            # akshare 不可达（本机 push2his 常断）→ Tushare cyq_perf 回退
            tushare_allowed, tushare_reason = source_access["tushare_pro"]
            if tushare_allowed:
                data = self._fetch_tushare(ts_code)
                if data is not None:
                    source = "tushare_cyq_perf"
                else:
                    tushare_error = self._last_error
            else:
                # Keep the fallback's real blocker separate from the first
                # source's network failure; otherwise the UI repeats the
                # Eastmoney error as if Tushare had failed for the same reason.
                tushare_error = f"来源权限未通过：{tushare_reason}"

        if data is None:
            # 取数失败：有旧缓存就降级返回 stale，比整体 unavailable 更有用。
            if cached:
                if not allow_fetch:
                    reason = (
                        f"本地供应商筹码快照日期不满足当前研判：{cached_freshness_reason}"
                        if cached_freshness_reason else "本页采用本地快照模式；此快照已过时"
                    )
                elif cached_freshness_reason:
                    failures = []
                    if allow_fetch:
                        eastmoney_allowed, eastmoney_reason = source_access["eastmoney"]
                        if eastmoney_error:
                            failures.append(
                                "Eastmoney：" + humanize_unavailable(
                                    "筹码分布", self._safe_sync_error(eastmoney_error),
                                )
                            )
                        elif not eastmoney_allowed:
                            failures.append(
                                "Eastmoney：来源权限未通过："
                                + self._safe_sync_error(eastmoney_reason)
                            )
                        tushare_allowed, tushare_reason = source_access["tushare_pro"]
                        if tushare_error:
                            failures.append(
                                "Tushare Pro：" + humanize_unavailable(
                                    "筹码分布", self._safe_sync_error(tushare_error),
                                )
                            )
                        elif not tushare_allowed:
                            failures.append(
                                "Tushare Pro：来源权限未通过："
                                + self._safe_sync_error(tushare_reason)
                            )
                    if not failures:
                        failures.append(
                            humanize_unavailable("筹码分布", self._safe_sync_error(self._last_error))
                        )
                    reason = (
                        f"供应商筹码快照日期不满足当前研判：{cached_freshness_reason}；"
                        f"上游更新失败：{'；'.join(failures)}"
                    )
                else:
                    reason = humanize_unavailable("筹码分布", self._last_error)
                return ProviderResult(
                    data=cached[0], data_status="stale",
                    last_updated=cached[0].get("as_of"),
                    reason=reason,
                )
            if not allow_fetch and not any_source_allowed:
                denied = "；".join(
                    f"{source_id}: {reason}"
                    for source_id, (allowed, reason) in source_access.items()
                    if not allowed and reason
                )
                return ProviderResult.unavailable(
                    reason=f"筹码分布：来源权限未通过，且未读取共享缓存。{denied}"
                )
            if allow_fetch and not any(allowed for allowed, _reason in source_access.values()):
                denied = "；".join(
                    f"{source_id}: {reason}"
                    for source_id, (allowed, reason) in source_access.items()
                    if not allowed and reason
                )
                return ProviderResult.unavailable(
                    reason=f"筹码分布：来源权限未通过，未访问上游或共享缓存。{denied}"
                )
            if not allow_fetch and cache_candidate and not cached:
                if not cached_source:
                    cache_reason = "共享缓存存在但缺少可识别的 data_source 来源标记"
                else:
                    denied_reason = source_access.get(cached_source, (False, "权限未确认"))[1]
                    cache_reason = f"共享缓存来源 {cached_source} 当前未获准：{denied_reason}"
                return ProviderResult.unavailable(
                    reason=f"本页采用本地快照模式；发现筹码缓存但因来源/权限无法核验而拒绝使用。{cache_reason}"
                )
            if allow_fetch and (self._last_error or tushare_error):
                eastmoney_allowed, eastmoney_reason = source_access["eastmoney"]
                eastmoney_status = (
                    "权限阻止：" + str(eastmoney_reason)
                    if not eastmoney_allowed else (eastmoney_error or "未取得可用筹码快照")
                )
                fallback_status = tushare_error or "未取得可用 Tushare 筹码快照"
                return ProviderResult.unavailable(
                    reason=(
                        "筹码分布多源获取未完成；Eastmoney："
                        f"{eastmoney_status}；Tushare Pro：{fallback_status}"
                    )
                )
            if not allow_fetch:
                latest_sync = sync_log_repo.latest("cyq", ts_code)
                if latest_sync:
                    ran_at = str(latest_sync.get("ran_at") or "时间未知")
                    sync_status = str(latest_sync.get("status") or "unknown")
                    if sync_status == "failed":
                        detail = self._safe_sync_error(latest_sync.get("error"))
                        detail = detail or "采集失败原因未记录"
                        reason = (
                            "本页采用本地快照模式；当前无供应商筹码快照。"
                            f"最近一次适配器采集于 {ran_at} 失败：{detail}"
                        )
                    elif sync_status == "ok":
                        reason = (
                            "本页采用本地快照模式；当前无供应商筹码快照。"
                            f"采集日志在 {ran_at} 记为成功（rows={latest_sync.get('rows')}），"
                            "但对应缓存不存在，需核对采集与页面读取链路。"
                        )
                    else:
                        reason = (
                            "本页采用本地快照模式；当前无供应商筹码快照。"
                            f"最近一次适配器采集于 {ran_at} 状态为 {sync_status}。"
                        )
                else:
                    reason = "本页采用本地快照模式；尚无该股筹码适配器采集记录和供应商快照。"
            else:
                reason = humanize_unavailable("筹码分布", self._last_error)
            return ProviderResult.unavailable(reason=reason)

        data.setdefault("data_source", source or "unknown")
        data.setdefault("retrieved_at", dt.datetime.now().astimezone().isoformat(timespec="seconds"))
        self._cache_set(ts_code, data)
        freshness_reason = self._snapshot_staleness_reason(data.get("as_of"))
        if freshness_reason:
            return ProviderResult(
                data=data, data_status="stale", last_updated=data.get("as_of"),
                reason=freshness_reason,
            )
        return ProviderResult(
            data=data, data_status="fresh", last_updated=data.get("as_of"),
        )

class _RemovedTushareCompat:
    @staticmethod
    def to_ts_code(code: str) -> str:
        c = "".join(ch for ch in str(code or "") if ch.isdigit()).zfill(6)
        return f"{c}.SH" if c.startswith(("6", "9")) else (f"{c}.BJ" if c.startswith(("4", "8", "92")) else f"{c}.SZ")
    @staticmethod
    def yyyymmdd_to_iso(raw: str) -> str:
        s = str(raw or "").strip()
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s[:10]
    @staticmethod
    def text_field(row, key: str, default: str = "") -> str:
        return str((row.get(key) if hasattr(row, "get") else getattr(row, key, default)) or default).strip()
    @staticmethod
    def recent_trade_dates(*_a, **_k): return []
    @staticmethod
    def get_pro(): return None
tushare_client = _RemovedTushareCompat()
