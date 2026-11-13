"""Offline Chromium smoke routed through Robyn TestClient handlers."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright, expect


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
RUN_DIR = ROOT / "lab_tmp" / "c6_daily_robyn_browser_e2e_20261103" / datetime.now().strftime("run-%H%M%S")
RUN_DIR.mkdir(parents=True, exist_ok=False)
USER_ROOT = RUN_DIR / "user-data"
USER_ROOT.mkdir()
os.environ["KRONOS_USER_DIR"] = str(USER_ROOT)
os.environ["KRONOS_DATA_DIR"] = str(USER_ROOT / "data")
os.environ["KRONOS_DISABLE_TORCH"] = "1"
os.environ["ROBYN_LOG_LEVEL"] = "ERROR"
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

# Deny all non-loopback sockets inside this Python process and record attempts.
blocked_network: list[dict[str, str]] = []
_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _is_loopback(host: object) -> bool:
    if host is None:
        return True
    text = str(host).strip("[]").lower().rstrip(".")
    if text == "localhost":
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _guard_getaddrinfo(host, *args, **kwargs):
    if not _is_loopback(host):
        blocked_network.append({"operation": "dns", "target": str(host)})
        raise OSError("offline browser smoke blocked external DNS lookup")
    return _real_getaddrinfo(host, *args, **kwargs)


def _guard_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        blocked_network.append({"operation": "connect", "target": str(host)})
        raise OSError("offline browser smoke blocked external socket connect")
    return _real_connect(sock, address)


def _guard_connect_ex(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        blocked_network.append({"operation": "connect_ex", "target": str(host)})
        raise OSError("offline browser smoke blocked external socket connect_ex")
    return _real_connect_ex(sock, address)


socket.getaddrinfo = _guard_getaddrinfo
socket.socket.connect = _guard_connect
socket.socket.connect_ex = _guard_connect_ex

# Robyn imports webui.core, whose MarketIntelligenceService constructor normally
# launches a background Sina refresh. Disable only that refresh in this test
# process, before the application module is imported.
from webui.services.market_intelligence import MarketIntelligenceService

MarketIntelligenceService._maybe_refresh_industry_map = lambda self: None
sys.modules.pop("webui.robyn_app", None)
sys.modules.pop("webui.core", None)
import webui.robyn_app as robyn_app
from robyn.testing import TestClient


class BrowserSmokeAuth:
    token = "A" * 54

    def login(self, username: str, password: str):
        if username != "fixture" or password != "synthetic-password":
            raise ValueError("invalid synthetic credentials")
        return {"id": "browser-user", "username": "fixture"}, self.token

    def user_for_token(self, token: str | None):
        if token == self.token:
            return {"id": "browser-user", "username": "fixture"}
        return None

    def logout(self, token: str | None):
        return None


robyn_app._C6_AUTH_SERVICE = BrowserSmokeAuth()
robyn_app._C6_DAILY_EVIDENCE_RESOLVER = False  # force safe fail-closed route; no DB init
robyn_app._model_runtime_context = lambda: {}
robyn_app.load_c6_pinned_model_payload = lambda *_args, **_kwargs: (
    {"success": True, "daily_archive_ready": True,
     "model_info": {"artifact_sha256": "synthetic-model-sha256"}}, 200
)
synthetic_kline = {
    "code": "600000", "name": "Synthetic Bank", "period": "daily",
    "source": "synthetic-fixture", "available": True,
    "price_adjustment": "qfq",
    "records": [
        {"date": f"2026-10-{day:02d}", "open": 10 + day / 10,
         "high": 10.2 + day / 10, "low": 9.8 + day / 10,
         "close": 10 + day / 10, "volume": 1000, "amount": 10000,
         "pct_chg": 0.5}
        for day in range(1, 26)
    ],
    "quoted": True,
    "quote": {
        "price": 99.99, "quote_date": "2026-10-30",
        "source": "<synthetic-provider>",
        "received_at": "2026-10-30T20:00:00+00:00",
        "post_close_verified": False, "forecast_input_allowed": False,
    },
    "quote_updated_at": "2026-10-30T20:00:00+00:00",
    "quote_updated_at_source": "server_received_at",
    "patterns": [], "operation": {},
}
robyn_app.webui_core.STOCK_KLINE_SERVICE.get_payload = (
    lambda _code, period="daily", limit=120: (
        {**synthetic_kline, "period": period,
         "records": synthetic_kline["records"][-int(limit):]}, None
    )
)

template_response = robyn_app._render_template(
    "stock_analysis_home.html",
    desktop_mode=robyn_app.webui_core.desktop_mode_enabled(),
    desktop_embed=False,
)
full_page = template_response.description
assert 'id="c6QuoteSnapshot"' in full_page, "quote snapshot missing from rendered product page"
assert 'id="c6DailyForecastPreview"' in full_page, "daily forecast panel missing from rendered product page"
assert '/static/lumo_c6_quote_snapshot.js?v=' in full_page, "quote script not wired into product page"
assert '/static/lumo_c6_daily_forecast.js?v=' in full_page, "daily forecast script not wired into product page"
def _keep_isolated_product_scripts(match: re.Match[str]) -> str:
    tag = match.group(0)
    source = re.search(r"\bsrc=[\"']([^\"']+)[\"']", tag, flags=re.I)
    if source is None:  # Preserve the actual stock-analysis page controller.
        return tag
    src = source.group(1)
    if "lumo_c6_quote_snapshot.js" in src:
        return '<script src="/quote.js"></script>'
    if "lumo_c6_daily_forecast.js" in src:
        return '<script src="/daily.js"></script>'
    return ""  # No CDN or unrelated page script is needed for this flow.


# Keep the full page controller and C6 scripts while suppressing unrelated
# scripts; API calls are intercepted below and provider access is disabled.
html = re.sub(
    r"<script\b[^>]*>.*?</script>",
    _keep_isolated_product_scripts,
    full_page,
    flags=re.S | re.I,
)
assert html != full_page and 'id="c6DailyForecastPreview"' in html
assert 'function loadKline(code, stockContext = null)' in html
quote_script = (ROOT / "webui/static/lumo_c6_quote_snapshot.js").read_text(encoding="utf-8")
daily_script = (ROOT / "webui/static/lumo_c6_daily_forecast.js").read_text(encoding="utf-8")
api_requests: list[dict] = []
page_errors: list[str] = []
token = BrowserSmokeAuth.token
chrome_path = Path(os.environ.get(
    "C6_CHROME_PATH",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
))


def _forward_to_robyn(route):
    request = route.request
    parsed_url = urlsplit(request.url)
    path = parsed_url.path
    query = {key: values[-1] for key, values in parse_qs(parsed_url.query).items()}
    if path == "/research/c6":
        response = client.get(path)
        return route.fulfill(
            status=response.status_code,
            content_type=response.headers.get("content-type") or "text/html; charset=utf-8",
            body=response.text,
        )
    if path == "/":
        return route.fulfill(content_type="text/html; charset=utf-8", body=html)
    if path == "/quote.js":
        return route.fulfill(content_type="text/javascript; charset=utf-8", body=quote_script)
    if path == "/daily.js":
        return route.fulfill(content_type="text/javascript; charset=utf-8", body=daily_script)
    if path == "/static/lumo_c6_quote_snapshot.js":
        return route.fulfill(content_type="text/javascript; charset=utf-8", body=quote_script)
    if path == "/static/lumo_c6_daily_forecast.js":
        return route.fulfill(content_type="text/javascript; charset=utf-8", body=daily_script)
    if path == "/favicon.ico":
        return route.fulfill(status=204, body="")
    if path == "/assets/lumo_trade_icon.png":
        return route.fulfill(content_type="image/png", body=(ROOT / "assets/lumo_trade_icon.png").read_bytes())
    if path.startswith("/assets/"):
        return route.fulfill(status=204, body="")
    assert path.startswith("/api/"), f"unexpected browser path: {request.url}"
    headers = {}
    authorization = request.headers.get("authorization")
    if authorization:
        headers["Authorization"] = authorization
    data = request.post_data_json if request.method in {"POST", "PUT", "PATCH"} else None
    record = {"path": path, "method": request.method,
              "authorization_present": bool(authorization), "body": data}
    api_requests.append(record)
    options = {"headers": headers} if headers else {}
    c6_routes = {
        "/api/daily-forecast/preview", "/api/c6/auth/login",
        "/api/daily-forecast/evaluation", "/api/c6/model/load",
        "/api/daily-forecast/run", "/api/c6/auth/logout",
        "/api/c6/research-summary", "/api/c6/f3-evidence-summary",
    }
    if path.startswith("/api/stock-kline/") and request.method == "GET":
        response = client.get(path, query_params=query, **options)
    elif path in c6_routes and request.method == "GET":
        response = client.get(path, query_params=query, **options)
    elif path in c6_routes and request.method == "POST":
        response = client.post(path, json_data=data, **options)
    else:
        # The page controller loads unrelated dashboard widgets at startup.
        # Keep those calls synthetic instead of invoking unrelated data routes.
        record["synthetic_stub"] = True
        return route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps({"success": True, "data": []}),
        )
    record["response_status"] = response.status_code
    return route.fulfill(
        status=response.status_code,
        content_type=response.headers.get("content-type") or "application/json; charset=utf-8",
        body=response.text,
    )


with TestClient(robyn_app.app) as client:
    with sync_playwright() as playwright:
        launch_options = {
            "headless": True,
            "args": [
                "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                "--disable-component-update", "--disable-sync", "--disable-default-apps",
                "--disable-extensions", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost",
            ],
        }
        if chrome_path.is_file():
            launch_options["executable_path"] = str(chrome_path)
        browser = playwright.chromium.launch(**launch_options)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/*", _forward_to_robyn)
        page.goto("http://c6.test/")
        preview_panel = page.locator("#c6DailyForecastPreview")
        visual_style = preview_panel.evaluate("""element => {
          const style = getComputedStyle(element);
          const rect = element.getBoundingClientRect();
          return { display: style.display, borderRadius: style.borderRadius,
            paddingTop: style.paddingTop, backgroundColor: style.backgroundColor,
            width: rect.width, scrollWidth: element.scrollWidth, clientWidth: element.clientWidth };
        }""")
        assert visual_style["display"] == "grid", visual_style
        assert visual_style["borderRadius"] == "12px", visual_style
        assert visual_style["paddingTop"] == "14px", visual_style
        assert visual_style["width"] > 0 and visual_style["scrollWidth"] <= visual_style["clientWidth"], visual_style
        # The real product keeps the analysis rail inside a collapsed <details>.
        page.locator("details.advanced-tools > summary").click()
        assert page.locator("details.advanced-tools").evaluate("node => node.open")
        expect(page.get_by_label("预测模型")).to_be_visible()
        expect(page.get_by_label("归档账户")).to_be_visible()
        expect(page.get_by_label("密码")).to_be_visible()
        page.locator("#chartStockCode").fill("600000")
        page.locator("#switchChartStockBtn").click()
        quote_panel = page.locator("#c6QuoteSnapshot")
        expect(quote_panel).to_be_visible()
        expect(quote_panel).to_contain_text("99.99")
        assert "&lt;synthetic-provider&gt;" in quote_panel.inner_html()
        expect(quote_panel).to_contain_text("盘后属性：未核验 · 预测输入：禁止")

        page.locator("#c6DailyForecastModel").select_option("B1")
        page.locator("#c6DailyForecastRun").click()
        expect(page.locator("#c6DailyForecastStatus")).to_contain_text("P3/F2证据 not_confirmed")
        expect(page.locator("#c6DailyForecastStatus")).to_contain_text("准确率仍未确认")
        expect(page.locator("#c6DailyForecastStatus")).to_contain_text("目标版本 close-session-return-v1")
        expect(page.locator("#c6DailyForecastStatus")).to_contain_text(
            "P3/F2 目标结构兼容（close-session-return-v1 → close-session-return-v1）")
        expect(page.locator("#c6DailyForecastStatus")).to_contain_text("数据截止 未核验")
        assert page.evaluate("window.__lumoC6KlineContext.payload.quote.price") == 99.99

        # Keep B1 selected so the formal request reaches the trusted-evidence
        # resolver gate rather than the separate optional Kronos runner gate.
        page.locator("#c6DailyForecastModel").select_option("B1")
        expect(page.locator("#c6DailyForecastEvaluate")).to_be_disabled()
        page.locator("#c6DailyAuthUsername").fill("fixture")
        page.locator("#c6DailyAuthPassword").fill("synthetic-password")
        page.locator("#c6DailyAuthLogin").click()
        expect(page.locator("#c6DailyAuthPassword")).to_have_value("")
        page.locator("#c6DailyForecastEvaluate").click()
        expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("本账户归档 0 条")
        expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("本地归档可用于开发研究")
        expect(page.locator("#c6DailyForecastEvaluationStatus")).to_contain_text("预测效果：待成熟样本确认")
        page.locator("#c6DailyForecastLoadModel").click()
        expect(page.locator("#c6DailyAuthStatus")).to_contain_text("Kronos-mini 已加载")
        page.locator("#c6DailyForecastFormalRun").click()
        expect(page.locator("#c6DailyAuthStatus")).to_contain_text("正式预测未运行/未归档")
        expect(page.locator("#c6DailyForecastResults")).to_be_empty()
        stored_client_state = page.evaluate("""() => JSON.stringify({
          local: Object.fromEntries(Object.entries(localStorage)),
          session: Object.fromEntries(Object.entries(sessionStorage))
        })""")
        assert token not in stored_client_state, "C6 auth token persisted outside page memory"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(RUN_DIR / "desktop.png"), full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        mobile_actions = page.locator("#c6DailyForecastFormalRun").evaluate("""element => {
          const parent = element.parentElement.getBoundingClientRect();
          const button = element.getBoundingClientRect();
          const ancestors = [];
          for (let node = element; node && ancestors.length < 7; node = node.parentElement) {
            const rect = node.getBoundingClientRect();
            ancestors.push({ tag: node.tagName, id: node.id, className: String(node.className || ""),
              width: rect.width, clientWidth: node.clientWidth, scrollWidth: node.scrollWidth,
              overflowX: getComputedStyle(node).overflowX });
          }
          return { display: getComputedStyle(element.parentElement).display,
            parentWidth: parent.width, buttonWidth: button.width,
            viewportWidth: innerWidth, documentWidth: document.documentElement.scrollWidth,
            noOverflow: element.scrollWidth <= element.clientWidth, ancestors };
        }""")
        assert mobile_actions["display"] == "grid" and mobile_actions["buttonWidth"] > 0, mobile_actions
        assert abs(mobile_actions["parentWidth"] - mobile_actions["buttonWidth"]) < 2, mobile_actions
        assert mobile_actions["parentWidth"] <= mobile_actions["viewportWidth"] + 1, mobile_actions
        page.screenshot(path=str(RUN_DIR / "mobile.png"), full_page=True)
        page.locator("#c6DailyAuthLogout").click()
        expect(page.locator("#c6DailyForecastEvaluate")).to_be_disabled()

        # The C6 research page has a separate F3 evidence/status card and its
        # long diagnostics table must remain locally scrollable on mobile.
        page.goto("http://c6.test/research/c6")
        page.wait_for_function("""() =>
          document.querySelector('#c6F3EvidenceStatus')?.textContent.includes('正式来源准入') &&
          document.querySelector('#sampleMeta')?.textContent.includes('数据集：')
        """)
        expect(page.locator("#c6F3EvidenceStatus")).to_contain_text("not_accepted")
        expect(page.locator("#c6F3EvidenceStatus")).to_contain_text("not_confirmed")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        research_mobile_layout = page.evaluate("""() => ({
          viewport: innerWidth,
          documentWidth: document.documentElement.scrollWidth,
          pageWidth: document.querySelector('main').getBoundingClientRect().width,
          researchCardRight: document.querySelector('#c6F3EvidenceHeading').closest('.card').getBoundingClientRect().right,
          tableViewport: document.querySelector('.table-wrap').clientWidth,
          tableContent: document.querySelector('.table-wrap').scrollWidth,
          f3StatusClient: document.querySelector('#c6F3EvidenceStatus').clientWidth,
          f3StatusScroll: document.querySelector('#c6F3EvidenceStatus').scrollWidth
        })""")
        assert research_mobile_layout["viewport"] == 390, research_mobile_layout
        assert research_mobile_layout["documentWidth"] <= research_mobile_layout["viewport"], research_mobile_layout
        assert research_mobile_layout["researchCardRight"] <= research_mobile_layout["viewport"] + 1, research_mobile_layout
        assert research_mobile_layout["tableContent"] >= research_mobile_layout["tableViewport"], research_mobile_layout
        page.screenshot(path=str(RUN_DIR / "research-mobile.png"), full_page=True)
        assert not page_errors, page_errors
        browser.close()

assert not blocked_network, f"external network was blocked: {blocked_network}"
paths = [item["path"] for item in api_requests]
required_paths = {
    "/api/stock-kline/600000",
    "/api/daily-forecast/preview", "/api/c6/auth/login",
    "/api/daily-forecast/evaluation", "/api/c6/model/load",
    "/api/daily-forecast/run", "/api/c6/auth/logout",
}
assert required_paths <= set(paths), f"missing actual Robyn route requests: {required_paths - set(paths)}"
assert next(item for item in api_requests if item["path"] == "/api/daily-forecast/run")["authorization_present"]
preview_request = next(item for item in api_requests if item["path"] == "/api/daily-forecast/preview")
assert "quote" not in preview_request["body"]["kline_payload"]
assert "quote_updated_at" not in preview_request["body"]["kline_payload"]
formal_request = next(item for item in api_requests if item["path"] == "/api/daily-forecast/run")
assert formal_request["body"]["model"] == "B1"
assert formal_request["response_status"] == 503

result = {
    "status": "passed",
    "data_kind": "synthetic",
    "scope": "Chromium on fully rendered product template -> Robyn TestClient routes; no production server; Python socket and browser DNS guards",
    "api_route_request_count": len(api_requests),
    "api_requests": api_requests,
    "required_routes": sorted(required_paths),
    "non_loopback_python_socket_attempts": blocked_network,
    "browser_network_policy": "all page requests intercepted; non-local DNS denied",
    "visual_contract": {
        "desktop_card": visual_style,
        "mobile_actions": mobile_actions,
        "research_mobile_layout": research_mobile_layout,
        "accessible_controls": ["预测模型", "归档账户", "密码"],
    },
    "page_errors": page_errors,
    "formal_run_expected_status": 503,
    "effect_status": "not_confirmed",
    "run_dir": str(RUN_DIR),
}
result_path = RUN_DIR / "result.json"
result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
digest = hashlib.sha256(result_path.read_bytes()).hexdigest()
(RUN_DIR / "result.sha256").write_text(f"{digest}  result.json\n", encoding="ascii")
print(f"C6_DAILY_ROBYN_BROWSER_INTEGRATION_PASSED routes={len(api_requests)} python_socket_attempts=0")
print(f"RESULT={result_path}")
print(f"RESULT_SHA256={digest}")
