"""Escaped, read-only HTML renderer for main-directory research snapshots."""
from __future__ import annotations

from html import escape
import json
from typing import Any
from urllib.parse import urlsplit


_STATUS = {
    "unknown": "数据未知 / 尚无可信证据",
    "not_confirmed": "候选存在，但尚未验证",
    "complete": "覆盖完整",
    "partial": "覆盖不完整",
    "abstain": "模型弃权：当前不输出方向",
    "unavailable": "数据或运行条件不可用",
    "available": "已取得可用观测（覆盖完整性仍需核实）",
    "up": "候选方向：看涨（研究结果）",
    "down": "候选方向：看跌（研究结果）",
    "flat": "标签为平盘",
    "matured": "复盘标签已成熟",
    "immature": "复盘标签未成熟",
    "missing": "复盘数据缺失",
    "invalid": "复盘数据无效",
}


def _safe_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return value


def _json_block(value: Any) -> str:
    return escape(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, default=str))


def render_research_index(records: list[dict[str, Any]]) -> str:
    rows = []
    for row in records:
        payload = row.get("payload") if isinstance(row, dict) and isinstance(row.get("payload"), dict) else {}
        snapshot_id = payload.get("snapshot_id")
        if not isinstance(snapshot_id, str):
            continue
        if row.get("integrity_status") == "invalid":
            reason = row.get("integrity_reason")
            reason_text = reason if isinstance(reason, str) and reason else "snapshot_ledger_invalid"
            rows.append(
                f'<tr><td>unknown</td><td>unknown</td><td>账本校验失败，已拒绝展示</td>'
                f'<td>{escape(reason_text)}</td><td>快照 {escape(snapshot_id)}；详情不可用</td></tr>'
            )
            continue
        instrument = escape(str(payload.get("instrument_id", "unknown")))
        anchor = escape(str(payload.get("anchor_at", "unknown")))
        status = escape(_STATUS.get(str(payload.get("output_status", "unknown")), str(payload.get("output_status", "unknown"))))
        reasons = escape(", ".join(str(item) for item in payload.get("reason_codes", []) if isinstance(item, str)))
        rows.append(f'<tr><td>{instrument}</td><td>{anchor}</td><td>{status}</td><td>{reasons}</td><td><a href="/api/research/knowledge/report/{escape(snapshot_id, quote=True)}">查看快照</a></td></tr>')
    body = "".join(rows) or '<tr><td colspan="5">暂无研究快照；历史缺少的数据不会被回填成已知。</td></tr>'
    return """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Lumo 研究知识网</title>
<style>body{font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;background:#f3f6fb;color:#182230;padding:24px}main{max-width:1120px;margin:auto}.card{background:#fff;border:1px solid #dbe4ef;border-radius:12px;padding:20px}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:10px;border-bottom:1px solid #e4eaf2}.muted{color:#61738b}a{color:#245be8}</style></head><body><main><section class="card"><h1>Lumo 研究知识网</h1><p class="muted">已挂载到主目录；数据保存于运行时研究卷。当前仍不覆盖正式评分、推荐或交易链路，未知、未验证、弃权和不可用状态分别保留。</p><table><thead><tr><th>证券</th><th>锚点</th><th>状态</th><th>原因</th><th>详情</th></tr></thead><tbody>__ROWS__</tbody></table></section></main></body></html>""".replace("__ROWS__", body)


def render_snapshot_report(record: dict[str, Any], *, mature_label: dict[str, Any] | None = None) -> str:
    """Render fixed long/year/20-day, evidence, counterexample and review sections."""
    if not isinstance(record, dict) or not isinstance(record.get("payload"), dict):
        raise ValueError("stored_snapshot_record_required")
    snapshot = record["payload"]
    metadata = snapshot.get("metadata") if isinstance(snapshot.get("metadata"), dict) else {}
    windows = metadata.get("time_windows") if isinstance(metadata.get("time_windows"), dict) else {}
    known_windows = (
        ("上市以来背景", "long_term"),
        ("近一年状态", "one_year"),
        ("最近20个交易日", "twenty_trading_days"),
    )
    window_html = []
    for title, key in known_windows:
        value = windows.get(key, "unknown")
        if isinstance(value, dict):
            status_label = _STATUS.get(str(value.get("status", "unknown")), "状态未知")
            coverage_label = _STATUS.get(str(value.get("coverage_status", "unknown")), "覆盖范围未知")
            dates = f"{value.get('start_date') or '未知'} 至 {value.get('end_date') or '未知'}"
            count = value.get("bar_count", 0)
            heading = f"<p><b>{escape(status_label)}</b>；覆盖：{escape(coverage_label)}</p><p>实际观测：{escape(str(dates))}；有效日线 {escape(str(count))} 条</p>"
        else:
            heading = f"<p><b>{escape(_STATUS.get(str(value), '状态未知'))}</b></p>"
        window_html.append(f"<section><h2>{escape(title)}</h2>{heading}<pre>{_json_block(value)}</pre></section>")
    status = snapshot.get("output_status", "unknown")
    reason_codes = snapshot.get("reason_codes", [])
    retrieval = metadata.get("retrieval_snapshot", {})
    feature_values = metadata.get("feature_values", {})
    candidate_forecasts = metadata.get("candidate_forecasts", {})
    refs = metadata.get("input_refs", [])
    sources = retrieval.get("evidence_hits", []) if isinstance(retrieval, dict) else []
    if not isinstance(sources, list) or not sources:
        evidence_by_point: dict[str, dict[str, Any]] = {}
        candidate_groups = []
        if isinstance(retrieval, dict):
            for field in ("semantic_candidates", "fused_candidates"):
                values = retrieval.get(field)
                if isinstance(values, list):
                    candidate_groups.extend(values)
        for candidate in candidate_groups:
            if not isinstance(candidate, dict):
                continue
            for evidence in candidate.get("semantic_evidence_hits", []):
                if not isinstance(evidence, dict):
                    continue
                point_id = evidence.get("point_id")
                if isinstance(point_id, str) and point_id:
                    evidence_by_point[point_id] = evidence
        sources = [evidence_by_point[key] for key in sorted(evidence_by_point)]
    source_html = []
    for item in sources if isinstance(sources, list) else []:
        if not isinstance(item, dict):
            continue
        can_display = item.get("display_allowed") is True
        title = escape(str(item.get("title") if can_display else item.get("doc_id") or "来源材料"))
        uri = _safe_url(item.get("source_uri")) if can_display else None
        link = f'<a href="{escape(uri, quote=True)}" rel="noopener noreferrer">{title}</a>' if uri else title
        excerpt = escape(str(item.get("text", ""))) if can_display else "该来源仅允许内部研究，不在页面展示原文。"
        source_html.append(f"<li>{link}<pre>{excerpt}</pre><small>来源：{escape(str(item.get('source_id', 'unknown')))}；发布时间：{escape(str(item.get('published_at', 'unknown')))}；首次收录：{escape(str(item.get('first_seen_at', 'unknown')))}；索引时间：{escape(str(item.get('indexed_at', 'unknown')))}；内容哈希：{escape(str(item.get('content_sha256', 'unknown')))}；片段哈希：{escape(str(item.get('text_sha256', 'unknown')))}；Embedding：{escape(str(item.get('embedding_model_version', 'unknown')))}；索引：{escape(str(item.get('index_version', 'unknown')))}；相似度：{escape(str(item.get('score', 'unknown')))}；展示权限：{'允许' if can_display else '未允许'}</small></li>")
    if not source_html:
        source_html.append("<li>无可展示的语义证据；不得据此推断为利好或利空。</li>")
    label = mature_label.get("payload") if isinstance(mature_label, dict) and isinstance(mature_label.get("payload"), dict) else metadata.get("mature_label", {})
    review_text = _STATUS.get(label.get("status"), "复盘状态未知") if isinstance(label, dict) else "复盘状态未知"
    case_retrieval = {
        "semantic_scope": retrieval.get("semantic_scope", "same_instrument") if isinstance(retrieval, dict) else "unknown",
        "channel_status": retrieval.get("channel_status", {}) if isinstance(retrieval, dict) else {},
        "policy_config": retrieval.get("policy_config", {}) if isinstance(retrieval, dict) else {},
        "semantic_candidates": retrieval.get("semantic_candidates", []) if isinstance(retrieval, dict) else [],
        "price_shape_candidates": retrieval.get("price_shape_candidates", []) if isinstance(retrieval, dict) else [],
        "fused_candidates": retrieval.get("fused_candidates", []) if isinstance(retrieval, dict) else [],
        "intersection": retrieval.get("intersection", []) if isinstance(retrieval, dict) else [],
        "counterexamples": retrieval.get("counterexamples", []) if isinstance(retrieval, dict) else [],
        "controls": retrieval.get("controls", []) if isinstance(retrieval, dict) else [],
        "filter_counts": retrieval.get("filter_counts", {}) if isinstance(retrieval, dict) else {},
        "channel_excluded": retrieval.get("channel_excluded", {}) if isinstance(retrieval, dict) else {},
        "search_diagnostics": retrieval.get("search_diagnostics", {}) if isinstance(retrieval, dict) else {},
        "quotas": retrieval.get("quotas", {}) if isinstance(retrieval, dict) else {},
    }
    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lumo 研究快照</title><style>
body{font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;background:#f3f6fb;color:#182230;margin:0;padding:24px}
main{max-width:1120px;margin:auto}.card{background:#fff;border:1px solid #dbe4ef;border-radius:12px;padding:20px;margin:14px 0}
h1{font-size:26px;margin:0 0 8px}h2{font-size:18px;margin:0 0 8px}.status{padding:10px 14px;background:#fff4e8;border:1px solid #ffd7ae;border-radius:8px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f7f9fc;padding:12px;border-radius:8px;margin:6px 0}
.muted{color:#61738b}a{color:#245be8}li{margin:10px 0}
</style></head><body><main>
<header class="card"><h1>Lumo 个股知识网研究快照</h1>
<div>证券：<b>__INSTRUMENT__</b>　锚点：<b>__ANCHOR__</b>　目标：<b>__TARGET__</b></div>
<p class="status">__STATUS__</p><p>原因：__REASONS__</p>
<div class="muted">运行ID：__SNAPSHOT__　模型：__MODEL__　因子集：__FACTOR_SET__　校准：__CALIBRATION__</div>
<p>方向输出属于主目录研究链路；工程报告不代表预测有效，也不构成交易建议。</p></header>
<div class="grid">__WINDOWS__</div>
<section class="card"><h2>候选因素与输入状态</h2><pre>__FEATURES__</pre><div class="muted">输入引用：__REFS__</div></section>
<section class="card"><h2>三日候选与对照</h2><p class="status">研究对照：不覆盖现行预测、评分或推荐；C1 参数未验证，不代表概率或收益。</p><pre>__CANDIDATE_FORECASTS__</pre></section>
<section class="card"><h2>可展示的原始证据引用</h2><ul>__SOURCES__</ul><p class="muted">研究检索结果不等于可展示原文；受限来源只保留 ID 与哈希。</p></section>
<section class="card"><h2>事件语义与行情形态案例</h2><pre>__CASES__</pre><p class="muted">跨股票语义案例仅通过锚点前审核的共享实体关系进入；形态案例仍限同一证券。相似度不是因果关系或上涨概率。</p></section>
<section class="card"><h2>三日复盘</h2><b>__LABEL_STATUS__</b><pre>__LABEL__</pre></section>
<footer class="muted">unknown=数据无法证实；not_confirmed=候选证据尚未验证；abstain=输入可用但模型弃权；unavailable=必要输入或服务不可用。</footer>
</main></body></html>""".replace("__INSTRUMENT__", escape(str(snapshot.get("instrument_id", "unknown")))) \
        .replace("__ANCHOR__", escape(str(snapshot.get("anchor_at", "unknown")))) \
        .replace("__TARGET__", escape(str(snapshot.get("target_version", "unknown")))) \
        .replace("__STATUS__", escape(_STATUS.get(status, str(status)))) \
        .replace("__REASONS__", escape(", ".join(str(item) for item in reason_codes) if isinstance(reason_codes, list) else "unknown")) \
        .replace("__SNAPSHOT__", escape(str(snapshot.get("snapshot_id", "unknown")))) \
        .replace("__MODEL__", escape(str(snapshot.get("model_version", "unknown")))) \
        .replace("__FACTOR_SET__", escape(str(snapshot.get("factor_set_version", "unknown")))) \
        .replace("__CALIBRATION__", escape(str(snapshot.get("calibration_status", "unknown")))) \
        .replace("__WINDOWS__", "".join(window_html)) \
        .replace("__FEATURES__", _json_block(feature_values)) \
        .replace("__CANDIDATE_FORECASTS__", _json_block(candidate_forecasts)) \
        .replace("__REFS__", _json_block(refs)) \
        .replace("__SOURCES__", "".join(source_html)) \
        .replace("__CASES__", _json_block(case_retrieval)) \
        .replace("__LABEL_STATUS__", escape(review_text)) \
        .replace("__LABEL__", _json_block(label))
