"""Chromium interaction smoke over current template fragment and JS, fake API only."""
import json
import os
from pathlib import Path
import re
from playwright.sync_api import sync_playwright, expect


root = Path(__file__).resolve().parents[1]
output_dir = Path(os.environ.get('C6_SMOKE_OUTPUT_DIR', root / 'lab_tmp/c6_daily_smoke_local'))
output_dir.mkdir(parents=True, exist_ok=True)
template = (root / 'webui/templates/stock_analysis_home.html').read_text(encoding='utf-8')
style = re.search(r'<style>(.*?)</style>', template, re.S).group(1)
start = template.index('<section id="c6QuoteSnapshot"')
forecast_start = template.index('<section id="c6DailyForecastPreview"', start)
fragment_end = template.index('</section>', forecast_start) + len('</section>')
fragment = template[start:fragment_end]
html = '<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>' + style + '</style></head><body>' + fragment + '<script src="/quote.js"></script><script src="/current.js"></script></body></html>'
script = (root / 'webui/static/lumo_c6_daily_forecast.js').read_text(encoding='utf-8')
quote_script = (root / 'webui/static/lumo_c6_quote_snapshot.js').read_text(encoding='utf-8')
requests, request_bodies, errors = [], [], []
token = "fixture-token-daily-smoke-only"

with sync_playwright() as p:
    launch_options = {'headless': True, 'args': ['--no-sandbox']}
    chrome_path = os.environ.get('C6_CHROME_PATH')
    if chrome_path:
        launch_options['executable_path'] = chrome_path
    browser = p.chromium.launch(**launch_options)
    page = browser.new_page(viewport={'width': 1280, 'height': 900})
    page.add_init_script("""window.__lumoC6KlineContext = {code:'600000.SH', payload:{
        period:'daily', available:true, records:Array.from({length:21},(_,i)=>({
        date:`2026-10-${String(i+1).padStart(2,'0')}`, close:i===20?99.99:10})),
        provider_last_bar:{date:'2026-10-21',close:10}, quoted:true,
        quote:{price:99.99,quote_date:'2026-10-21',source:'<synthetic-provider>',applied:true,
          received_at:'2026-10-30T20:00:00+00:00',post_close_verified:false,
          forecast_input_allowed:true},quote_updated_at:'2026-10-30T20:00:00+00:00'}};""")
    page.on('pageerror', lambda error: errors.append(str(error)))
    def route_handler(route):
        req = route.request
        assert req.url.startswith('http://c6.test/'), req.url
        path = req.url.removeprefix('http://c6.test')
        requests.append({'path': path, 'method': req.method})
        if path == '/':
            return route.fulfill(content_type='text/html', body=html)
        if path == '/quote.js':
            return route.fulfill(content_type='text/javascript', body=quote_script)
        if path == '/current.js':
            return route.fulfill(content_type='text/javascript', body=script)
        if path == '/api/c6/auth/login':
            payload = {'success': True, 'access_token': token, 'user': {'username': 'fixture'}}
        elif path == '/api/c6/model/load':
            assert req.headers.get('authorization') == 'Bearer ' + token
            body = req.post_data_json
            assert body == {'model_key': 'kronos-mini', 'device': 'cpu'}, body
            payload = {'success': True, 'daily_archive_ready': True,
                       'model_info': {'artifact_sha256': 'synthetic-model-sha256'}}
        elif path == '/api/daily-forecast/evaluation':
            assert req.headers.get('authorization') == 'Bearer ' + token
            payload = {'success': True, 'requested_forecast_denominator': 2,
                       'effect_status': 'not_confirmed', 'acceptance_status': 'not_accepted',
                       'models': [{'model_version': 'synthetic-v1', 'horizons': {
                           str(h): {'requested_denominator': 2, 'scored_denominator': h-1,
                                    'coverage': (h-1)/2} for h in (1,2,3)}}]}
        elif path == '/api/daily-forecast/preview':
            body = req.post_data_json
            request_bodies.append({'path': path, 'body': body})
            assert body['model'] == 'B1'
            assert 'quote' not in body['kline_payload']
            assert 'quote_updated_at' not in body['kline_payload']
            assert body['kline_payload']['records'][-1]['close'] == 10
            assert body['kline_payload']['provider_last_bar']['close'] == 10
            payload = {'success': True, 'compatibility_status': 'not_confirmed',
                       'evidence_reasons': ['browser_supplied_rows_are_not_authenticated'],
                       'target_contract_compatibility': {'structurally_compatible': True,
                           'p3_target_version':'daily-close-target-v1',
                           'f2_target_version':'close-session-return-v1'},
                       'forecast': {'model_ref': {'model_id':'B1'},
                           'anchor': {'date':'2026-10-21','price':10}, 'horizon_results': []}}
            return route.fulfill(content_type='application/json', body=json.dumps(payload))
        elif path == '/api/c6/auth/logout':
            assert req.headers.get('authorization') == 'Bearer ' + token
            payload = {'success': True}
        elif path == '/api/daily-forecast/run':
            assert req.headers.get('authorization') == 'Bearer ' + token
            body = req.post_data_json
            assert set(body) == {'code', 'requested_start', 'requested_end', 'model'}, body
            return route.fulfill(status=503, content_type='application/json', body=json.dumps({
                'success':False, 'reasons':['trusted_source_evidence_unavailable']}))
        else:
            raise AssertionError('unexpected request ' + path)
        route.fulfill(content_type='application/json', body=json.dumps(payload))
    page.route('**/*', route_handler)
    page.goto('http://c6.test/')
    page.evaluate('window.lumoC6RenderQuoteSnapshot(window.__lumoC6KlineContext.payload)')
    quote_panel = page.locator('#c6QuoteSnapshot')
    expect(quote_panel).to_be_visible()
    expect(quote_panel).to_contain_text('99.99')
    expect(quote_panel).to_contain_text('<synthetic-provider>')
    assert '&lt;synthetic-provider&gt;' in quote_panel.inner_html(), 'quote source must be HTML-escaped'
    expect(quote_panel).to_contain_text('盘后属性：未核验 · 预测输入：禁止')
    page.locator('#c6DailyForecastModel').select_option('B1')
    page.locator('#c6DailyForecastRun').click()
    expect(page.locator('#c6DailyForecastStatus')).to_contain_text('锚点 2026-10-21 / 10')
    expect(page.locator('#c6DailyForecastStatus')).to_contain_text(
        'P3/F2 目标结构兼容（daily-close-target-v1 → close-session-return-v1）')
    expect(page.locator('#c6DailyForecastStatus')).to_contain_text('P3/F2证据 not_confirmed')
    expect(page.locator('#c6DailyForecastStatus')).to_contain_text('准确率仍未确认')
    expect(page.locator('#c6DailyForecastStatus')).not_to_contain_text('99.99')
    assert page.evaluate('window.__lumoC6KlineContext.payload.quote.price') == 99.99
    page.locator('#c6DailyForecastModel').select_option('KRONOS')
    expect(page.locator('#c6DailyForecastEvaluate')).to_be_disabled()
    page.locator('#c6DailyAuthUsername').fill('fixture')
    page.locator('#c6DailyAuthPassword').fill('synthetic-password')
    page.locator('#c6DailyAuthLogin').click()
    expect(page.locator('#c6DailyAuthPassword')).to_have_value('')
    page.locator('#c6DailyForecastEvaluate').click()
    expect(page.locator('#c6DailyForecastEvaluationStatus')).to_contain_text('覆盖 50.0%')
    expect(page.locator('#c6DailyForecastEvaluationStatus')).to_contain_text('覆盖 100.0%')
    page.locator('#c6DailyForecastLoadModel').click()
    expect(page.locator('#c6DailyAuthStatus')).to_contain_text('Kronos-mini 已加载')
    expect(page.locator('#c6DailyForecastFormalRun')).to_be_enabled()
    page.locator('#c6DailyForecastFormalRun').click()
    expect(page.locator('#c6DailyAuthStatus')).to_contain_text('正式预测未运行/未归档')
    expect(page.locator('#c6DailyForecastResults')).to_be_empty()
    assert page.evaluate('Object.keys(localStorage).length + Object.keys(sessionStorage).length') == 0
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'desktop horizontal overflow'
    assert page.evaluate("[...document.querySelectorAll('#c6DailyAuthStatus,#c6DailyForecastEvaluationStatus,#c6DailyForecastStatus')].every(e => e.scrollWidth <= e.clientWidth + 1)"), 'status text horizontal overflow'
    page.screenshot(path=str(output_dir / 'daily-desktop.png'), full_page=True)
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'mobile horizontal overflow'
    page.screenshot(path=str(output_dir / 'daily-mobile.png'), full_page=True)
    page.locator('#c6DailyAuthLogout').click()
    expect(page.locator('#c6DailyForecastEvaluate')).to_be_disabled()
    page.locator('#c6DailyAuthLogin').click()
    page.evaluate("""() => {
      const originalFetch = window.fetch.bind(window);
      window.fetch = (url, options) => {
        if (url === '/api/c6/model/load') return new Promise((resolve) => {
          window.__releaseLateModelLoad = () => resolve(new Response(JSON.stringify({
            success: true, daily_archive_ready: true,
            model_info: { artifact_sha256: 'synthetic-late-model' }
          }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        });
        return originalFetch(url, options);
      };
    }""")
    page.locator('#c6DailyForecastLoadModel').click()
    page.locator('#c6DailyAuthLogout').click()
    expect(page.locator('#c6DailyAuthStatus')).to_have_text('已退出；正式预测需重新登录')
    page.evaluate('window.__releaseLateModelLoad()')
    page.wait_for_timeout(50)
    expect(page.locator('#c6DailyAuthStatus')).to_have_text('已退出；正式预测需重新登录')
    expect(page.locator('#c6DailyForecastFormalRun')).to_be_disabled()
    assert not errors, errors
    checks = [
    'quote_display_only_unverified', 'quote_source_html_escaped',
    'quote_overlay_not_sent_to_preview',
        'p3_f2_target_versions_rendered_without_evidence_overclaim',
        'quote_payload_not_mutated',
        'login_clears_password', 'authenticated_account_evaluation',
        'authenticated_pinned_model_load', 'formal_run_fails_closed_without_source',
        'logout_disables_evaluation', 'late_model_load_cannot_restore_logged_out_session',
        'no_browser_token_storage',
        'desktop_mobile_and_status_no_horizontal_overflow', 'no_page_errors',
    ]
    browser.close()
(output_dir / 'result.json').write_text(json.dumps({'status':'passed', 'data_kind':'synthetic',
    'scope':'actual Chromium, current template fragment and JS, mocked API',
    'checks': checks, 'requests': requests, 'request_bodies': request_bodies,
    'page_errors':errors, 'effect_status':'not_confirmed'}, indent=2))
print(f'CHROMIUM_C6_DAILY_SMOKE_PASSED scenarios={len(checks)}')



