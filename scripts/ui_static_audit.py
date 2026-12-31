"""Cold-blooded full-repo UI static auditor for Lumo Trade.

Exits non-zero (1) if ANY check fails so CI cannot silently pass on failure.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HOME_HTML = ROOT / "webui" / "templates" / "stock_analysis_home.html"
C6_HTML = ROOT / "webui" / "templates" / "c6_research.html"
ROBYN_APP = ROOT / "webui" / "robyn_app.py"

FORBIDDEN_LEGACY_FILES = [
    "webui/gann_square_chart.html",
    "webui/gann_time_space_forecast.html",
    "webui/templates/market_particles.html",
    "webui/templates/activation.html",
    "webui/templates/jvquant_settings_panel.html",
    "webui/static/lumo_jvquant_settings.js",
    "webui/templates/desktop.html",
    "webui/templates/index.html",
]

FORBIDDEN_LEGACY_ROUTES = [
    '"/particles"',
    '"/prediction"',
    '"/activate"',
    '"/desktop"',
    '"/desktop/:page"',
]


def run_audit() -> dict[str, Any]:
    html = HOME_HTML.read_text(encoding="utf-8")
    live_html = html + (C6_HTML.read_text(encoding="utf-8") if C6_HTML.exists() else "")
    robyn = ROBYN_APP.read_text(encoding="utf-8")

    # 1. Legacy files & routes
    present_legacy_files = [p for p in FORBIDDEN_LEGACY_FILES if (ROOT / p).exists()]
    present_legacy_routes = [
        r for r in FORBIDDEN_LEGACY_ROUTES
        if f"@_native_get({r})" in robyn
    ]

    # 2. Zero-referenced static JS & CSS files
    static_js = sorted(p.name for p in (ROOT / "webui" / "static").glob("*.js"))
    unused_static_js = [f for f in static_js if f not in live_html]
    static_css = sorted(p.name for p in (ROOT / "webui" / "static").glob("*.css"))
    unused_static_css = [f for f in static_css if f not in live_html]

    # 3. DOM IDs vs JS IDs in stock_analysis_home.html
    html_no_script = re.sub(r"<script[\s\S]*?</script>", "", html)
    raw_dom_ids = re.findall(r'\bid=["\']([A-Za-z0-9_-]+)["\']', html_no_script)
    duplicate_dom_ids = sorted({i for i in raw_dom_ids if raw_dom_ids.count(i) > 1})
    dom_ids = set(re.findall(r'\bid=["\']([A-Za-z0-9_-]+)["\']', html))
    js_ids = set(re.findall(r'(?:\$\(\s*["\']#|getElementById\(\s*["\'])([A-Za-z0-9_-]+)["\']', html))
    missing_ids = sorted(js_ids - dom_ids)

    # 4. High-severity UI semantic & wiring checks
    checks = {
        "has_toast_dom": "toast" in dom_ids,
        "has_high_risk_advice_branch": "td.direction === '高危回避'" in html or 'td.direction === "高危回避"' in html,
        "no_fabricated_neutral_on_missing_dir": "td.direction || '震荡'" not in html and 'td.direction || "震荡"' not in html,
        "no_fabricated_volume_support_copy": "量能达标 · 可结合支撑关注" not in html,
        "no_old_support_defense_copy": "跌破防守" not in html,
        "no_static_shield_6_rules": "运行中 · 6条硬规则" not in html and "运行中·6条硬规则" not in html,
        "has_direction_col_in_main_table": "方向 / T+1参考" in html or "方向定性" in html,
        "no_fake_redline_verified_when_empty": "items.length === 0" in html or "未核验（缺少红线明细）" in html,
        "no_lying_formal_verified_heading": "正式验证通过 ${passedStocks.length} 只" not in html,
        "has_conclusion_hierarchy_note": "主从口径：" in html,
        "wires_official_verdict_in_ui": "official_verdict" in html,
        "wires_catalyst_event_in_ui": "catalyst_event" in html,
        "wires_versioned_stats_in_ui": "stats_by_formula_version" in html,
        "no_hardcoded_v2_model_version": "Lumo-A股低波反转+隔夜催化v2" not in robyn,
        "no_dead_desktop_links_in_home": "/desktop/" not in html,
        "no_dead_desktop_links_in_c6": "/desktop/" not in (C6_HTML.read_text(encoding="utf-8") if C6_HTML.exists() else ""),
        "no_retired_legacy_api_routes": not any(
            f'@_native_get("{r}")' in robyn or f'@_native_post("{r}")' in robyn
            for r in ("/api/license/status", "/api/market-cloud", "/api/trading-plans", "/api/quant-radar/overview")
        ),
        "has_watchlist_add_remove_ui": "quickWatchlistAddBtn" in dom_ids and "quickWatchlistRemoveBtn" in dom_ids,
        "no_duplicate_html_ids_in_home": len(duplicate_dom_ids) == 0,
        "no_unused_static_css": len(unused_static_css) == 0,
        "no_tabnabbing_blank_links": 'target="_blank" rel="noreferrer"' not in live_html,
        "no_retired_paper_and_star_orbit_routes": not any(
            f'@_native_get("{r}")' in robyn or f'@_native_post("{r}")' in robyn
            for r in ("/api/paper/account", "/api/star-orbit", "/api/futures/overview", "/api/ai-brief/status", "/api/command-center/overview")
        ),
        "no_ssl_verify_false_in_sentiment": "verify=False" not in (ROOT / "analysis" / "investor_sentiment.py").read_text(encoding="utf-8"),
        "no_bare_except_in_forecast_track": re.search(r"^\s*except\s*:\s*$", (ROOT / "analysis" / "forecast_track_service.py").read_text(encoding="utf-8"), re.M) is None,
        "no_retired_m1_api_routes": not any(
            f'@_native_get("{r}")' in robyn or f'@_native_post("{r}")' in robyn
            for r in ("/api/settings/data-sources", "/api/data/ensure", "/api/pattern-search/backtest", "/api/snapshot", "/api/market/board-stocks", "/api/notifications/events")
        ),
        "no_dead_if_false_in_forecast_track": "if False and" not in (ROOT / "analysis" / "forecast_track_service.py").read_text(encoding="utf-8"),
        "explicit_cn_tz_in_core": 'ZoneInfo("Asia/Shanghai")' in (ROOT / "webui" / "core.py").read_text(encoding="utf-8"),
        "explicit_cn_tz_in_forecast_track": 'ZoneInfo("Asia/Shanghai")' in (ROOT / "analysis" / "forecast_track_service.py").read_text(encoding="utf-8"),
        "no_bare_except_in_core_py": re.search(r"^\s*except\s*:\s*$", (ROOT / "webui" / "core.py").read_text(encoding="utf-8"), re.M) is None,
        "no_raw_open_leak_in_akshare_adapter": 'detail = open(error_path' not in (ROOT / "data_store" / "akshare_adapter.py").read_text(encoding="utf-8"),
        "no_dead_resolve_desktop_page_in_core": "def resolve_desktop_page(" not in (ROOT / "webui" / "core.py").read_text(encoding="utf-8"),
        "no_dead_capital_backfill_job_in_core": "def _run_capital_backfill_job(" not in (ROOT / "webui" / "core.py").read_text(encoding="utf-8"),
        "no_dead_build_six_day_comparison_js": "function buildSixDayComparison(" not in html,
        "no_dead_batch_analysis_status_summary_js": "function batchAnalysisStatusSummary(" not in html,
        "explicit_cn_tz_in_schema_py": 'ZoneInfo("Asia/Shanghai")' in (ROOT / "data_store" / "schema.py").read_text(encoding="utf-8"),
        "explicit_cn_tz_in_investor_sentiment": 'ZoneInfo("Asia/Shanghai")' in (ROOT / "analysis" / "investor_sentiment.py").read_text(encoding="utf-8"),
        "no_dead_opportunity_pattern_backtest_job": "def _run_opportunity_pattern_backtest_job(" not in (ROOT / "webui" / "core.py").read_text(encoding="utf-8"),
        "no_bare_except_in_scripts_dir": all(
            re.search(r"^[ \t]*except\s*:\s*$", p.read_text(encoding="utf-8", errors="ignore"), re.M) is None
            for p in (ROOT / "scripts").rglob("*.py")
        ),
        "ci_runs_full_compileall": "compileall -q analysis data_store webui" in (ROOT / ".github" / "workflows" / "ci-core-tests.yml").read_text(encoding="utf-8"),
        "ci_runs_ui_static_audit": "python scripts/ui_static_audit.py" in (ROOT / ".github" / "workflows" / "ci-core-tests.yml").read_text(encoding="utf-8"),
        "no_duplicate_html_ids_in_c6": len(set(re.findall(r'\bid=["\']([A-Za-z0-9_-]+)["\']', re.sub(r"<script[\s\S]*?</script>", "", C6_HTML.read_text(encoding="utf-8"))))) == len(re.findall(r'\bid=["\']([A-Za-z0-9_-]+)["\']', re.sub(r"<script[\s\S]*?</script>", "", C6_HTML.read_text(encoding="utf-8")))),
        "no_console_log_in_home_and_c6": "console.log(" not in live_html,
    }
    failed_checks = [k for k, v in checks.items() if not v]

    return {
        "legacy_files_remaining": present_legacy_files,
        "legacy_routes_remaining": present_legacy_routes,
        "unused_static_js": unused_static_js,
        "unused_static_css": unused_static_css,
        "duplicate_dom_ids": duplicate_dom_ids,
        "dom_id_count": len(dom_ids),
        "js_id_count": len(js_ids),
        "missing_js_id_count": len(missing_ids),
        "missing_js_ids": missing_ids,
        "semantic_checks": checks,
        "failed_semantic_checks": failed_checks,
        "pass": (
            not present_legacy_files
            and not present_legacy_routes
            and not unused_static_js
            and len(missing_ids) == 0
            and not failed_checks
        ),
    }


if __name__ == "__main__":
    res = run_audit()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["pass"] else 1)
