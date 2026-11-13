"""Browser-level C6 research-page flow using intercepted synthetic APIs only."""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = Path(os.environ.get("C6_BROWSER_OUT", ROOT / "lab_tmp" / "c6v3" / "browser-c6-research" )).resolve()
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
TOKEN = "fixture-token-research-smoke-only"
UNSAFE_SOURCE = "<img src=x onerror=alert(1)>"
FAKE_RECEIVE_TIME = "2030-01-01T00:00:00Z"
SNAPSHOT_TIME = "2026-11-04T08:45:00"

template = (ROOT / "webui" / "templates" / "c6_research.html").read_text(encoding="utf-8")
template = template.replace("{{ asset_v('lumo_c6_quote_snapshot.js') }}", "browser-smoke")
template = template.replace("{{ asset_v('lumo_c6_daily_forecast.js') }}", "browser-smoke")
assert "{{" not in template, "unrendered template expression"

quote_script = (ROOT / "webui" / "static" / "lumo_c6_quote_snapshot.js").read_text(encoding="utf-8")
forecast_script = (ROOT / "webui" / "static" / "lumo_c6_daily_forecast.js").read_text(encoding="utf-8")
dates = []
day = __import__("datetime").date(2026, 8, 3)
while len(dates) < 64:
    if day.weekday() < 5:
        dates.append(day.isoformat())
    day += __import__("datetime").timedelta(days=1)
records = []
for index, date in enumerate(dates):
    close = 20.0 + index * 0.03
    records.append({"date": date, "open": close, "high": close * 1.01,
                    "low": close * 0.99, "close": close})

requests: list[dict] = []
page_errors: list[str] = []
evaluation_failure = False
formal_runs: list[dict] = []
preview_runs: list[dict] = []

summary = {
    "effect_status": "not_confirmed",
    "summary_sha256": "a" * 64,
    "source": {
        "dataset": UNSAFE_SOURCE, "qlib_version": "fixture", "confirmation_start": "unknown",
        "confirmation_end": "unknown", "confirmation_sessions": 0,
        "raw_evidence_sha256": "b" * 64,
    },
    "horizons": [{"sessions": 1, "requested": 5, "scored": 0,
                   "direction_vs_cross_section_mean": 0, "mean_daily_rank_ic": 0,
                   "mae_z": 0, "zero_score_mae_z": 0}],
    "limitations": [UNSAFE_SOURCE],
}
f3_evidence_summary = {
    "formal_f3_acceptance": "not_accepted",
    "effect_status": "not_confirmed",
    "runner_execution": {
        "status": "execution_verified",
        "run_id": "synthetic-f3-runner-fixture",
        "qlib_version": "0.9.7",
        "forecast_expected": 3866,
        "forecast_verified": 3866,
        "result_sha256": "c" * 64,
        "acceptance_status": "not_accepted",
        "effect_status": "not_confirmed",
        "trading_artifacts_allowed": False,
    },
    "scope": {
        "bar_artifacts": {"completed": 5252, "expected": 5252},
        "sampled_securities": 100,
        "sessions": 261,
        "coverage_rows": 26100,
        "observed_bar_rows": 25734,
        "missing_member_bars": 0,
        "latest_snapshot": {"date": "2026-11-04", "rows": 7448},
    },
    "adjustments_and_events": {
        "factor_artifacts": 100,
        "factor_rows": 106,
        "dividend_artifacts": 200,
        "dividend_rows": 173,
        "reconciled_factor_date_categories": {
            "cash_dividend_ex_dates": 3,
            "restructuring_or_capital_conversion_resumptions": 2,
            "initial_listings": 2,
        },
    },
    "raw_intake_audit": {
        "audit_run": "run-72",
        "audit_status": "passed_for_selected_exploratory_scope",
        "audit_report": "C6_F3_R05_FULL_SCOPE_REQUEST_IDENTITY_AUDIT_RUN72_20261107.md",
        "audit_report_sha256": "62951d684852505f7e2f1a8717c16864830e8c74403fe56a5c5a6f3ab4c7fde4",
        "manifest_sha256": "782d44e4b6502ca06aba0530e81ac55c4f407e36141d81e9cf47848cffd3456f",
        "request_start": "2025-10-01",
        "request_end": "2026-11-04",
        "checked_artifacts": 5815,
        "bar_instrument_files": 5252,
        "bar_rows": 1355877,
        "universe_snapshots": 261,
        "universe_snapshot_rows": 1880509,
        "same_date_membership_gaps": 0,
        "factor_sample_files": 100,
        "factor_rows": 106,
        "dividend_artifacts": 200,
        "dividend_rows": 173,
        "coverage_note": "5252 lexicographically selected SH-format symbols capped by max-instruments; universe snapshots retain provider-returned SH/SZ-format rows only; no source knowledge-time or rights proof",
        "provider_data_use_rights": "not_independently_confirmed",
        "historical_point_in_time_completeness": "not_proven",
        "provider_publication_or_knowledge_time": "not_provided",
        "formal_f3_acceptance": "not_accepted",
        "prospective_forecast_effect": "not_confirmed",
    },
    "gates": {
        "provider_data_use_rights": "unconfirmed",
        "historical_point_in_time_completeness": "unconfirmed",
        "provider_publication_or_knowledge_time": "unconfirmed",
        "complete_corporate_action_and_revision_ledger": "unconfirmed",
    },
}
preview = {
    "success": True,
    "compatibility_status": "not_confirmed",
    "evidence_reasons": ["browser_supplied_rows_are_not_authenticated", "forecast_quality_not_validated"],
    "forecast": {
        "model_ref": {"model_id": "B1", "model_version": "fixture"},
        "anchor": {"date": records[-1]["date"], "price": records[-1]["close"]},
        "target_contract": {"version": "close-session-return-v1"},
        "input_ref": {"source": "synthetic-browser-fixture"},
        "input_evidence_ref": {"decision_cutoff": "unknown"},
        "request_id": "synthetic-preview-request",
        "horizon_results": [{"horizon_sessions": horizon, "point_price": records[-1]["close"],
                              "point_return": 0.0, "target_date": dates[-1]} for horizon in (1, 2, 3)],
    },
}
evaluation = {
    "success": True,
    "requested_forecast_denominator": 5,
    "archive_scope": {"total_validated_forecasts": 1005, "evaluated_forecasts": 5,
                      "omitted_forecasts": 1000, "truncated": True},
    "effect_status": "not_confirmed",
    "acceptance_status": "not_accepted",
    "models": [{"model_id": "B1", "model_version": "fixture", "model_label": "B1 合成归档",
                "horizons": {str(h): {"requested_denominator": 5, "scored_denominator": 2,
                                       "coverage": 0.4} for h in (1, 2, 3)}}],
}

with sync_playwright() as playwright:
    executable = os.environ.get("C6_CHROME_EXECUTABLE")
    options = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-background-networking", "--disable-component-update",
                 "--disable-sync", "--disable-default-apps", "--no-first-run",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"],
    }
    if executable:
        options["executable_path"] = executable
    browser = playwright.chromium.launch(**options)
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.on("pageerror", lambda error: page_errors.append(str(error)))

    def handle(route):
        request = route.request
        if not request.url.startswith("http://c6.test/"):
            raise AssertionError(f"unexpected browser origin: {request.url}")
        parsed = urlparse(request.url)
        path = parsed.path
        requests.append({"path": path, "method": request.method})
        if path == "/":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=template)
        elif path == "/static/lumo_c6_quote_snapshot.js":
            route.fulfill(status=200, content_type="text/javascript", body=quote_script)
        elif path == "/static/lumo_c6_daily_forecast.js":
            route.fulfill(status=200, content_type="text/javascript", body=forecast_script)
        elif path == "/api/c6/research-summary":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(summary))
        elif path == "/api/c6/f3-evidence-summary":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(f3_evidence_summary))
        elif path == "/api/stock-kline/600460.SH":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "success": True,
                "data": {"available": True, "period": "daily", "records": records,
                         "quoted": True,
                         "source": UNSAFE_SOURCE, "data_received_at": FAKE_RECEIVE_TIME,
                         "quote_updated_at": SNAPSHOT_TIME,
                         "quote": {"price": 21.23, "quote_date": dates[-1], "source": UNSAFE_SOURCE,
                                   "received_at": FAKE_RECEIVE_TIME, "post_close_verified": True,
                                   "forecast_input_allowed": True}},
            }))
        elif path == "/api/daily-forecast/preview":
            body = request.post_data_json
            assert body["code"] == "600460.SH"
            assert body["model"] == "B1", body
            assert "quote" not in body["kline_payload"] and "quote_updated_at" not in body["kline_payload"], body
            preview_runs.append(body)
            route.fulfill(status=200, content_type="application/json", body=json.dumps(preview))
        elif path == "/api/c6/auth/login":
            assert request.method == "POST"
            assert request.post_data_json == {"username": "fixture-user", "password": "fixture-password"}
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "success": True, "access_token": TOKEN, "user": {"username": "fixture-user"},
            }))
        elif path == "/api/c6/model/load":
            assert request.headers.get("authorization") == f"Bearer {TOKEN}"
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "success": True, "daily_archive_ready": True,
                "model_info": {"artifact_sha256": "c" * 64},
            }))
        elif path == "/api/daily-forecast/run":
            assert request.headers.get("authorization") == f"Bearer {TOKEN}"
            body = request.post_data_json
            assert body["code"] == "600460.SH" and body["model"] == "KRONOS", body
            formal_runs.append(body)
            route.fulfill(status=503, content_type="application/json", body=json.dumps({
                "success": False, "persisted": False,
                "reasons": ["trusted_daily_evidence_unavailable"],
            }))
        elif path == "/api/daily-forecast/evaluation":
            assert request.headers.get("authorization") == f"Bearer {TOKEN}"
            if evaluation_failure:
                route.fulfill(status=503, content_type="application/json", body=json.dumps({"success": False, "error": "resolver_unavailable"}))
            else:
                route.fulfill(status=200, content_type="application/json", body=json.dumps(evaluation))
        elif path == "/api/c6/auth/logout":
            assert request.headers.get("authorization") == f"Bearer {TOKEN}"
            route.fulfill(status=200, content_type="application/json", body='{"success":true}')
        elif path == "/favicon.ico":
            route.fulfill(status=204, body="")
        else:
            raise AssertionError(f"unexpected browser request: {request.method} {path}")

    page.route("**/*", handle)
    page.goto("http://c6.test/", wait_until="networkidle")
    expect(page.locator("header")).to_contain_text("上方历史摘要只读；下方预测与归档操作按单独的登录和数据准入路径执行")
    expect(page.locator("#effectStatus")).to_contain_text("not_confirmed")
    expect(page.locator("#sampleMeta")).to_contain_text("fixture")
    expect(page.locator("#c6F3EvidenceStatus")).to_contain_text("not_accepted")
    expect(page.locator("#c6F3EvidenceScope")).to_contain_text("5252/5252")
    expect(page.locator("#c6F3RawIntakeScope")).to_contain_text("1,355,877 条日线")
    expect(page.locator("#c6F3RawIntakeScope")).to_contain_text("非全市场、非随机样本")
    expect(page.locator("#c6F3RawIntakeHash")).to_contain_text("62951d684852505f")
    assert page.locator("img").count() == 0, "summary source/limitation must remain text, not HTML"
    expect(page.locator("#c6DailyForecastEvaluate")).to_be_disabled()

    page.locator("#c6DailyForecastLoadBars").click()
    expect(page.locator("#c6DailyForecastStatus")).to_contain_text("已加载 64 根日线")
    quote_panel = page.locator("#c6QuoteSnapshot")
    expect(quote_panel).to_be_visible()
    expect(quote_panel).to_contain_text("服务端接收时间（UTC）")
    expect(quote_panel).to_contain_text(SNAPSHOT_TIME)
    expect(quote_panel).not_to_contain_text(FAKE_RECEIVE_TIME)
    expect(quote_panel).to_contain_text("盘后属性：未核验 · 预测输入：禁止")
    assert page.locator("#c6QuoteSnapshot img").count() == 0

    page.locator("#c6DailyForecastModel").select_option("KRONOS")
    page.locator("#c6DailyForecastRun").click()
    expect(page.locator("#c6DailyForecastStatus")).to_contain_text("基准预览；未归档（Kronos 仅走正式服务端路径）")
    expect(page.locator("#c6DailyForecastStatus")).to_contain_text("准确率仍未确认")
    expect(page.locator("#c6DailyForecastResults")).to_contain_text("参考涨跌")
    assert len(preview_runs) == 1

    page.locator("#c6DailyAuthUsername").fill("fixture-user")
    page.locator("#c6DailyAuthPassword").fill("fixture-password")
    page.locator("#c6DailyAuthLogin").click()
    expect(page.locator("#c6DailyAuthPassword")).to_have_value("")
    expect(page.locator("#c6DailyForecastEvaluate")).to_be_enabled()
    assert page.evaluate("Object.keys(localStorage).length + Object.keys(sessionStorage).length") == 0

    page.locator("#c6DailyForecastLoadModel").click()
    expect(page.locator("#c6DailyForecastFormalRun")).to_be_enabled()
    page.locator("#c6DailyForecastFormalRun").click()
    expect(page.locator("#c6DailyAuthStatus")).to_contain_text("正式预测未运行/未归档")
    expect(page.locator("#c6DailyAuthStatus")).to_contain_text("trusted_daily_evidence_unavailable")
    assert len(formal_runs) == 1

    page.locator("#c6DailyForecastEvaluate").click()
    expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("本账户归档 1005 条")
    expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("本次评估最新 5 条，其余 1000 条未纳入本次统计")
    expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("本地归档可用于开发研究")
    expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("预测效果：待成熟样本确认")
    expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("已评分 2/5，覆盖 40.0%")

    evaluation_failure = True
    page.locator("#c6DailyForecastEvaluate").click()
    expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("归档评估失败")
    expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("没有修改归档")

    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "mobile page overflows horizontally"
    page.screenshot(path=str(OUTPUT_DIR / "c6-research-mobile.png"), full_page=True)
    page.locator("#c6DailyAuthLogout").click()
    expect(page.locator("#c6DailyAuthLogin")).to_be_visible()
    expect(page.locator("#c6DailyForecastEvaluate")).to_be_disabled()
    assert page.evaluate("Object.keys(localStorage).length + Object.keys(sessionStorage).length") == 0
    assert not page_errors, page_errors

    result = {
        "status": "passed", "data_kind": "synthetic_fixture_only",
        "scope": "actual Chromium; current working C6 research template and JS; all API responses intercepted",
        "playwright_version": __import__("importlib.metadata", fromlist=["version"]).version("playwright"),
        "browser_version": browser.version,
        "browser_executable": executable or "Playwright-managed Chromium",
        "scenario_count": 9,
        "scenarios": ["summary_not_confirmed_and_xss_safe", "quote_snapshot_timezone_and_forecast_isolation",
                      "daily_preview_never_uses_quote_or_formal_model", "synthetic_login_clears_password_and_does_not_persist_token",
                      "formal_forecast_503_is_not_reported_as_archived", "evaluation_shows_requested_and_scored_denominators",
                      "evaluation_failure_does_not_claim_archive_change", "mobile_layout_no_horizontal_overflow",
                      "logout_disables_account_actions"],
        "request_count": len(requests), "non_fixture_request_count": 0,
        "request_paths": requests, "page_errors": page_errors,
        "preview_request_count": len(preview_runs), "formal_request_count": len(formal_runs),
        "real_provider_or_model_api_called": False, "archive_written": False,
        "effect_status": "not_confirmed",
    }
    (OUTPUT_DIR / "c6-research-browser-result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    browser.close()

print("CHROMIUM_C6_RESEARCH_FLOW_SMOKE_PASSED scenarios=9 synthetic_api_requests=" + str(len(requests)))
