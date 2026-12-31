"""Service-layer wrapper around analysis.StockAnalysisSuite.

Responsibilities:
- Input validation (stock code format)
- JSON shape conformance with spec §5.1 / §5.2
- Stock metadata enrichment (market exchange inference + sector lookup)
- Top-level exception handling so the HTTP handler always gets a dict back
"""

from __future__ import annotations

import datetime as _dt
from zoneinfo import ZoneInfo as _ZoneInfo

_CN_TZ = _ZoneInfo("Asia/Shanghai")

def _cn_now():
    return _dt.datetime.now(_CN_TZ)

import os
import re
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

from analysis.stock_analysis_suite import StockAnalysisSuite
from webui.services.capital_rankings_service import CapitalRankingsService
from data_store.stock_universe import current_stock_universe_rejection, is_st_security_name


# 合法 A 股 6 位代码：深 0 / 创业 3 / 沪 6(含科创 688) / 北交所 8·4·92(920xxx 新代码段)。
_CODE_RE = re.compile(r"^(?:6[0-9]{5}|[03][0-9]{5}|[84][0-9]{5}|92[0-9]{4})$")


def _build_institutional_providers() -> Dict[str, Any]:
    """Build institutional provider instances for StockAnalysisSuite.

    Providers read from SQLite first; on a miss they auto-fetch from akshare
    (free source) and persist, then re-read. lhb/hsgt/holders fetch per-stock;
    survey/fund/cyq fall back to batch importers when no per-stock endpoint exists.
    """
    from analysis.institutional import (
        LhbProvider, HsgtProvider, HoldersProvider,
        SurveyProvider, FundHoldingsProvider, CyqProvider,
        QuantSeatRegistry,
    )
    from data_store.akshare_adapter import AkshareAdapter

    repo_root = Path(__file__).resolve().parents[2]
    registry = QuantSeatRegistry(repo_root / "config" / "quant_seats.json")
    adapter = AkshareAdapter()
    return {
        "lhb": LhbProvider(seat_registry=registry, akshare_adapter=adapter),
        "hsgt": HsgtProvider(akshare_adapter=adapter),
        "holders": HoldersProvider(akshare_adapter=adapter),
        "survey": SurveyProvider(akshare_adapter=adapter),
        "fund": FundHoldingsProvider(akshare_adapter=adapter),
        "cyq": CyqProvider(akshare_adapter=adapter),
    }


_SECTOR_RESOLUTION_CACHE: Dict[str, tuple[float, str, str]] = {}
_SECTOR_RESOLUTION_CACHE_LOCK = threading.Lock()
_SECTOR_RESOLUTION_CACHE_TTL_SECONDS = 6 * 60 * 60


def _resolve_sector(code: str) -> tuple[str, str]:
    """Resolve (sector_name, stock_name) for a code. Cached per process.

    Successful metadata is cached for six hours. Failed lookups are not cached:
    a transient outage must not leave the stock header blank for the process
    lifetime. Try the legacy multi-source resolver after the primary provider.
    """
    normalized = str(code or "").strip()
    now = time.monotonic()
    with _SECTOR_RESOLUTION_CACHE_LOCK:
        cached = _SECTOR_RESOLUTION_CACHE.get(normalized)
        if cached and now - cached[0] < _SECTOR_RESOLUTION_CACHE_TTL_SECONDS:
            return cached[1], cached[2]
    try:
        from analysis.sector_api import (
            get_stock_sector_info,
            get_stock_sector_info_multi_source,
        )

        results = []
        try:
            results.append(get_stock_sector_info(normalized) or {})
        except Exception:  # noqa: BLE001
            pass
        first = results[0] if results else {}
        first_sector = str(first.get("sector_name") or first.get("industry") or "").strip()
        first_name = str(first.get("stock_name") or "").strip()
        invalid_values = {"", "未知", "N/A", "NA", "nan", "None", "—"}
        if first_sector in invalid_values or first_name in invalid_values:
            try:
                results.append(get_stock_sector_info_multi_source(normalized) or {})
            except Exception:  # noqa: BLE001
                pass

        sector = next((
            str(result.get("sector_name") or result.get("industry") or "").strip()
            for result in results
            if str(result.get("sector_name") or result.get("industry") or "").strip()
            not in invalid_values
        ), "—")
        stock_name = next((
            str(result.get("stock_name") or "").strip()
            for result in results
            if str(result.get("stock_name") or "").strip()
            not in invalid_values
        ), "")
        if sector != "—" or stock_name:
            with _SECTOR_RESOLUTION_CACHE_LOCK:
                _SECTOR_RESOLUTION_CACHE[normalized] = (time.monotonic(), sector, stock_name)
        return sector, stock_name
    except Exception:  # noqa: BLE001
        return "—", ""


def _resolve_local_sector(code: str, *, as_of: Optional[str] = None) -> str:
    """Read the latest rights-allowed, date-bounded local industry snapshot.

    The review page can run with online enrichment disabled. In that mode use
    the imported PingAn classification snapshot when it is authorized; never
    trigger an online lookup or fall back to an undated current classification.
    """
    try:
        cutoff = str(as_of or StockAnalysisSuite._expected_latest_trading_day()).strip()[:10]
        from data_store.connection import get_conn
        from data_store.source_rights_gate import require_source_rights

        require_source_rights(
            "pingan_terminal", "sector_classification", "current_review", frequency="1d",
        )
        conn = get_conn()
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='pingan_industry_mapping_snapshot'"
        ).fetchone()
        if not exists:
            return "—"
        snapshot = conn.execute(
            """SELECT snapshot_date, source_file_sha256
                 FROM pingan_industry_mapping_snapshot
                WHERE snapshot_date <= ?
                ORDER BY snapshot_date DESC, imported_at DESC, source_file_sha256 DESC
                LIMIT 1""",
            (cutoff,),
        ).fetchone()
        if not snapshot:
            return "—"
        row = conn.execute(
            """SELECT industry FROM pingan_industry_mapping_snapshot
                WHERE snapshot_date=? AND source_file_sha256=? AND code=?
                LIMIT 1""",
            (snapshot[0], snapshot[1], str(code).strip()),
        ).fetchone()
        industry = str(row[0] or "").strip() if row else ""
        return industry or "—"
    except Exception:  # noqa: BLE001 - missing local mapping stays explicit
        return "—"


@lru_cache(maxsize=4096)
def _resolve_boards(code: str) -> tuple[str, ...]:
    """Resolve the stock's associated boards (industry + concepts). Cached per process.

    Returns () on failure; the header then degrades to the single sector / placeholder.
    """
    try:
        from analysis.sector_api import get_stock_boards

        return tuple(get_stock_boards(code))
    except Exception:  # noqa: BLE001
        return ()


def star_orbit_repo_rings_for(boards, star_orbit_repo) -> list:
    """从星轨图谱里找出包含这些板块的概念环。失败返回 []。"""
    try:
        names = {b.get("name") for b in (boards or []) if b.get("name")}
        m = star_orbit_repo.get_map() or {}
        out = []
        for ring in m.get("rings", []):
            concepts = [b.get("board_name") for b in ring.get("boards", [])]
            if names & set(concepts):
                out.append({"ring": ring.get("name"), "concepts": concepts})
        return out
    except Exception:  # noqa: BLE001
        return []



class StockSuiteService:
    def __init__(self, orchestrator: Optional[StockAnalysisSuite] = None) -> None:
        if orchestrator:
            self._suite = orchestrator
            self._page_auto_fetch = None
        else:
            raw_auto_fetch = os.getenv("LUMO_PAGE_AUTO_FETCH", "1").strip().lower()
            self._page_auto_fetch = raw_auto_fetch in {"1", "true", "yes", "on"}
            self._suite = StockAnalysisSuite(
                institutional_providers=_build_institutional_providers(),
                auto_fetch=self._page_auto_fetch,
            )
        # AI 解读异步任务表（按代码）。DeepSeek 推理模型单次耗时可达 ~100s，远超 WKWebView
        # 对单个 fetch 的 ~60s 强制超时，因此改为「后台线程跑 + 前端轮询」。不复用 JOB_SERVICE：
        # 那会触发全局 jobLocked() 把机会挖掘/批量分析按钮锁死整整 100s。状态仅存内存、按代码覆盖。
        self._ai_jobs: Dict[str, Dict[str, Any]] = {}
        self._ai_lock = threading.Lock()
        # 关联热点新闻异步刷新任务表（按代码，仅内存）。读路径零联网，刷新走后台线程。
        self._related_jobs: Dict[str, Dict[str, Any]] = {}
        self._related_lock = threading.Lock()
        self._capital_rankings = CapitalRankingsService()

    def _validate_code(self, code: str, name: str = "") -> str:
        cleaned = (code or "").strip()
        if not cleaned or not _CODE_RE.match(cleaned):
            raise ValueError(f"invalid stock code: {code!r}")
        if current_stock_universe_rejection(cleaned, name):
            raise ValueError("暂无此股票信息（非沪深主板或 ST）")
        return cleaned

    def _stock_meta(self, code: str, name: str) -> Dict[str, Any]:
        market = "XSHE" if code.startswith(("0", "3")) else "XSHG"
        if self._page_auto_fetch is False:
            sector, resolved_name, boards = _resolve_local_sector(code), "", []
        else:
            sector, resolved_name = _resolve_sector(code)
            boards = list(_resolve_boards(code))
        return {
            "code": code,
            "name": name or resolved_name or "",
            "sector": sector,
            "boards": boards,
            "market": market,
        }

    def get_suite(
        self,
        code: str,
        name: str = "",
        force_refresh: bool = False,
        current_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        code = self._validate_code(code, name)
        meta = self._stock_meta(code, name)
        now = _cn_now().isoformat(timespec="seconds")
        if is_st_security_name(meta.get("name")):
            return {
                "success": False,
                "error": "暂无此股票信息（非沪深主板或 ST）",
                "stock": meta,
                "generated_at": now,
            }
        if force_refresh:
            self._suite.invalidate(code)
        try:
            # The orchestrator may be a warm in-memory cache created before the
            # stock-research AI gate was applied. Never replay its old judgments.
            payload = dict(self._suite.get_full_payload(code) or {})
            payload["ai_interpretation"] = {
                "status": "disabled",
                "report": None,
                "token_usage": None,
                "generated_at": None,
                "reason": "third_party_ai_judgment_disabled",
            }
            payload["analysis_overlay"] = {
                "data_status": "unavailable",
                "last_updated": None,
                "reviewed": False,
                "tier": "lite",
                "great_divide_override": None,
                "risks": [],
                "panel_insights": {},
                "buy_zones": None,
                "narrative_override": None,
                "reason": "third_party_ai_judgment_disabled",
            }
            compute_risk = getattr(self._suite, "compute_risk_control", None)
            if current_price is not None and callable(compute_risk):
                payload = {
                    **payload,
                    "risk_control": compute_risk(code, current_price=current_price),
                }
            payload = {
                **payload,
                "capital_rankings": self._safe_capital_rankings(
                    code,
                    allow_backfill=self._page_auto_fetch is not False,
                ),
            }
            if self._page_auto_fetch is not None:
                payload["data_fetch_policy"] = {
                    "mode": "page_auto_fetch" if self._page_auto_fetch else "local_eod_snapshot_only",
                    "page_network_fetch_enabled": self._page_auto_fetch,
                    "backend_collector_profile": "eod-collector",
                }
        except Exception as exc:  # noqa: BLE001
            return {
                "success": False,
                "error": str(exc),
                "stock": meta,
                "generated_at": now,
            }
        return {
            "success": True,
            "stock": meta,
            "generated_at": now,
            "cache": {"hit": False, "expires_at": None},
            **payload,
        }

    def _safe_capital_rankings(self, code: str, *, allow_backfill: bool = True) -> Dict[str, Any]:
        try:
            return self._capital_rankings.stock_capital_summary(
                code,
                allow_backfill=allow_backfill,
                # Detail pages need the stock's source-backed flow only.
                # Global ranking remains available on the dedicated endpoint.
                include_market_rank=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "kind": "stock_capital_rankings",
                "code": code,
                "mode": "aggregate",
                "days": 5,
                "data_status": "unavailable",
                "reason": f"资金榜单读取失败：{exc}",
                "moneyflow": {"data_status": "unavailable", "reason": "资金榜单读取失败"},
                "dragon_tiger": {"data_status": "unavailable", "reason": "资金榜单读取失败"},
            }

    def get_capital_rankings(
        self,
        code: str,
        *,
        date: str | None = None,
        days: int = 5,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> Dict[str, Any]:
        code = self._validate_code(code)
        return {
            "success": True,
            "capital_rankings": self._capital_rankings.stock_capital_summary(
                code,
                date=date,
                days=days,
                start_date=start_date,
                end_date=end_date,
            ),
        }

    def trigger_ai_interpretation(self, code: str, name: str = "", model_full_key: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
        return {"success": False, "status": "disabled", "reason": "third_party_ai_judgment_disabled"}

    def start_ai_interpretation(self, code: str, name: str = "", model_full_key: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
        return {"success": False, "status": "disabled", "reason": "third_party_ai_judgment_disabled"}

    def get_ai_interpretation(self, code: str) -> Dict[str, Any]:
        return {"success": False, "status": "disabled", "reason": "third_party_ai_judgment_disabled"}

    def _run_related_news_job(self, code: str, started_at: str) -> Dict[str, Any]:
        """Collect news and retain per-provider failures/filter counts for the UI."""
        from data_store import market_data_service, stock_related_news_repo

        batch = market_data_service.acquire_dataset(
            "stock_related_news", {"code": code, "per_source_limit": 20, "include_sector": True},
        )
        fetched_at = str(batch.get("captured_at") or _cn_now().astimezone().isoformat(timespec="seconds"))
        count = stock_related_news_repo.merge_for_code(code, batch.get("records") or [], fetched_at)
        self._suite.invalidate(code)
        providers = batch.get("providers") or []
        news_provider = next(
            (item for item in providers if isinstance(item, dict) and item.get("source_id") == "public_news"),
            {},
        )
        metadata = news_provider.get("metadata") if isinstance(news_provider.get("metadata"), dict) else {}
        result = {
            "status": str(batch.get("status") or "unavailable"),
            "written": count,
            "record_count": int(batch.get("record_count") or len(batch.get("records") or [])),
            "provider_status": news_provider.get("status"),
            "source_status": metadata.get("source_status") or {},
            "source_errors": metadata.get("source_errors") or {},
            "excluded_by_validity": metadata.get("excluded_by_validity") or {},
            "error": batch.get("error"),
        }
        completed_at = _cn_now().astimezone().isoformat(timespec="seconds")
        stock_related_news_repo.record_acquisition_for_code(
            code,
            started_at=started_at,
            completed_at=completed_at,
            requested_as_of=metadata.get("as_of"),
            status=result["status"] if result["status"] in {
                "ready", "partial", "empty", "unavailable", "blocked_source_rights", "unsupported",
            } else "unavailable",
            provider_status=str(result["provider_status"] or "") or None,
            record_count=result["record_count"],
            written_count=count,
            source_status=result["source_status"],
            source_errors=result["source_errors"],
            excluded_by_validity=result["excluded_by_validity"],
            error=result["error"],
        )
        result["completed_at"] = completed_at
        result["requested_as_of"] = metadata.get("as_of")
        result["persisted"] = True
        return result

    def refresh_related_news(self, code: str, force_refresh: bool = False) -> Dict[str, Any]:
        """启动后台抓取关联新闻，立即返回 running；结果由 get_related_news_status 轮询。"""
        code = self._validate_code(code)
        with self._related_lock:
            ex = self._related_jobs.get(code)
            if ex and ex.get("status") == "running" and not force_refresh:
                return {"success": True, "status": "running", "started_at": ex.get("started_at")}
            started_at = _cn_now().isoformat(timespec="seconds")
            self._related_jobs[code] = {"status": "running", "started_at": started_at}

        def _worker():
            try:
                res = self._run_related_news_job(code, started_at)
                res["generated_at"] = _cn_now().isoformat(timespec="seconds")
            except Exception as exc:  # noqa: BLE001
                completed_at = _cn_now().astimezone().isoformat(timespec="seconds")
                error = f"{type(exc).__name__}: {exc}"
                try:
                    from data_store import stock_related_news_repo
                    stock_related_news_repo.record_acquisition_for_code(
                        code,
                        started_at=started_at,
                        completed_at=completed_at,
                        requested_as_of=None,
                        status="failed",
                        provider_status="error",
                        record_count=0,
                        written_count=0,
                        source_status={},
                        source_errors={"adapter_pipeline": error},
                        error=error,
                    )
                except Exception:  # the in-memory result still exposes the failure
                    pass
                res = {"status": "failed", "error": error,
                       "completed_at": completed_at, "persisted": True,
                       "generated_at": completed_at}
            with self._related_lock:
                prev = self._related_jobs.get(code) or {}
                res.setdefault("started_at", prev.get("started_at"))
                self._related_jobs[code] = res

        threading.Thread(target=_worker, name=f"related-news-{code}", daemon=True).start()
        return {"success": True, "status": "running", "started_at": started_at}

    def get_related_news_status(self, code: str) -> Dict[str, Any]:
        """Return the live job state or the most recent durable provider report."""
        code = self._validate_code(code)
        with self._related_lock:
            job = self._related_jobs.get(code)
            if job:
                return dict(job)
        try:
            from data_store import stock_related_news_repo
            persisted = stock_related_news_repo.latest_acquisition_for_code(code)
        except Exception:
            persisted = None
        if persisted:
            return {"success": True, **persisted, "persisted": True}
        return {"success": True, "status": "idle", "persisted": False}


    def trigger_panel_overlay(
        self,
        code: str,
        tier: str = "deep",
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        code = self._validate_code(code)
        return self._suite.trigger_panel_overlay(code, tier=tier, force_refresh=force_refresh)


STOCK_SUITE_SERVICE = StockSuiteService()
