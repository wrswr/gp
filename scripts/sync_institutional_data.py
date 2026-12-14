#!/usr/bin/env python3
"""市场级机构数据回填（E2，spec 2026-05-31 §6.3）。

把个股深度挖掘所需的机构数据批量灌入 sqlite，供 provider「读库优先」命中，
减少个股分析里的「数据不足」。

用法::

    # 指定股票
    python scripts/sync_institutional_data.py --codes 000001,600519
    # 单股机构调研窗口（不会抓取全市场）
    python scripts/sync_institutional_data.py --codes 600460 --tables survey_stock
    # 已抓过 OHLCV 的自选集（ohlcv 表里的股票）
    python scripts/sync_institutional_data.py --watchlist --tables lhb,hsgt,top10,fund
    # 全市场（daily_basic 5400+ 码，耗时长，建议收盘后 cron）
    python scripts/sync_institutional_data.py --all --since 2026-03-01

表 (`--tables`，逗号分隔，默认 all):
    lhb    龙虎榜机构席位      (单股真实抓取)
    hsgt   北向持股            (单股真实抓取)
    top10  十大流通股东        ┐ 同由 holders provider 一次抓取
    gdhs   股东户数            ┘
    fund   重仓基金            (单股真实抓取 stock_fund_stock_holder)
    cyq    官方筹码分布        (单股 stock_cyq_em，30min 缓存)
    survey_stock 单股机构调研 (Eastmoney 按证券代码筛选，近 90 天；不并入 all)
    jgdy   机构调研            (按交易日全市场，单股无直拉；慢，默认仅近 N 个交易日)

退出码: 0 全部成功 / 1 部分失败 / 2 全部失败。单表/单股失败写 sync_log
(`status='failed'`) 但不阻塞其余，供 /api/diagnostics/data-sources 与前端降级文案使用。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import logging
import os
import re
import sys
from typing import Any, Dict, List, Optional

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data_store import sync_log_repo
from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights
from data_store.survey_normalization import normalize_eastmoney_rows

logger = logging.getLogger("sync_institutional")

# 单股真实抓取的表 → provider key（top10/gdhs 同由 holders 一次抓取，去重为一个 job）
_PROVIDER_BY_TABLE = {
    "lhb": "lhb", "hsgt": "hsgt", "fund": "fund", "cyq": "cyq",
    "survey_stock": "survey",
    "top10": "holders", "gdhs": "holders",
}
_ALL_TABLES = sorted((set(_PROVIDER_BY_TABLE) - {"survey_stock"}) | {"jgdy"})
_VALID_TABLES = sorted(set(_ALL_TABLES) | {"survey_stock"})

# --------------------------------------------------------------------------- helpers
def _to_ts_code(digits: str) -> str:
    """6 位代码 → ts_code（沪 .SH / 深 .SZ / 北 .BJ）。"""
    if digits.startswith("6"):
        return f"{digits}.SH"
    if digits.startswith(("4", "8")):
        return f"{digits}.BJ"
    return f"{digits}.SZ"


def _norm_code(code: str) -> str:
    c = str(code).strip().upper()
    if "." in c:
        return c
    digits = re.sub(r"\D", "", c)
    return _to_ts_code(digits) if len(digits) == 6 else c


def _to_yyyymmdd(value: Optional[str]) -> str:
    s = (value or "").strip()
    if s:
        return s.replace("-", "")
    return (_dt.date.today() - _dt.timedelta(days=90)).strftime("%Y%m%d")


def _yyyymmdd_to_iso(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d


def _parse_tables(spec: Optional[str]) -> List[str]:
    if not spec or spec.strip().lower() == "all":
        # Keep the per-stock survey endpoint opt-in: --all may span thousands
        # of securities, while the ordinary jgdy path is the bounded market
        # batch. A caller can explicitly request survey_stock for a short list.
        return list(_ALL_TABLES)
    toks = [t.strip().lower() for t in spec.split(",") if t.strip()]
    bad = [t for t in toks if t not in _VALID_TABLES]
    if bad:
        raise SystemExit(f"unknown --tables {bad}; valid: {_VALID_TABLES}")
    return toks


def _provider_jobs(tables: List[str]) -> List[str]:
    """请求的表 → 去重后的 provider key 列表（jgdy 单独走市场级路径）。"""
    jobs: List[str] = []
    for t in tables:
        key = _PROVIDER_BY_TABLE.get(t)
        if key and key not in jobs:
            jobs.append(key)
    return jobs


def _resolve_codes(args) -> List[str]:
    if args.codes:
        return [_norm_code(c) for c in args.codes.split(",") if c.strip()]
    from data_store.connection import get_conn
    if args.all:
        rows = get_conn().execute(
            "SELECT DISTINCT ts_code FROM daily_basic WHERE ts_code IS NOT NULL ORDER BY ts_code"
        ).fetchall()
        codes = [r[0] for r in rows]
    elif args.watchlist:
        rows = get_conn().execute(
            "SELECT DISTINCT code FROM ohlcv WHERE code IS NOT NULL ORDER BY code"
        ).fetchall()
        codes = [_norm_code(r[0]) for r in rows]
    else:
        return []
    if args.limit:
        codes = codes[: args.limit]
    return codes


def _trade_dates_since(
    since: Optional[str], cap: int, *, now: Optional[_dt.datetime] = None,
) -> List[str]:
    from data_store import calendar_repo
    from data_store.official_calendar import prospective_target_session
    from zoneinfo import ZoneInfo

    start = _to_yyyymmdd(since)
    now = now or _dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    next_session = prospective_target_session(now)
    if not next_session:
        logger.warning("jgdy: 官方交易日历无法确定最新已完成交易日，拒绝回填")
        return []
    completed_cutoff = next_session.replace("-", "")
    all_open_days = calendar_repo.open_days()
    completed = [d for d in all_open_days if d < completed_cutoff]
    if not completed:
        logger.warning("jgdy: 本地交易日历没有最新已完成交易日，拒绝回填")
        return []
    latest_completed = max(completed)
    days = sorted(
        (d for d in all_open_days if start <= d <= latest_completed), reverse=True,
    )
    if cap and len(days) > cap:
        logger.warning(
            "jgdy: 区间内 %d 个交易日，按 --jgdy-max-days 截到最近 %d 个（避免全市场接口耗时过长）",
            len(days), cap,
        )
        days = days[:cap]
    return days


def _rowcount(job: str, res, tables: Optional[List[str]] = None) -> Optional[int]:
    d = getattr(res, "data", None) or {}
    try:
        if job == "holders":
            requested = set(tables or ("top10", "gdhs"))
            count = 0
            if "top10" in requested:
                count += len((d.get("top10_floatholders") or {}).get("rows") or [])
            if "gdhs" in requested:
                count += len((d.get("holder_number") or {}).get("history") or [])
            return count
        if job == "fund":
            return len(d.get("rows") or [])
        if job == "lhb":
            return len(d.get("history_90d") or [])
        if job == "survey":
            return len(d.get("recent_90d") or [])
        if job in ("hsgt", "cyq"):
            return len(d.get("trend_30d") or [])
    except Exception:  # noqa: BLE001
        return None
    return None


def _normalize_jgdy(df) -> List[Dict[str, Any]]:
    """Normalize Eastmoney/AKShare rows; reject unnamed investor audiences."""
    rows, _rejected = normalize_eastmoney_rows(df)
    return rows


# --------------------------------------------------------------------------- sync
def _sync_one(
    job: str, providers: Dict[str, Any], ts_code: str,
    tables: Optional[List[str]] = None,
) -> tuple[str, Optional[int], Optional[str]]:
    prov = providers.get(job)
    if prov is None:
        return "failed", None, f"no provider for {job}"
    fetch = getattr(prov, "_fetch_and_save", None)
    if callable(fetch):
        if job == "holders":
            requested_parts = set(tables or ("top10", "gdhs")) & {"top10", "gdhs"}
            fetch(ts_code, purpose="historical_research", parts=requested_parts)
        else:
            fetch(ts_code)           # 强制回填（即使库里已有也重抓最新）
    res = prov.get(ts_code, allow_fetch=False) if job == "holders" else prov.get(ts_code)
    data_status = getattr(res, "data_status", None)
    reason = getattr(res, "reason", None)
    if data_status == "fresh" and getattr(res, "data", None) is not None:
        return "ok", _rowcount(job, res, tables), None
    if data_status == "stale":
        stale_reason = str(reason or "未提供过期原因").strip()
        return "failed", 0, f"本次刷新未取得新鲜数据，仅有过期缓存；{stale_reason}"
    if data_status == "fresh":
        return "failed", 0, "provider 标记 fresh，但没有返回数据载荷"
    return "failed", 0, reason or f"provider 数据状态不可用：{data_status or 'unknown'}"


def _sync_jgdy(adapter, since: Optional[str], cap: int, ran_at: str) -> List[str]:
    from data_store import survey_repo
    try:
        require_source_rights(
            "eastmoney", "sentiment", "historical_research", frequency="snapshot",
        )
    except SourceRightsBlocked as exc:
        reason = f"来源权限门禁阻止机构调研回填：{exc.reason_code}"
        sync_log_repo.append("jgdy", "market", ran_at, "failed", rows=0, error=reason)
        logger.warning("jgdy -> failed: %s", reason)
        return ["failed"]
    dates = _trade_dates_since(since, cap)
    if not dates:
        reason = "本地日历无法确定可回填的已完成交易日；未调用机构调研来源"
        sync_log_repo.append("jgdy", "market", ran_at, "failed", rows=0, error=reason)
        logger.warning("jgdy -> failed: %s", reason)
        return ["failed"]

    # AkShare's date argument is an inclusive-range lower-bound selector in
    # practice: it filters RECEIVE_START_DATE > date and paginates every later
    # event. Querying once per trade date repeatedly downloads overlapping
    # windows and mislabels a start date as an exact snapshot date. Select the
    # oldest requested completed session and move back one calendar day because
    # the upstream filter is strict (>).
    first_requested = _dt.datetime.strptime(dates[-1], "%Y%m%d").date()
    api_start = (first_requested - _dt.timedelta(days=1)).strftime("%Y%m%d")
    sync_key = f"since:{api_start}"
    try:
        df = adapter.fetch("jgdy", date=api_start)
        source_rows = len(df) if df is not None else 0
        if source_rows == 0:
            raise RuntimeError("适配器未返回行；空结果不能证明该股票/日期确实无调研")
        rows = _normalize_jgdy(df)
        rejected = max(0, source_rows - len(rows))
        if not rows:
            raise RuntimeError(
                f"来源返回 {source_rows} 行，但没有一行同时具备有效代码、调研日期和机构名称；拒绝写入"
            )
        survey_repo.upsert_rows(rows)
        status = "partial" if rejected else "ok"
        error = (
            f"来源返回 {source_rows} 行，接收 {len(rows)} 行，拒绝 {rejected} 行；"
            "拒绝原因为股票代码、调研日期或机构名称不完整/无效"
            if rejected else None
        )
        sync_log_repo.append("jgdy", sync_key, ran_at, status, rows=len(rows), error=error)
        logger.info("jgdy %s -> %s (accepted=%d rejected=%d)", sync_key, status, len(rows), rejected)
        return [status]
    except Exception as exc:  # noqa: BLE001
        sync_log_repo.append("jgdy", sync_key, ran_at, "failed", rows=0, error=str(exc))
        logger.warning("jgdy %s -> failed: %s", sync_key, exc)
        return ["failed"]


def _exit_code(statuses: List[str]) -> int:
    if not statuses:
        return 0
    oks = sum(1 for s in statuses if s == "ok")
    if oks == len(statuses):
        return 0
    return 2 if oks == 0 else 1


def run(args, providers: Optional[Dict[str, Any]] = None) -> int:
    if providers is None:
        from webui.services.stock_suite_service import _build_institutional_providers
        providers = _build_institutional_providers()

    ran_at = _dt.datetime.now().isoformat(timespec="seconds")
    tables = _parse_tables(args.tables)
    jobs = _provider_jobs(tables)
    codes = _resolve_codes(args)
    statuses: List[str] = []

    if jobs and not codes:
        logger.warning("未解析到任何股票代码（--codes/--watchlist/--all），跳过单股表")

    logger.info("开始回填：codes=%d tables=%s jobs=%s", len(codes), tables, jobs)
    for i, code in enumerate(codes, 1):
        for job in jobs:
            try:
                status, rows, err = _sync_one(job, providers, code, tables=tables)
            except Exception as exc:  # noqa: BLE001
                status, rows, err = "failed", 0, str(exc)
            sync_key = "jgdy" if job == "survey" else job
            sync_log_repo.append(sync_key, code, ran_at, status, rows=rows, error=err)
            statuses.append(status)
        if i % 50 == 0:
            logger.info("...已处理 %d/%d", i, len(codes))

    if "jgdy" in tables:
        adapter = getattr(providers.get("survey"), "_adapter", None) or \
            getattr(providers.get("lhb"), "_adapter", None)
        if adapter is not None:
            statuses.extend(_sync_jgdy(adapter, args.since, args.jgdy_max_days, ran_at))
        else:
            reason = "没有可用 AkShare adapter；机构调研回填未执行"
            sync_log_repo.append("jgdy", "market", ran_at, "failed", rows=0, error=reason)
            statuses.append("failed")
            logger.warning("jgdy -> failed: %s", reason)

    code = _exit_code(statuses)
    ok = sum(1 for s in statuses if s == "ok")
    logger.info("完成：%d/%d ok，退出码 %d", ok, len(statuses), code)
    return code


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="市场级机构数据回填 (E2)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--codes", help="逗号分隔的股票代码（600519 或 600519.SH 均可）")
    g.add_argument("--watchlist", action="store_true", help="ohlcv 表已有的股票")
    g.add_argument("--all", action="store_true", help="daily_basic 全市场（慢）")
    p.add_argument("--since", help="起始日期 YYYY-MM-DD（jgdy 用，默认近 90 天）")
    p.add_argument("--tables", default="all", help=f"逗号分隔，默认 all；可选 {_VALID_TABLES}")
    p.add_argument("--limit", type=int, help="最多处理多少只（调试/分批）")
    p.add_argument("--jgdy-max-days", type=int, default=20, dest="jgdy_max_days",
                   help="jgdy 最多回填多少个最近交易日（默认 20）")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
