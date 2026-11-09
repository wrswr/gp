"""Offline Chromium -> real Robyn candidate snapshot routes and account store."""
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
from urllib.parse import parse_qsl, urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
RUN_DIR = ROOT / "lab_tmp" / "c6_candidate_robyn_browser_e2e_20261103" / datetime.now().strftime("run-%H%M%S")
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

# Deny non-loopback sockets inside this process. Browser requests are also
# intercepted below and only API calls to the in-process Robyn TestClient pass.
blocked_network: list[dict[str, str]] = []
_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _is_loopback(host: object) -> bool:
    if host is None or str(host).strip("[]").lower().rstrip(".") == "localhost":
        return True
    try:
        return ipaddress.ip_address(str(host).strip("[]")).is_loopback
    except ValueError:
        return False


def _guard_getaddrinfo(host, *args, **kwargs):
    if not _is_loopback(host):
        blocked_network.append({"operation": "dns", "target": str(host)})
        raise OSError("offline candidate browser smoke blocked external DNS")
    return _real_getaddrinfo(host, *args, **kwargs)


def _guard_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        blocked_network.append({"operation": "connect", "target": str(host)})
        raise OSError("offline candidate browser smoke blocked external socket")
    return _real_connect(sock, address)


def _guard_connect_ex(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        blocked_network.append({"operation": "connect_ex", "target": str(host)})
        raise OSError("offline candidate browser smoke blocked external socket")
    return _real_connect_ex(sock, address)


socket.getaddrinfo = _guard_getaddrinfo
socket.socket.connect = _guard_connect
socket.socket.connect_ex = _guard_connect_ex

# Importing the app normally schedules a background market-map refresh.
from webui.services.market_intelligence import MarketIntelligenceService

MarketIntelligenceService._maybe_refresh_industry_map = lambda self: None
sys.modules.pop("webui.robyn_app", None)
sys.modules.pop("webui.core", None)
import webui.robyn_app as robyn_app
from robyn.testing import TestClient


TOKEN = "C" * 54


class BrowserSmokeAuth:
    def login(self, username: str, password: str):
        if username != "fixture-user" or password != "fixture-password":
            raise ValueError("invalid synthetic credentials")
        return {"id": "candidate-browser-user", "username": username}, TOKEN

    def user_for_token(self, token: str | None):
        if token == TOKEN:
            return {"id": "candidate-browser-user", "username": "fixture-user"}
        return None

    def logout(self, token: str | None):
        return None


robyn_app._C6_AUTH_SERVICE = BrowserSmokeAuth()
screen_calls: list[dict] = []
full_members = (
    [{"symbol": f"CN:SSE:{index:06d}", "disposition": "included",
      "row": {"code": f"{index:06d}.SH", "name": f"Fixture {index}", "rank": index + 1}}
     for index in range(1, 43)]
    + [{"symbol": f"CN:SZSE:{index:06d}", "disposition": "excluded",
        "reason": "market_condition_not_met", "row": {"code": f"{index:06d}.SZ"}}
       for index in range(43, 121)]
)


def fake_screen(conditions, **kwargs):
    screen_calls.append({"conditions": conditions, "include_full_matches": kwargs.get(
        "include_full_matches_for_snapshot")})
    (RUN_DIR / "observed-screen-conditions.json").write_text(
        json.dumps({"conditions": conditions,
                    "include_full_matches_for_snapshot": kwargs.get(
                        "include_full_matches_for_snapshot")},
                   ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    market = conditions.get("market") or {}
    assert float(market.get("pct_min")) == 1.5, conditions
    assert market.get("exclude_st") is True, conditions
    assert conditions.get("sort") == "main_net_wan", conditions
    assert conditions.get("limit") == 100, conditions
    assert kwargs.get("include_full_matches_for_snapshot") is True
    return {
        "ok": True,
        "updated_at": "2026-11-03T10:00:00",
        "applied": ["market"],
        "base_count": 120,
        "total_matched": 42,
        "returned": 10,
        "stocks": [{"code": f"{index:06d}.SH", "name": f"Fixture {index}", "hits": ["market"]}
                   for index in range(1, 11)],
        "dates": {"market": "2026-11-02"},
        "notes": [],
        "disclaimer": "synthetic browser fixture",
        "_c6_snapshot_members": full_members,
    }


robyn_app.stock_screener_service.screen = fake_screen
template = (ROOT / "webui/templates/desktop.html").read_text(encoding="utf-8")
desktop_css = (ROOT / "webui/static/lumo_desktop.css").read_text(encoding="utf-8")
operations_css = (ROOT / "webui/static/lumo_operations.css").read_text(encoding="utf-8")
start = template.index('<section class="screener-layout">')
end = template.index("</section>", start) + len("</section>")
fragment = template[start:end]
html = ('<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<style>' + desktop_css + "\n" + operations_css + "</style></head>"
        '<body data-page="screener">' + fragment
        + '<script src="/screener-handler.js"></script>'
        + '<script src="/candidate.js"></script></body></html>')
candidate_js = (ROOT / "webui/static/lumo_c6_candidate_pool.js").read_text(encoding="utf-8")
desktop_js = (ROOT / "webui/static/lumo_desktop_app.js").read_text(encoding="utf-8")
anchor = 'if("screener"===document.body.dataset.page&&"function"==typeof fetchJson&&"function"==typeof html){'
anchor_at = desktop_js.index(anchor)
handler_start = desktop_js.rfind("function(){", 0, anchor_at)
handler_end = desktop_js.index("}(),function(){", anchor_at)
if handler_start < 0 or handler_end < 0:
    raise SystemExit("could not isolate the current screener UI handler")
screener_handler = "(" + desktop_js[handler_start:handler_end + 1] + ")();"
page_errors: list[str] = []
api_requests: list[dict] = []
chrome_path = Path(os.environ.get(
    "C6_CHROME_PATH", r"C:\Program Files\Google\Chrome\Application\chrome.exe"))


def forward_to_robyn(route, client):
    request = route.request
    parsed = request.url.removeprefix("http://c6.test")
    split_url = urlsplit(parsed)
    path = split_url.path
    query_params = dict(parse_qsl(split_url.query, keep_blank_values=True))
    if path == "/":
        return route.fulfill(content_type="text/html; charset=utf-8", body=html)
    if path == "/screener-handler.js":
        return route.fulfill(content_type="text/javascript; charset=utf-8", body=screener_handler)
    if path == "/candidate.js":
        return route.fulfill(content_type="text/javascript; charset=utf-8", body=candidate_js)
    if path == "/favicon.ico":
        return route.fulfill(status=204, body="")
    if path == "/api/screener/meta":
        # Meta is display-only; keep it synthetic so no market cache/provider is read.
        return route.fulfill(content_type="application/json", body='{"dims":{}}')
    assert path.startswith("/api/"), f"unexpected browser request: {request.url}"
    headers = {}
    authorization = request.headers.get("authorization")
    if authorization:
        headers["Authorization"] = authorization
    body = request.post_data_json if request.method == "POST" else None
    record = {"path": path, "method": request.method,
              "authorization_present": bool(authorization), "body": body}
    api_requests.append(record)
    options = {"headers": headers} if headers else {}
    if query_params:
        options["query_params"] = query_params
    if request.method == "GET":
        response = client.get(path, **options)
    elif request.method == "POST":
        response = client.post(path, json_data=body, **options)
    else:
        raise AssertionError(f"unexpected method: {request.method} {path}")
    record["response_status"] = response.status_code
    response_headers = dict(response.headers)
    content_type = response_headers.get("content-type") or response_headers.get("Content-Type") or ""
    payload = response.json() if "json" in content_type else None
    record["response_preview"] = response.text[:500]
    (RUN_DIR / "api-transcript.json").write_text(
        json.dumps(api_requests, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    if path == "/api/screener/run" and payload:
        record["snapshot"] = payload.get("candidate_snapshot")
        record["returned_display_rows"] = payload.get("returned")
        record["private_full_members_in_response"] = "_c6_snapshot_members" in payload
    return route.fulfill(status=response.status_code,
                         content_type=content_type or "application/json",
                         body=response.text)


with TestClient(robyn_app.app) as client:
    with sync_playwright() as playwright:
        launch = {"headless": True, "args": [
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
            "--disable-component-update", "--disable-sync", "--disable-default-apps",
            "--disable-extensions", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost",
        ]}
        if chrome_path.is_file():
            launch["executable_path"] = str(chrome_path)
        browser = playwright.chromium.launch(**launch)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.route("**/*", lambda route: forward_to_robyn(route, client))
        page.add_init_script("""window.html = function(value) {
          return String(value ?? '').replace(/[&<>\"']/g, c =>
            ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));
        };
        window.fetchJson = async function(url, options={}) {
          const response = await fetch(url, {...options, cache:'no-store'});
          const payload = await response.json();
          if (!response.ok) payload.ok = false;
          return payload;
        };""")
        page.goto("http://c6.test/")
        page.locator("#scrPctMin").fill("1.5")
        page.locator("#scrRunBtn").click()
        expect(page.locator("#scrSaveC6SnapshotStatus")).to_contain_text("开始选股前请先登录")
        assert not any(item["path"] == "/api/screener/run" for item in api_requests)

        page.locator("#c6AuthUsername").fill("fixture-user")
        page.locator("#c6AuthPassword").fill("fixture-password")
        page.locator("#c6AuthLogin").click()
        expect(page.locator("#c6AuthPassword")).to_have_value("")
        expect(page.locator("#c6SnapshotArchives")).to_be_visible()
        page.locator("#scrPctMin").fill("1.5")
        page.locator("#scrRunBtn").click()
        expect(page.locator("#scrSaveC6SnapshotStatus")).to_contain_text(
            "已归档 120 只基座成员（命中 42）")
        expect(page.locator("#scrSaveC6SnapshotStatus")).to_contain_text("来源未核验")
        expect(page.locator("#scrResultMeta")).to_contain_text("42")
        expect(page.locator("#scrResultTable")).to_contain_text("000001.SH")
        page.locator("#c6SnapshotArchives").click()
        expect(page.locator("#c6SnapshotArchiveList")).to_contain_text("基座 120 / 命中 42 / 排除 78")
        expect(page.locator("#c6SnapshotArchiveList")).to_contain_text("caller_declared_unverified")
        assert "<synthetic" not in page.locator("#c6SnapshotArchiveList").inner_html()
        assert page.evaluate("Object.keys(localStorage).length + Object.keys(sessionStorage).length") == 0
        page.screenshot(path=str(RUN_DIR / "desktop.png"), full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(RUN_DIR / "mobile.png"), full_page=True)
        detail_button = page.get_by_role("button", name="查看快照详情")
        detail_button.click()
        detail = page.locator("#c6SnapshotArchiveList pre")
        expect(detail).to_contain_text("snapshot_sha256")
        saved = json.loads(detail.inner_text())
        assert len(saved["members"]) == 120
        assert saved["denominator"] == {
            "requested": 120, "included": 42, "excluded": 78, "not_evaluated": 0,
        }
        assert saved["query"]["filters"]["market"]["pct_min"] == 1.5
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#c6AuthLogout").click()
        expect(page.locator("#c6SnapshotArchives")).to_be_hidden()
        expect(page.locator("#c6SnapshotArchiveList")).to_be_empty()
        assert not page_errors, page_errors
        browser.close()

assert not blocked_network, f"external Python socket attempts: {blocked_network}"
query_call = next(item for item in api_requests if item["path"] == "/api/screener/run")
assert query_call["authorization_present"]
assert query_call["body"]["persist_candidate_query"] is True
assert query_call["body"]["market"] == {"pct_min": 1.5, "exclude_st": True}
assert query_call["body"]["sort"] == "main_net_wan"
assert query_call["body"]["limit"] == 100
assert query_call["response_status"] == 200
assert query_call["snapshot"]["status"] == "saved"
assert query_call["snapshot"]["denominator"] == {
    "requested": 120, "included": 42, "excluded": 78, "not_evaluated": 0,
}
assert query_call["returned_display_rows"] == 10
assert query_call["private_full_members_in_response"] is False
assert len(screen_calls) == 1
paths = [item["path"] for item in api_requests]
assert {"/api/c6/auth/login", "/api/screener/run",
        "/api/c6/candidate-snapshots", "/api/c6/auth/logout"} <= set(paths)

result = {
    "status": "passed", "data_kind": "synthetic_screen_result",
    "scope": "Chromium UI -> actual Robyn auth/screener/snapshot/list/logout handlers and real temporary account store",
    "network_policy": "all browser requests intercepted; non-loopback Python sockets denied; screener result injected",
    "api_requests": api_requests,
    "screen_calls": screen_calls,
    "page_errors": page_errors,
    "non_loopback_python_socket_attempts": blocked_network,
    "full_base_denominator": 120,
    "matched": 42,
    "excluded": 78,
    "returned_for_display": 10,
    "provenance_status": "caller_declared_unverified",
    "run_dir": str(RUN_DIR),
}
result_path = RUN_DIR / "result.json"
result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
digest = hashlib.sha256(result_path.read_bytes()).hexdigest()
(RUN_DIR / "result.sha256").write_text(f"{digest}  result.json\n", encoding="ascii")
print(f"C6_CANDIDATE_ROBYN_BROWSER_INTEGRATION_PASSED routes={len(api_requests)} python_socket_attempts=0")
print(f"RESULT={result_path}")
print(f"RESULT_SHA256={digest}")
