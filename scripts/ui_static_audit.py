"""Cold-blooded full-repo UI static auditor for Lumo Trade.

Mechanically checks:
  1. Conflicting legacy/demo/mystical templates & routes still present in repo
  2. Missing DOM IDs referenced by JS (`$('#id')` / `getElementById('id')`) in stock_analysis_home.html
  3. High-severity UI logic bugs:
     - `高危回避` falling into neutral/else branch
     - `td.direction || '震荡'` fabricating direction on missing backend field
     - Old `跌破防守` or fabricated `量能达标 · 可结合支撑关注`
     - Missing `#toast` element
     - Fake redline verification when `items` is empty
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HOME_HTML = ROOT / "webui" / "templates" / "stock_analysis_home.html"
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
    robyn = ROBYN_APP.read_text(encoding="utf-8")

    # 1. Legacy files & routes
    present_legacy_files = [p for p in FORBIDDEN_LEGACY_FILES if (ROOT / p).exists()]
    present_legacy_routes = [
        r for r in FORBIDDEN_LEGACY_ROUTES
        if f"@_native_get({r})" in robyn
    ]

    # 2. DOM IDs vs JS IDs in stock_analysis_home.html
    # Strip <script> blocks when scanning static HTML IDs, AND also collect dynamically created id="..."
    dom_ids = set(re.findall(r'\bid=["\']([A-Za-z0-9_-]+)["\']', html))
    js_ids = set(re.findall(r'(?:\$\(\s*["\']#|getElementById\(\s*["\'])([A-Za-z0-9_-]+)["\']', html))
    missing_ids = sorted(js_ids - dom_ids)

    # 3. High-severity UI semantic checks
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
    }
    failed_checks = [k for k, v in checks.items() if not v]

    return {
        "legacy_files_remaining": present_legacy_files,
        "legacy_routes_remaining": present_legacy_routes,
        "dom_id_count": len(dom_ids),
        "js_id_count": len(js_ids),
        "missing_js_id_count": len(missing_ids),
        "missing_js_ids": missing_ids,
        "semantic_checks": checks,
        "failed_semantic_checks": failed_checks,
        "pass": (
            not present_legacy_files
            and not present_legacy_routes
            and len(missing_ids) == 0
            and not failed_checks
        ),
    }


if __name__ == "__main__":
    res = run_audit()
    print(json.dumps(res, ensure_ascii=False, indent=2))
