"""Read-only project data completeness audit for the homepage.

This module combines persisted EOD receipts, watchlist archive status, and
already-cached page feeds. It deliberately does not initiate upstream fetches.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Mapping


_STATE_LABELS = {
    "complete": "已完成",
    "partial": "部分完成",
    "missing": "未完成",
    "stale": "已过期",
    "unverified": "未核验",
    "not_expected": "本次未启用",
}
_IMPACTS = {
    "critical": (5, "关键"),
    "high": (4, "高"),
    "medium": (2, "中"),
    "low": (1, "低"),
}
_AUXILIARY_NAMES = {
    "auxiliary_capital_flow": "辅助资金流明细",
    "capital_flow": "盘后资金流",
    "cyq_distribution": "筹码分布",
    "pingan_auto_export": "平安终端自动导出",
    "pingan_qfq": "平安终端前复权行情",
    "recent_capital_flow_exports": "近期资金流导出文件",
    "research_five_day_maturity": "五日成熟度回填",
    "review_indices": "指数日线",
    "review_qfq_fallback": "前复权历史行情补齐",
    "stock_related_news": "自选股关联资讯",
    "turnover_rate": "换手率",
    "unlock_schedule": "解禁计划",
    "verified_sector_metrics": "核验板块指标",
}
_AUXILIARY_IMPACTS = {
    "auxiliary_capital_flow": "medium",
    "capital_flow": "medium",
    "cyq_distribution": "low",
    "pingan_auto_export": "medium",
    "pingan_qfq": "high",
    "recent_capital_flow_exports": "low",
    "research_five_day_maturity": "low",
    "review_indices": "medium",
    "review_qfq_fallback": "high",
    "stock_related_news": "medium",
    "turnover_rate": "medium",
    "unlock_schedule": "low",
    "verified_sector_metrics": "medium",
}


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_text(value: Any, limit: int = 240) -> str:
    text = str(value or "").strip()
    text = re.sub(r"https?://\S+", "远程接口", text)
    text = re.sub(r"(?i)(token|authorization|password|api[_-]?key)=\S+", r"\1=[已隐藏]", text)
    return text[:limit]


def _item(
    item_id: str,
    group: str,
    name: str,
    state: str,
    *,
    impact: str = "low",
    completed: int | None = None,
    total: int | None = None,
    completion_pct: float | None = None,
    rows: int | None = None,
    source: str = "",
    updated_at: str | None = None,
    reason: str = "",
    details: list[str] | None = None,
) -> dict[str, Any]:
    state = state if state in _STATE_LABELS else "unverified"
    weight, impact_label = _IMPACTS.get(impact, _IMPACTS["low"])
    if completion_pct is None and completed is not None and total and total > 0:
        completion_pct = round(min(1.0, max(0.0, completed / total)) * 100, 1)
    if state == "complete" and completion_pct is None:
        completion_pct = 100.0
    if state == "not_expected":
        completion_pct = None
    return {
        "id": item_id,
        "group": group,
        "name": name,
        "state": state,
        "state_label": _STATE_LABELS[state],
        "impact": impact,
        "impact_label": impact_label,
        "impact_weight": weight,
        "completed": completed,
        "total": total,
        "completion_pct": completion_pct,
        "rows": rows,
        "source": source,
        "updated_at": _safe_text(updated_at, 80) if updated_at else None,
        "reason": _safe_text(reason),
        "details": [_safe_text(value, 180) for value in (details or []) if value][:12],
        "counted": state != "not_expected",
    }


def _counts_state(completed: int | None, total: int | None, *, evidence: bool = True) -> str:
    if completed is None or total is None or total <= 0:
        return "unverified"
    if completed >= total:
        return "complete"
    if completed > 0:
        return "partial"
    return "missing" if evidence else "unverified"


def _status_state(raw: Any, *, has_records: bool = False) -> str:
    status = str(raw or "").strip().lower()
    if status in {"disabled", "retired", "not_applicable", "not_expected", "not_enabled"}:
        return "not_expected"
    if status in {"ready", "complete", "completed", "success", "ok", "written", "persisted"}:
        return "complete"
    if status in {"partial", "partial_or_failed", "degraded", "available_for_next_freeze", "already_queued"}:
        return "partial"
    if status in {"failed", "error", "unavailable", "missing", "missing_export", "blocked", "blocked_data", "empty", "provider_rejected"}:
        return "missing"
    return "complete" if has_records else "unverified"


def _coverage_item(
    item_id: str,
    group: str,
    name: str,
    completed: int | None,
    total: int | None,
    *,
    impact: str,
    source: str,
    updated_at: str | None = None,
    reason: str = "",
    details: list[str] | None = None,
    rows: int | None = None,
    evidence: bool = True,
) -> dict[str, Any]:
    state = _counts_state(completed, total, evidence=evidence)
    if not reason:
        if state == "complete":
            reason = f"覆盖 {completed}/{total}"
        elif state in {"partial", "missing"}:
            reason = f"覆盖 {completed}/{total}，尚有 {max(0, (total or 0) - (completed or 0))} 项未完成"
        else:
            reason = "缺少足够的本地回执，当前无法核验完成情况"
    return _item(
        item_id, group, name, state, impact=impact, completed=completed, total=total,
        source=source, updated_at=updated_at, reason=reason, details=details, rows=rows,
    )


def _reason_counts(reason_map: Any, limit: int = 5) -> list[str]:
    if not isinstance(reason_map, Mapping):
        return []
    counts: dict[str, int] = {}
    examples: dict[str, str] = {}
    for code, raw_reason in reason_map.items():
        reason = _safe_text(raw_reason, 120) or "未说明"
        counts[reason] = counts.get(reason, 0) + 1
        examples.setdefault(reason, str(code))
    return [
        f"{reason}（{count} 只，例 {examples[reason]}）"
        for reason, count in sorted(counts.items(), key=lambda row: (-row[1], row[0]))[:limit]
    ]


def collect_local_db_truth() -> dict[str, Any]:
    """Read real SQLite coverage for the active watchlist on the latest completed trading day."""
    try:
        from analysis.research_health_watchdog import _load_watchlist_codes
        from data_store.connection import readonly_conn
        from webui.services.capture_kline_service import _expected_latest_eod_session

        expected_iso = _expected_latest_eod_session(datetime.now(timezone.utc)) or ""
        expected_key = expected_iso.replace("-", "")[:8]
        wl_codes = _load_watchlist_codes()
        wl_total = len(wl_codes)
        result: dict[str, Any] = {
            "expected_iso": expected_iso,
            "expected_key": expected_key,
            "wl_total": wl_total,
            "md_covered": 0,
            "basic_covered": 0,
            "tracks_covered": 0,
            "qfq_covered": 0,
            "target_date": None,
        }
        if not wl_total or not expected_key:
            return result
        ph = ",".join("?" for _ in wl_codes)
        with readonly_conn() as conn:
            if conn is None:
                return result
            result["md_covered"] = int(conn.execute(
                f"SELECT COUNT(DISTINCT substr(ts_code,1,6)) FROM market_daily "
                f"WHERE trade_date = ? AND substr(ts_code,1,6) IN ({ph})",
                (expected_key, *wl_codes),
            ).fetchone()[0] or 0)
            result["basic_covered"] = int(conn.execute(
                f"SELECT COUNT(DISTINCT substr(ts_code,1,6)) FROM daily_basic "
                f"WHERE trade_date = ? AND substr(ts_code,1,6) IN ({ph})",
                (expected_key, *wl_codes),
            ).fetchone()[0] or 0)
            result["tracks_covered"] = int(conn.execute(
                f"SELECT COUNT(DISTINCT code) FROM stock_forecast_tracks "
                f"WHERE anchor_date = ? AND code IN ({ph})",
                (expected_iso, *wl_codes),
            ).fetchone()[0] or 0)
            result["qfq_covered"] = int(conn.execute(
                f"SELECT COUNT(DISTINCT code) FROM ohlcv_observation_batch "
                f"WHERE frequency = '1d' AND code IN ({ph})",
                (*wl_codes,),
            ).fetchone()[0] or 0)
        return result
    except Exception:
        return {}


def _eod_items(
    worker_status: Mapping[str, Any] | None,
    db_truth: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    status = worker_status if isinstance(worker_status, Mapping) else {}
    detail = status.get("last_result_detail") if isinstance(status.get("last_result_detail"), Mapping) else {}
    manifest = detail.get("manifest") if isinstance(detail.get("manifest"), Mapping) else {}
    coverage = manifest.get("coverage") if isinstance(manifest.get("coverage"), Mapping) else {}
    trade_date = str(detail.get("trade_date") or status.get("last_attempt_trade_date") or "")
    updated_at = str(status.get("last_run_at") or status.get("heartbeat_at") or "") or None
    items: list[dict[str, Any]] = []

    expected = _safe_int(coverage.get("expected_n"), 0)
    truth = db_truth if isinstance(db_truth, Mapping) else {}
    wl_total = _safe_int(truth.get("wl_total"), 0)
    expected_iso = str(truth.get("expected_iso") or "")
    if not expected and wl_total > 0 and expected_iso:
        md_cov = _safe_int(truth.get("md_covered"), 0)
        basic_cov = _safe_int(truth.get("basic_covered"), 0)
        tr_cov = _safe_int(truth.get("tracks_covered"), 0)
        qfq_cov = _safe_int(truth.get("qfq_covered"), 0)
        target_d = str(truth.get("target_date") or "")
        items.append(_coverage_item(
            "eod-watchlist-daily", "盘后采集", "自选盘后日线（market_daily）", md_cov, wl_total,
            impact="critical", source="SQLite market_daily（免费 Baostock）", updated_at=expected_iso,
            reason=f"基准日 {expected_iso}，自选日线已落库 {md_cov}/{wl_total} 只",
        ))
        items.append(_coverage_item(
            "eod-watchlist-valuation", "盘后采集", "自选估值数据（PE/PB）", basic_cov, wl_total,
            impact="critical", source="SQLite daily_basic（免费 Baostock）", updated_at=expected_iso,
            reason=f"基准日 {expected_iso}，自选 PE/PB 估值已落库 {basic_cov}/{wl_total} 只",
        ))
        items.append(_coverage_item(
            "eod-watchlist-tracks", "盘后采集", "自选预测线冻结（T+1~T+3）", tr_cov, wl_total,
            impact="critical", source="SQLite stock_forecast_tracks", updated_at=expected_iso,
            reason=(f"基准日 {expected_iso} → 预测日 {target_d or '下一交易日'}，已冻结 {tr_cov}/{wl_total} 只"),
        ))
        items.append(_coverage_item(
            "qfq-frozen", "盘后采集", "本地前复权行情缓存（QFQ）", qfq_cov, wl_total,
            impact="high", source="SQLite ohlcv_observation_batch", updated_at=expected_iso,
            reason=f"本地前复权观察批次已覆盖 {qfq_cov}/{wl_total} 只（单股研判缺口时自动按需补拉）",
        ))
        return items

    observed = _safe_int(coverage.get("observed_n"), 0)
    manifest_status = str(manifest.get("status") or detail.get("eod_status") or "").strip().lower()
    items.append(_coverage_item(
        "eod-roster", "盘后采集", "盘后候选池名单", observed, expected,
        impact="critical", source="EOD manifest roster", updated_at=updated_at,
        reason=(f"基准日 {trade_date}，候选名单有效 {observed}/{expected}；正式快照状态 {manifest_status or '未知'}"
                if expected else "尚无可核验的盘后候选池名单"),
        details=list(coverage.get("errors") or [])[:5],
    ))
    snapshot_state = (
        "complete" if manifest_status in {"ready", "complete", "completed", "success", "ok"}
        else "missing" if manifest_status in {"failed", "error", "blocked", "blocked_data", "not_ready"}
        else "unverified"
    )
    items.append(_item(
        "eod-frozen-snapshot", "盘后采集", "盘后正式冻结快照", snapshot_state,
        impact="critical", completed=1 if snapshot_state == "complete" else 0,
        total=1 if manifest_status else None,
        source="EOD manifest", updated_at=updated_at,
        reason=(f"基准日 {trade_date}，正式快照状态 {manifest_status or '未知'}，名单覆盖 {observed}/{expected}"
                if expected or manifest_status else "尚无可核验的盘后正式冻结快照"),
    ))

    source_details = detail.get("source_details") if isinstance(detail.get("source_details"), Mapping) else {}
    identity = source_details.get("security_identity") if isinstance(source_details.get("security_identity"), Mapping) else {}
    identity_total = expected or _safe_int(identity.get("verified_non_st"), 0)
    identity_ok = _safe_int(identity.get("verified_non_st"), 0)
    identity_reason = str(identity.get("error") or "")
    if not identity_reason:
        identity_reason = f"证券身份核验 {identity_ok}/{identity_total}，未知 {identity.get('unknown', 0)}，冲突 {identity.get('malformed_record_count', 0)}"
    items.append(_coverage_item(
        "security-identity", "盘后采集", "证券身份与交易状态", identity_ok, identity_total,
        impact="critical", source="证券身份回执", updated_at=updated_at,
        reason=identity_reason, evidence=bool(identity),
    ))

    qfq = detail.get("qfq_coverage") if isinstance(detail.get("qfq_coverage"), Mapping) else {}
    qfq_total = _safe_int(qfq.get("stocks_requested") or qfq.get("active_codes_checked"), 0)
    qfq_ok = len(qfq.get("complete_codes") or []) if isinstance(qfq.get("complete_codes"), list) else 0
    qfq_missing = len(qfq.get("missing_codes") or []) if isinstance(qfq.get("missing_codes"), list) else max(0, qfq_total - qfq_ok)
    qfq_next = len(qfq.get("available_for_next_freeze_codes") or []) if isinstance(qfq.get("available_for_next_freeze_codes"), list) else 0
    qfq_reason = (
        f"冻结截止 {qfq.get('frozen_cutoff_at') or '未知'}，当时可用 {qfq_ok}/{qfq_total}，"
        f"缺口 {qfq_missing} 只；其中 {qfq_next} 只在冻结后补齐，可供后续冻结使用"
        if qfq_total else "尚无前复权行情冻结覆盖回执"
    )
    items.append(_coverage_item(
        "qfq-frozen", "盘后采集", "冻结点前复权行情（QFQ）", qfq_ok, qfq_total,
        impact="critical", source="QFQ 冻结覆盖回执", updated_at=qfq.get("frozen_cutoff_at") or updated_at,
        reason=qfq_reason, details=_reason_counts(qfq.get("reasons_by_code")), evidence=bool(qfq),
    ))

    persistence = manifest.get("persistence") if isinstance(manifest.get("persistence"), Mapping) else {}
    research_cache = persistence.get("research_cache") if isinstance(persistence.get("research_cache"), Mapping) else {}
    persisted = research_cache.get("canonical_rows_written")
    if persisted is None:
        persisted = persistence.get("written_rows")
    persisted = _safe_int(persisted, 0) if persisted is not None else None
    input_rows = _safe_int(persistence.get("input_rows"), 0)
    blocked_basis = research_cache.get("blocked_basis_unknown") or []
    items.append(_coverage_item(
        "eod-persistence", "盘后采集", "盘后行情规范化落库", persisted, input_rows,
        impact="high", source=str(persistence.get("table") or "canonical cache receipt"),
        updated_at=persistence.get("created_at") or updated_at,
        reason=(f"规范行情写入 {persisted or 0}/{input_rows} 行，复权口径未知拦下 {len(blocked_basis)} 只"
                if input_rows else "缺少行情落库回执"),
        details=[f"复权口径未确认：{', '.join(str(x) for x in blocked_basis[:8])}"] if blocked_basis else [],
        rows=persisted, evidence=bool(persistence),
    ))

    providers = source_details.get("providers") if isinstance(source_details.get("providers"), Mapping) else {}
    market_wide = detail.get("market_wide_daily") if isinstance(detail.get("market_wide_daily"), Mapping) else {}
    market_wide_universe = market_wide.get("universe") if isinstance(market_wide.get("universe"), Mapping) else {}
    provider_names = {"eastmoney": "东方财富", "pingan_terminal": "平安终端", "sina": "新浪", "tushare_batch": "TuShare 批量"}
    for provider, result in providers.items():
        if not isinstance(result, Mapping):
            continue
        attempted = _safe_int(result.get("stocks_attempted"), 0)
        returned = _safe_int(result.get("returned"), 0)
        failures = sum(_safe_int(result.get(key), 0) for key in ("circuit_open", "empty_or_invalid", "request_error", "blocked_by_policy"))
        if attempted <= 0 and failures <= 0:
            continue
        if provider == "tushare_batch":
            expected_rows = _safe_int(market_wide.get("expected_rows"), 0)
            received_rows = _safe_int(market_wide.get("received_rows"), 0)
            field_coverage = market_wide.get("field_coverage") if isinstance(market_wide.get("field_coverage"), Mapping) else {}
            digest = str(market_wide.get("provider_response_sha256") or "")
            identity_ready = str(market_wide.get("status_identity") or "").lower() == "ready"
            rows_ready = (
                str(market_wide.get("status") or "").lower() == "complete"
                and expected_rows > 0 and received_rows == expected_rows
                and str(field_coverage.get("required_fields_status") or "").lower() == "ready"
                and identity_ready and bool(re.fullmatch(r"[0-9a-fA-F]{64}", digest))
            )
            if expected_rows > 0:
                provider_state = "complete" if rows_ready else ("partial" if received_rows > 0 else "missing")
                provider_completed, provider_total = received_rows, expected_rows
                raw_rows = _safe_int(market_wide_universe.get("provider_rows"), returned)
                provider_reason = (
                    f"批量原始返回 {raw_rows} 行；证券身份与字段核验后沪深主板有效行情 "
                    f"{received_rows}/{expected_rows} 行，必需字段 {field_coverage.get('required_fields_status') or '未核验'}，"
                    f"响应摘要 {'有效' if bool(re.fullmatch(r'[0-9a-fA-F]{64}', digest)) else '缺失/无效'}。"
                    f"候选名单 {attempted} 只属于另一统计口径。"
                )
            else:
                provider_state = "missing" if failures else "unverified"
                provider_completed = provider_total = None
                provider_reason = (
                    f"批量接口返回 {returned} 行、候选名单尝试 {attempted} 只，两者单位不同；"
                    "缺少经身份与必需字段校验的行级覆盖回执，不能计算覆盖率。"
                )
            freeze_status = str((market_wide.get("market_scan_freeze") or {}).get("status") or "").lower()
            if freeze_status and freeze_status != "published":
                provider_reason += f" 全市场冻结状态 {freeze_status}，不会据此宣称冻结完成。"
            items.append(_item(
                f"provider-{provider}", "远程来源", f"{provider_names.get(provider, provider)} 直接取数",
                provider_state, impact="medium", completed=provider_completed, total=provider_total,
                rows=provider_completed, source="TuShare 主板批量回执" if expected_rows else "EOD provider attempts",
                updated_at=updated_at, reason=provider_reason,
                details=[f"候选名单目标 {attempted} 只", f"原始接口行数 {returned}"] + [
                    f"{label} {result.get(key, 0)}" for key, label in (
                        ("circuit_open", "熔断跳过"), ("empty_or_invalid", "空/无效响应"),
                        ("request_error", "请求错误"), ("blocked_by_policy", "策略阻断"),
                    ) if _safe_int(result.get(key), 0)
                ],
            ))
            continue
        state = _counts_state(returned, attempted, evidence=True) if attempted else "missing"
        details = [f"{label} {result.get(key, 0)}" for key, label in (
            ("circuit_open", "熔断跳过"), ("empty_or_invalid", "空/无效响应"),
            ("request_error", "请求错误"), ("blocked_by_policy", "策略阻断"),
        ) if _safe_int(result.get(key), 0)]
        items.append(_item(
            f"provider-{provider}", "远程来源", f"{provider_names.get(provider, provider)} 直接取数",
            state, impact="medium", completed=returned, total=attempted or None,
            source="EOD provider attempts", updated_at=updated_at,
            reason=(f"直接返回 {returned}/{attempted} 次，最终数据仍需看本地回退与落库回执"
                    if attempted else "本轮未成功返回数据，且没有可核验的有效尝试数"),
            details=details,
        ))

    market_scan_freeze = market_wide.get("market_scan_freeze") if isinstance(market_wide.get("market_scan_freeze"), Mapping) else {}
    if market_scan_freeze:
        freeze_status = str(market_scan_freeze.get("status") or "").lower()
        freeze_reason = str(market_scan_freeze.get("reason") or market_scan_freeze.get("error") or "")
        freeze_state = "complete" if freeze_status == "published" else (
            "missing" if freeze_status in {"blocked", "failed", "missing", "error"} else "unverified"
        )
        items.append(_item(
            "market-wide-freeze", "盘后采集", "全市场主板行情冻结快照", freeze_state,
            impact="medium", completed=1 if freeze_state == "complete" else 0, total=1,
            source="market_scan_freezes 回执", updated_at=updated_at,
            reason=(f"状态 {freeze_status or '未知'}；{freeze_reason}" if freeze_reason
                    else f"全市场行情冻结状态 {freeze_status or '未知'}"),
        ))

    auxiliary = detail.get("auxiliary_datasets") if isinstance(detail.get("auxiliary_datasets"), Mapping) else {}
    for key, value in auxiliary.items():
        if not isinstance(value, Mapping):
            continue
        raw_status = value.get("status") or value.get("collection_status")
        if str(raw_status or "").lower() in {"disabled", "retired", "not_applicable", "not_enabled"}:
            items.append(_item(
                f"aux-{key}", "盘后辅助数据", _AUXILIARY_NAMES.get(key, key), "not_expected",
                impact=_AUXILIARY_IMPACTS.get(key, "low"), source="EOD auxiliary receipt",
                updated_at=updated_at, reason=f"状态 {raw_status}，本轮不纳入完成率",
            ))
            continue

        completed: int | None = None
        total: int | None = None
        rows: int | None = None
        details: list[str] = []
        reason = ""
        if key == "turnover_rate":
            total = _safe_int(value.get("stocks_requested"), 0)
            completed = _safe_int(value.get("collection_observed"), 0)
            rows = completed
            reason = f"换手率有效回执 {completed}/{total}，来源 {value.get('source') or '未标明'}"
            details.extend(value.get("blocked_codes") or [])
        elif key == "review_indices":
            index_rows = value.get("indices") if isinstance(value.get("indices"), Mapping) else {}
            total = len(index_rows)
            completed = sum(1 for state in index_rows.values() if str(state).lower() in {"already_complete", "ready", "complete", "written"})
            rows = _safe_int(value.get("rows_written"), 0)
            reason = f"指数记录 {completed}/{total} 已核验，本次新增 {rows} 行"
        elif key == "review_qfq_fallback":
            stocks = value.get("stocks") if isinstance(value.get("stocks"), Mapping) else {}
            total = len(stocks)
            completed = sum(1 for row in stocks.values() if isinstance(row, Mapping) and str(row.get("status", "")).lower() in {"already_complete", "written", "ready", "complete"})
            rows = _safe_int(value.get("rows_written"), 0)
            reason = f"前复权可用 {completed}/{total} 只（含原已完整和本次补齐），本次写入 {rows} 根历史日线"
        elif key == "stock_related_news":
            per_stock = value.get("per_stock") if isinstance(value.get("per_stock"), list) else []
            total = _safe_int(value.get("stocks_requested"), len(per_stock))
            completed = sum(1 for row in per_stock if isinstance(row, Mapping) and str(row.get("status", "")).lower() in {"ready", "complete", "empty_verified"})
            rows = _safe_int(value.get("records_written"), 0)
            reason = f"逐股资讯请求完成 {completed}/{total}，写入 {rows} 条关联记录；无匹配资讯按有效空结果处理"
        elif key == "auxiliary_capital_flow":
            code_rows = value.get("codes") if isinstance(value.get("codes"), list) else []
            total = len(code_rows)
            completed = sum(1 for row in code_rows if isinstance(row, Mapping) and str(row.get("status", "")).lower() in {"ready", "complete"})
            reason = f"资金流明细 {completed}/{total} 只已采集；正式预测可用标记为 {value.get('formal_usable_for_prediction') is True}"
        else:
            rows_value = value.get("record_count", value.get("rows_written", value.get("records_written")))
            rows = _safe_int(rows_value, 0) if rows_value is not None else None
            req_value = value.get("stocks_requested")
            completed_value = value.get("collection_observed", value.get("observed"))
            if req_value is not None and completed_value is not None:
                total, completed = _safe_int(req_value), _safe_int(completed_value)
            elif key == "capital_flow" and rows is not None:
                total, completed = 1, 1 if rows > 0 else 0
            reason_codes = value.get("reason_codes") or value.get("blockers") or value.get("reasons") or []
            if isinstance(reason_codes, list):
                details.extend(str(row.get("code") or row.get("reason") or row) if isinstance(row, Mapping) else str(row) for row in reason_codes[:6])
            reason = str(value.get("reason") or "")
            if not reason:
                if key == "pingan_auto_export" and str(raw_status) == "already_queued":
                    reason = "导出请求已排队，尚无终端返回回执"
                elif str(raw_status).lower() == "empty":
                    reason = "采集步骤已运行，但本次没有返回记录"
                elif str(raw_status).lower() in {"blocked", "blocked_data"}:
                    reason = "数据步骤被前置条件或来源契约阻断"
                else:
                    reason = f"采集回执状态 {raw_status or '未知'}"
        raw_state = _status_state(raw_status, has_records=bool(rows))
        if completed is not None and total is not None:
            raw_state = _counts_state(completed, total, evidence=True)
        if raw_state == "complete" and key == "stock_related_news" and total is not None and completed is not None:
            raw_state = _counts_state(completed, total, evidence=True)
        items.append(_item(
            f"aux-{key}", "盘后辅助数据", _AUXILIARY_NAMES.get(key, key), raw_state,
            impact=_AUXILIARY_IMPACTS.get(key, "low"), completed=completed, total=total,
            rows=rows, source="EOD auxiliary receipt", updated_at=updated_at,
            reason=reason, details=details,
        ))
    return items


def _watchlist_items(
    watchlist: Mapping[str, Any] | None,
    db_truth: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if watchlist is None:
        truth = db_truth if isinstance(db_truth, Mapping) else {}
        wl_total = _safe_int(truth.get("wl_total"), 0)
        expected_iso = str(truth.get("expected_iso") or "")
        if wl_total > 0 and expected_iso:
            tr_cov = _safe_int(truth.get("tracks_covered"), 0)
            target_d = str(truth.get("target_date") or "")
            return [_coverage_item(
                "watchlist-tracks", "自选研判", "自选样本预测线状态", tr_cov, wl_total,
                impact="critical", source="SQLite stock_forecast_tracks", updated_at=expected_iso,
                reason=f"基准日 {expected_iso}，预测日 {target_d or '下一交易日'}；已冻结预测线 {tr_cov}/{wl_total} 只",
            )]
        return [_item("watchlist-status", "自选研判", "自选样本状态", "unverified",
                      impact="critical", source="本账户自选样本回执",
                      reason="页面自选样本核验尚未返回，正在等待已有核验结果")]
    status = watchlist if isinstance(watchlist, Mapping) else {}
    total = _safe_int(status.get("total"), 0)
    target = str(status.get("target_date") or "")
    anchor = str(status.get("day") or "")
    if not total:
        return [_item("watchlist-empty", "自选研判", "我的自选样本", "not_expected",
                      impact="critical", source="本账户自选样本回执",
                      reason="自选股为空或状态接口尚未返回，本轮不计入完成率")]
    if status.get("error") or status.get("success") is False:
        return [_item("watchlist-status", "自选研判", "自选样本状态", "unverified",
                      impact="critical", source="/api/watchlist/samples",
                      reason=_safe_text(status.get("error") or status.get("message") or "自选样本状态读取失败"))]
    common_reason = f"基准日 {anchor or '未知'}，预测日 {target or '未确认'}"
    reasons = _reason_counts(status.get("reasons"))
    items: list[dict[str, Any]] = []
    for suffix, name, field, impact, reason_prefix in (
        ("formal", "正式单股预测", "single_forecast_count", "critical", "正式预测回执"),
        ("chart", "页面走势线", "track_forecast_count", "high", "走势图落库回执"),
        ("three-day", "三日走势样本", "chart_sample_count", "high", "三日样本保存回执"),
        ("composite", "综合批次归档", "composite_count", "critical", "综合批次保存回执"),
    ):
        observed = status.get(field)
        observed = _safe_int(observed, 0) if observed is not None else None
        why = f"{common_reason}；{reason_prefix} {observed if observed is not None else '未核验'}/{total}"
        items.append(_coverage_item(
            f"watchlist-{suffix}", "自选研判", name, observed, total,
            impact=impact, source="本账户自选样本回执", updated_at=status.get("day"),
            reason=why, details=reasons, evidence=observed is not None,
        ))
    return items


def _market_intelligence_items(snapshot: Mapping[str, Any] | None, now: datetime) -> list[dict[str, Any]]:
    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    payload = snapshot.get("payload") if isinstance(snapshot.get("payload"), Mapping) else None
    if not payload:
        return [_item("market-intelligence-cache", "首页实时数据", "资讯与热点缓存", "unverified",
                      impact="medium", source="MarketIntelligenceService 缓存",
                      reason="页面数据尚未产生可读取的缓存；检查不会主动请求远程接口")]
    errors = payload.get("errors") if isinstance(payload.get("errors"), Mapping) else {}
    feeds = [
        ("jinshi", "金十快讯", payload.get("jinshi"), "medium"),
        ("ths_news", "同花顺快讯", payload.get("ths_news"), "medium"),
        ("sina_news", "新浪快讯", payload.get("sina_news"), "medium"),
        ("eastmoney_news", "东方财富资讯", payload.get("eastmoney_news"), "medium"),
    ]
    eastmoney = payload.get("eastmoney") if isinstance(payload.get("eastmoney"), Mapping) else {}
    feeds.extend([
        ("eastmoney_industry", "行业板块", eastmoney.get("industry_boards"), "medium"),
        ("eastmoney_concept", "概念板块", eastmoney.get("concept_boards"), "medium"),
        ("eastmoney_money_boards", "资金榜", eastmoney.get("money_boards"), "low"),
        ("eastmoney_hot_stocks", "热点股", eastmoney.get("hot_stocks"), "medium"),
        ("eastmoney_top_gainers", "涨幅榜", eastmoney.get("top_gainers"), "low"),
        ("eastmoney_changes", "实时异动", eastmoney.get("changes"), "low"),
    ])
    updated_at = str(payload.get("updated_at") or "") or None
    age_seconds = snapshot.get("age_seconds")
    stale = isinstance(age_seconds, (int, float)) and age_seconds > max(360, _safe_int(snapshot.get("ttl_seconds"), 180) * 2)
    items: list[dict[str, Any]] = []
    for key, name, rows, impact in feeds:
        count = len(rows) if isinstance(rows, list) else 0
        error = _safe_text(errors.get(key), 200)
        if stale and count:
            state = "stale"
        elif count and error:
            state = "partial"
        elif count:
            state = "complete"
        elif error:
            state = "missing"
        else:
            state = "unverified"
        reason = f"返回 {count} 条"
        if error:
            reason += f"；来源错误 {error}"
        elif not count:
            reason += "；没有错误回执，无法判断是有效空结果还是未取到数据"
        if stale:
            reason += f"；缓存年龄约 {int(age_seconds)} 秒"
        items.append(_item(
            f"feed-{key}", "首页实时数据", name, state, impact=impact,
            completed=1 if count and state == "complete" else 0, total=1,
            completion_pct=50.0 if state == "partial" else (100.0 if state == "complete" else 0.0),
            rows=count,
            source="市场资讯缓存", updated_at=updated_at, reason=reason,
        ))
    return items


def _market_pulse_items(snapshot: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    payload = snapshot.get("payload") if isinstance(snapshot.get("payload"), Mapping) else None
    if not payload:
        return [_item("market-pulse-cache", "首页实时数据", "指数与板块数据", "unverified",
                      impact="medium", source="MarketPulseService 缓存",
                      reason="页面尚无可读取的指数/板块缓存，检查不会主动请求远程接口")]
    stale = _safe_int(snapshot.get("age_seconds"), 0) > 600
    risk_indices = payload.get("risk_indices") if isinstance(payload.get("risk_indices"), list) else []
    total_indices = len(risk_indices)
    ready_indices = sum(1 for row in risk_indices if isinstance(row, Mapping) and row.get("as_of"))
    degraded = payload.get("degraded") if isinstance(payload.get("degraded"), Mapping) else {}
    index_state = _counts_state(ready_indices, total_indices, evidence=bool(risk_indices))
    if stale and index_state == "complete":
        index_state = "stale"
    items = [_item(
        "market-pulse-indices", "首页实时数据", "指数行情与风险风向", index_state,
        impact="high", completed=ready_indices, total=total_indices or None,
        source="MarketPulseService", updated_at=(payload.get("as_of") or {}).get("index") if isinstance(payload.get("as_of"), Mapping) else None,
        reason=f"有日期的指数 {ready_indices}/{total_indices}；降级标记 {bool(degraded.get('index'))}" + (f"；缓存年龄 {snapshot.get('age_seconds')} 秒" if stale else ""),
    )]
    sectors = payload.get("sectors") if isinstance(payload.get("sectors"), Mapping) else {}
    coverage = sectors.get("coverage") if isinstance(sectors.get("coverage"), Mapping) else {}
    sector_total = _safe_int(coverage.get("total"), 0)
    sector_eligible = _safe_int(coverage.get("eligible"), 0)
    sector_stale = _safe_int(coverage.get("stale"), 0)
    sector_state = "unverified" if not sectors else (
        "missing" if sectors.get("status") in {"no_data", "data_error"} or (not sector_total and degraded.get("sector")) else
        "partial" if degraded.get("sector") or sector_stale else
        "complete" if sector_total else "unverified"
    )
    if stale and sector_state == "complete":
        sector_state = "stale"
    sector_pct = None
    if sector_total:
        sector_pct = round(max(0, sector_total - sector_stale) / sector_total * 100, 1)
    items.append(_item(
        "market-pulse-sectors", "首页实时数据", "板块历史与拐点数据", sector_state,
        impact="medium", completed=sector_eligible if sector_total else None,
        total=sector_total or None, completion_pct=sector_pct, rows=sector_total or None,
        source="MarketPulseService", updated_at=(payload.get("as_of") or {}).get("sector") if isinstance(payload.get("as_of"), Mapping) else None,
        reason=f"状态 {sectors.get('status') or '未核验'}，板块覆盖 {sector_eligible}/{sector_total}，过期 {sector_stale}；降级标记 {bool(degraded.get('sector'))}",
    ))
    return items


def _policy_items(snapshot: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    payload = snapshot.get("payload") if isinstance(snapshot.get("payload"), Mapping) else None
    if not payload:
        return [_item("official-policy-cache", "首页实时数据", "官方政策与宏观信息", "unverified",
                      impact="low", source="OfficialPolicyService 缓存",
                      reason="官方信息尚未在本进程中读取；未把未访问当成失败")]
    sources = payload.get("sources") if isinstance(payload.get("sources"), list) else []
    items: list[dict[str, Any]] = []
    for row in sources:
        if not isinstance(row, Mapping):
            continue
        state_raw = str(row.get("status") or "")
        count = _safe_int(row.get("count"), 0)
        status = "complete" if state_raw == "ok" else "missing" if state_raw in {"unavailable", "error", "failed"} else "unverified" if state_raw == "empty" else "unverified"
        if _safe_int(snapshot.get("age_seconds"), 0) > 600 and status == "complete":
            status = "stale"
        reason = f"来源状态 {state_raw or '未知'}，读取 {count} 条"
        if row.get("error"):
            reason += f"；{_safe_text(row.get('error'), 160)}"
        items.append(_item(
            f"policy-{row.get('key') or row.get('platform') or len(items)}", "首页实时数据",
            str(row.get("platform") or row.get("key") or "官方信息源"), status,
            impact="low", completed=1 if state_raw == "ok" else 0, total=1,
            rows=count, source="官方政策列表缓存", updated_at=row.get("checked_at"), reason=reason,
        ))
    return items or [_item("official-policy-empty", "首页实时数据", "官方政策与宏观信息", "unverified",
                           impact="low", source="OfficialPolicyService 缓存", reason="缓存中没有逐源检查结果")]


def _sync_items(
    sync_summary: Mapping[str, Any] | None,
    db_truth: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    summary = sync_summary if isinstance(sync_summary, Mapping) else {}
    items: list[dict[str, Any]] = []
    success_states = {"ok", "ready", "success", "complete", "completed"}
    for source, statuses in sorted(summary.items()):
        if not isinstance(statuses, Mapping):
            continue
        total = sum(_safe_int(count) for count in statuses.values())
        completed = sum(_safe_int(count) for status, count in statuses.items() if str(status).lower() in success_states)
        failed = max(0, total - completed)
        reason = f"最近 24 小时同步回执：成功 {completed} 次，失败/其他状态 {failed} 次"
        details = [f"{status}: {count}" for status, count in statuses.items()]
        items.append(_coverage_item(
            f"sync-{source}", "同步回执", f"{source} 同步任务", completed, total,
            impact="low", source="sync_log（最近 24 小时）", reason=reason, details=details,
        ))
    if not items:
        truth = db_truth if isinstance(db_truth, Mapping) else {}
        if _safe_int(truth.get("md_covered"), 0) > 0:
            items.append(_item(
                "sync-log-empty", "同步回执", "旧版通用同步日志", "not_expected", impact="low",
                source="sync_log（已停用）",
                reason="当前采用免费 Baostock 直写 SQLite，不再依赖旧版通用同步日志表",
            ))
        else:
            items.append(_item(
                "sync-log-empty", "同步回执", "通用同步日志", "unverified", impact="low",
                source="sync_log（最近 24 小时）",
                reason="最近 24 小时没有通用同步日志；盘后采集和缓存数据由独立回执检查",
            ))
    return items


def build_data_integrity_audit(
    *,
    worker_status: Mapping[str, Any] | None = None,
    watchlist_status: Mapping[str, Any] | None = None,
    market_intelligence_snapshot: Mapping[str, Any] | None = None,
    market_pulse_snapshot: Mapping[str, Any] | None = None,
    policy_snapshot: Mapping[str, Any] | None = None,
    sync_summary: Mapping[str, Any] | None = None,
    db_truth: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return per-dataset evidence, completion ratio, and impact-weighted score."""
    now = now or datetime.now(timezone.utc)
    items = [
        *_eod_items(worker_status, db_truth=db_truth),
        *_watchlist_items(watchlist_status, db_truth=db_truth),
        *_market_intelligence_items(market_intelligence_snapshot, now),
        *_market_pulse_items(market_pulse_snapshot),
        *_policy_items(policy_snapshot),
        *_sync_items(sync_summary, db_truth=db_truth),
    ]
    countable = [row for row in items if row["counted"]]
    status_counts = {key: sum(1 for row in countable if row["state"] == key)
                     for key in ("complete", "partial", "missing", "stale", "unverified")}
    total_weight = sum(row["impact_weight"] for row in countable)
    score_sum = 0.0
    affected_weight = 0.0
    high_impact_incomplete = 0
    for row in countable:
        state = row["state"]
        pct = row.get("completion_pct")
        contribution = (float(pct) / 100.0) if isinstance(pct, (int, float)) else 0.0
        if state == "stale":
            contribution = 0.0
        elif state == "complete":
            contribution = 1.0
        score_sum += row["impact_weight"] * contribution
        affected_weight += row["impact_weight"] * (1.0 - contribution)
        if state != "complete" and row["impact"] in {"critical", "high"}:
            high_impact_incomplete += 1
    return {
        "success": True,
        "generated_at": now.astimezone().isoformat(timespec="seconds"),
        "read_only": True,
        "scope": "主要页面缓存、盘后冻结与落库回执、自选样本回执、最近 24 小时通用同步日志",
        "note": "检查只读当前缓存与本地回执，不触发远程补采。没有来源回执的数据标为未核验，不按失败伪报。关闭或退役的数据项不计入完成率。",
        "summary": {
            "item_count": len(countable),
            "excluded_count": len(items) - len(countable),
            "status_counts": status_counts,
            "item_completion_pct": round(status_counts["complete"] / len(countable) * 100, 1) if countable else 0.0,
            "weighted_completion_pct": round(score_sum / total_weight * 100, 1) if total_weight else 0.0,
            "affected_impact_pct": round(affected_weight / total_weight * 100, 1) if total_weight else 0.0,
            "high_impact_incomplete": high_impact_incomplete,
        },
        "items": items,
    }

