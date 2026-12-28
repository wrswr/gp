"""机构调研 provider.

AkShare stock_jgdy_detail_em supplies market-wide dated events through the E2
backfill. Tushare stk_surv is a single-stock fallback. Rows without an explicit
survey date, stock code, and participating organization are rejected; this
provider never manufactures a label to make an incomplete row look usable.
"""
from __future__ import annotations

import datetime as _dt
import logging
from zoneinfo import ZoneInfo

from analysis.institutional.base import BaseProvider, ProviderResult
from data_store import sentiment_repo, survey_repo
from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights
from data_store.survey_normalization import normalize_eastmoney_rows, normalize_tushare_row

logger = logging.getLogger(__name__)

_COVERAGE_CACHE_TYPE = "jgdy_query_coverage"
_COVERAGE_SCHEMA_VERSION = "jgdy-query-coverage-v1"

class SurveyProvider(BaseProvider):
    def __init__(self, akshare_adapter):
        self._adapter = akshare_adapter
        self._last_error: str | None = None
        self._last_verified_empty_coverage: dict | None = None

    @staticmethod
    def _coverage_payload(since: str, until: str, captured_at: str) -> dict:
        return {
            "schema_version": _COVERAGE_SCHEMA_VERSION,
            "source_contract_version": "eastmoney-jgdy-stock-v1",
            "status": "verified_empty",
            "source_id": "eastmoney",
            "window_start": since,
            "window_end": until,
            "source_ids": ["eastmoney"],
            "captured_at": captured_at,
        }

    @staticmethod
    def _cache_key(ts_code: str) -> str:
        # The page commonly supplies a bare six-digit code, while collector
        # jobs persist Tushare-style codes (e.g. 600460.SH). Use one key for
        # both forms so verified-empty coverage remains visible to the page.
        return tushare_client.to_ts_code(str(ts_code or "").strip().upper())

    def _load_verified_empty_coverage(
        self, ts_code: str, *, since: str, until: str, purpose: str,
    ) -> dict | None:
        """Read same-day source coverage only when its source remains authorized."""
        try:
            require_source_rights(
                "eastmoney", "sentiment", purpose, frequency="snapshot",
            )
            cached = sentiment_repo.get(
                _COVERAGE_CACHE_TYPE, self._cache_key(ts_code),
            )
        except Exception as exc:  # fail closed for either rights or cache errors
            logger.info("survey coverage cache unavailable for %s: %s", ts_code, type(exc).__name__)
            return None
        if not cached or not isinstance(cached[0], dict):
            return None
        payload = cached[0]
        captured_at = str(payload.get("captured_at") or "")
        if (
            payload.get("schema_version") != _COVERAGE_SCHEMA_VERSION
            or payload.get("status") != "verified_empty"
            or payload.get("source_id") != "eastmoney"
            or payload.get("window_start") != since
            or payload.get("window_end") != until
            or not captured_at.startswith(until)
        ):
            return None
        return payload

    def _save_verified_empty_coverage(
        self, ts_code: str, *, since: str, until: str,
    ) -> dict | None:
        captured_at = _dt.datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
        payload = self._coverage_payload(since, until, captured_at)
        try:
            sentiment_repo.set_(
                _COVERAGE_CACHE_TYPE, payload, self._cache_key(ts_code),
            )
        except Exception as exc:  # a successful HTTP response must not mask a failed local write
            logger.exception("Could not persist verified-empty survey coverage for %s", ts_code)
            self._last_error = (
                "东方财富机构调研查询成功且窗口无记录，但本地覆盖状态写入失败："
                f"{type(exc).__name__}"
            )
            return None
        return payload

    def _fetch_eastmoney(
        self, ts_code: str, *, since: str, until: str,
        purpose: str = "current_review",
    ) -> tuple[int, bool]:
        """Fetch one security through the unified adapter; return rows and verified-empty flag."""
        try:
            require_source_rights(
                "eastmoney", "sentiment", purpose, frequency="snapshot",
            )
        except SourceRightsBlocked as exc:
            self._last_error = f"东方财富机构调研来源权限门禁阻止请求：{exc.reason_code}"
            return 0, False
        try:
            df = self._adapter.fetch("jgdy_stock", ts_code, start_date=since)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"东方财富机构调研适配器请求失败：{exc}"
            logger.warning("eastmoney survey failed for %s: %s", ts_code, exc)
            return 0, False

        if df is None or getattr(df, "empty", True):
            self._last_error = f"东方财富机构调研适配器查询成功，{since} 起无记录（verified_empty）"
            coverage = self._save_verified_empty_coverage(
                ts_code, since=since, until=until,
            )
            self._last_verified_empty_coverage = coverage
            return (0, True) if coverage else (0, False)

        rows, rejected = normalize_eastmoney_rows(df, ts_code)
        if rows:
            survey_repo.upsert_rows(rows)
        if rejected:
            self._last_error = (
                f"东方财富机构调研返回 {len(df)} 行，接受 {len(rows)} 行、剔除 {rejected} 行；"
                "剔除项缺少真实参与机构/有效日期/匹配股票代码，未写占位记录"
            )
        elif not rows:
            self._last_error = "东方财富机构调研返回数据中没有可用记录"
        else:
            self._last_error = None
        return len(rows), False

    def _fetch_tushare(self, ts_code: str, *, purpose: str = "current_review") -> int:
        """Tushare stk_surv 单股直拉 → jgdy_detail 落库。"""
        self._last_error = None
        try:
            require_source_rights(
                "tushare_pro", "sentiment", purpose, frequency="snapshot",
            )
        except SourceRightsBlocked as exc:
            self._last_error = f"来源权限门禁阻止 Tushare 机构调研采集：{exc.reason_code}"
            logger.info("survey rights blocked for %s: %s", ts_code, exc.reason_code)
            return 0
        pro = None  # Tushare removed
        if pro is None:
            self._last_error = (
                "Tushare Pro 未初始化（可能未启用、未配置有效 Token 或依赖不可用）；"
                "未发起 stk_surv 请求"
            )
            return 0
        try:
            df = pro.stk_surv(ts_code=tushare_client.to_ts_code(ts_code))
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"Tushare stk_surv 请求失败：{exc}"
            logger.warning("tushare stk_surv failed for %s: %s", ts_code, exc)
            return 0
        if df is None or df.empty:
            self._last_error = "Tushare stk_surv 已请求但没有返回该股调研记录"
            return 0
        rows = []
        rejected = 0
        requested_code = tushare_client.to_ts_code(ts_code)
        for _, r in df.iterrows():
            _t = tushare_client.text_field                      # 缺失文本列是 NaN(float)
            row = r.to_dict()
            normalized = normalize_tushare_row(
                ts_code=_t(row.get("ts_code")),
                survey_date=tushare_client.yyyymmdd_to_iso(_t(row.get("surv_date"))),
                inst_name=_t(row.get("rece_org")),
                reception=_t(row.get("rece_mode")),
                topic=_t(row.get("rece_place")),
                raw_payload=row,
            )
            if not normalized or normalized["ts_code"] != requested_code:
                rejected += 1
                continue
            rows.append(normalized)
        if rows:
            survey_repo.upsert_rows(rows)
            logger.info("tushare stk_surv: saved %d rows for %s", len(rows), ts_code)
        if rejected:
            self._last_error = (
                f"Tushare stk_surv 返回 {len(df)} 行，接受 {len(rows)} 行、剔除 {rejected} 行；"
                "被剔除记录缺有效股票代码、调研日期或真实参与机构名称。"
                "未写入占位记录"
            )
        elif not rows:
            self._last_error = "Tushare stk_surv 返回结果中没有可入库的有效调研事件"
        return len(rows)

    def get(self, ts_code: str, days: int = 90, allow_fetch: bool = True, **kwargs) -> ProviderResult:
        purpose = str(kwargs.get("purpose") or "current_review")
        today = _dt.datetime.now(ZoneInfo("Asia/Shanghai")).date()
        since = (today - _dt.timedelta(days=days)).isoformat()
        self._last_verified_empty_coverage = None
        df = survey_repo.get_by_code(ts_code, since=since, verified_only=True)
        source_status: list[str] = []
        eastmoney_verified_empty = False
        if df.empty and allow_fetch:
            east_rows, east_empty = self._fetch_eastmoney(
                ts_code, since=since, until=today.isoformat(), purpose=purpose,
            )
            eastmoney_verified_empty = east_empty
            source_status.append(
                f"东方财富：{east_rows} 条合格记录" if east_rows else
                ("东方财富：成功查询、窗口内无记录" if east_empty else f"东方财富：{self._last_error}")
            )
            df = survey_repo.get_by_code(ts_code, since=since, verified_only=True)
            if df.empty:
                self._fetch_tushare(ts_code, purpose=purpose)
                source_status.append(f"TuShare：{self._last_error or '已返回记录'}")
                df = survey_repo.get_by_code(ts_code, since=since, verified_only=True)
        if df.empty:
            coverage = self._last_verified_empty_coverage
            if coverage is None and not allow_fetch:
                coverage = self._load_verified_empty_coverage(
                    ts_code, since=since, until=today.isoformat(), purpose=purpose,
                )
            if coverage is not None:
                source_status = source_status or ["东方财富：成功查询、窗口内无记录"]
                return ProviderResult(
                    data={"recent_90d": [], "coverage": coverage},
                    data_status="fresh",
                    last_updated=today.isoformat(),
                    reason=(
                        f"东方财富已核验 {since} 至 {today.isoformat()} 的机构调研窗口，"
                        f"查询时间 {coverage.get('captured_at')}，窗口内无有效记录"
                    ),
                )
            reason = "; ".join(source_status) if source_status else (
                "本页采用本地快照模式；无已核验的近窗机构调研记录"
            )
            return ProviderResult.unavailable(
                reason=f"机构调研：近 {days} 日无已核验记录；{reason}"
            )
        return ProviderResult(
            data={
                "recent_90d": df.to_dict("records"),
                "coverage": {
                    "status": "available",
                    "window_start": since,
                    "window_end": today.isoformat(),
                    "source_ids": sorted(set(df["source_id"].dropna().astype(str))),
                },
            },
            data_status="stale",
            last_updated=str(df["survey_date"].max()),
            reason="; ".join(source_status) or None,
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
