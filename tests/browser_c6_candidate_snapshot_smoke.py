"""Chromium smoke for candidate snapshot UI with intercepted synthetic APIs only."""
import json
from pathlib import Path
import re
from playwright.sync_api import sync_playwright, expect


ROOT = Path('/source')
template = (ROOT / 'webui/templates/desktop.html').read_text(encoding='utf-8')
desktop_css = (ROOT / 'webui/static/lumo_desktop.css').read_text(encoding='utf-8')
operations_css = (ROOT / 'webui/static/lumo_operations.css').read_text(encoding='utf-8')
start = template.index('<section class="screener-layout">')
fragment = template[start:template.index('</section>', start) + len('</section>')]
html = (
    '<!doctype html><html><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    '<style>' + desktop_css + '\n' + operations_css + '</style></head>'
    '<body data-page="screener">' + fragment
    + '<script src="/screener-handler.js"></script>'
    + '<script src="/candidate.js"></script></body></html>'
)
script = (ROOT / 'webui/static/lumo_c6_candidate_pool.js').read_text(encoding='utf-8')
desktop_app = (ROOT / 'webui/static/lumo_desktop_app.js').read_text(encoding='utf-8')
anchor = 'if("screener"===document.body.dataset.page&&"function"==typeof fetchJson&&"function"==typeof html){'
anchor_at = desktop_app.index(anchor)
handler_start = desktop_app.rfind('function(){', 0, anchor_at)
handler_end = desktop_app.index('}(),function(){', anchor_at)
if handler_start < 0 or handler_end < 0:
    raise SystemExit('could not isolate the real screener event handler from desktop bundle')
screener_handler = '(' + desktop_app[handler_start:handler_end + 1] + ')();'
token = "fixture-token-browser-smoke-only"
requests, query_requests, errors = [], [], []

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'])

    def serve_page(scenario):
        page = browser.new_page(viewport={'width': 1280, 'height': 900})
        page.add_init_script(f"""window.__scenario = {json.dumps(scenario)};
        window.html = function(value) {{
          return String(value ?? '').replace(/[&<>\"']/g, c =>
            ({{'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}})[c]);
        }};
        window.fetchJson = async function(url, options={{}}) {{
          const response = await fetch(url, {{...options, cache:'no-store'}});
          const payload = await response.json();
          if (!response.ok) payload.ok = false;
          return payload;
        }};""")
        page.on('pageerror', lambda error: errors.append(str(error)))

        def route_handler(route):
            request = route.request
            if not request.url.startswith('http://c6.test/'):
                raise AssertionError('unexpected network origin: ' + request.url)
            path = request.url.removeprefix('http://c6.test')
            requests.append({'path': path, 'method': request.method})
            if path == '/':
                route.fulfill(content_type='text/html', body=html)
            elif path == '/screener-handler.js':
                route.fulfill(content_type='text/javascript', body=screener_handler)
            elif path == '/candidate.js':
                route.fulfill(content_type='text/javascript', body=script)
            elif path == '/api/screener/meta':
                route.fulfill(content_type='application/json', body='{"dims":{}}')
            elif path == '/api/screener/run':
                assert request.method == 'POST'
                assert request.headers.get('authorization') == 'Bearer ' + token
                body = request.post_data_json
                assert body.get('market', {}).get('pct_min') == 1.5, body
                assert body.get('market', {}).get('exclude_st') is True, body
                assert body.get('persist_candidate_query') is True, body
                query_requests.append({'path': path, 'method': request.method,
                                       'authorization': request.headers.get('authorization'),
                                       'body': body})
                result = ({'ok': True, 'total_matched': 42, 'returned': 10,
                           'candidate_snapshot': {'status': 'failed', 'error': 'snapshot_too_large'}}
                          if scenario == 'archive_failure' else
                          {'ok': True, 'base_count': 120, 'total_matched': 42, 'returned': 10,
                           'stocks': [{'code': '600000.SH', 'name': 'fixture', 'hits': ['test']}],
                           'candidate_snapshot': {'status': 'saved',
                               'query_id': '11111111-1111-4111-8111-111111111111',
                               'denominator': {'requested': 120, 'included': 42,
                                               'excluded': 78, 'not_evaluated': 0}}})
                route.fulfill(content_type='application/json', body=json.dumps(result))
            elif path == '/api/c6/auth/login':
                body = request.post_data_json
                assert body == {'username': 'fixture-user', 'password': 'fixture-password'}
                route.fulfill(content_type='application/json', body=json.dumps({
                    'success': True, 'access_token': token,
                    'user': {'username': 'fixture-user'},
                }))
            elif path == '/api/c6/candidate-snapshots?limit=20':
                assert request.headers.get('authorization') == 'Bearer ' + token
                route.fulfill(content_type='application/json', body=json.dumps({
                    'success': True, 'returned': 1, 'items': [{
                        'query_id': '11111111-1111-4111-8111-111111111111',
                        'saved_at_utc': '2026-11-03T00:00:00Z',
                        'source': '<synthetic-source>',
                        'denominator': {'requested': 120, 'included': 42,
                                        'excluded': 78, 'not_evaluated': 0},
                        'provenance_status': 'caller_declared_unverified',
                    }],
                }))
            elif path == '/api/c6/auth/logout':
                assert request.headers.get('authorization') == 'Bearer ' + token
                route.fulfill(content_type='application/json', body='{"success":true}')
            else:
                raise AssertionError('unexpected intercepted request: ' + path)

        page.route('**/*', route_handler)
        page.goto('http://c6.test/')
        return page

    page = serve_page('archive_success')
    expect(page.locator('#c6SnapshotArchives')).to_be_hidden()
    page.locator('#scrPctMin').fill('1.5')
    page.locator('#scrRunBtn').click()
    expect(page.locator('#scrSaveC6SnapshotStatus')).to_contain_text('开始选股前请先登录')
    expect(page.locator('#scrResultTable')).to_contain_text('authorization_required')
    assert not query_requests, 'unauthenticated candidate query reached the screener API'
    page.locator('#c6AuthUsername').fill('fixture-user')
    page.locator('#c6AuthPassword').fill('fixture-password')
    page.locator('#c6AuthLogin').click()
    expect(page.locator('#c6AuthPassword')).to_have_value('')
    expect(page.locator('#c6SnapshotArchives')).to_be_visible()
    page.locator('#scrPctMin').fill('1.5')
    page.locator('#scrRunBtn').click()
    expect(page.locator('#scrSaveC6SnapshotStatus')).to_contain_text('已归档 120 只基座成员（命中 42）')
    expect(page.locator('#scrSaveC6SnapshotStatus')).to_contain_text('来源未核验')
    expect(page.locator('#scrResultMeta')).to_contain_text('42')
    expect(page.locator('#scrResultTable')).to_contain_text('600000.SH')
    request = query_requests[-1]
    assert request['authorization'] == 'Bearer ' + token
    query_body = request['body']
    assert query_body.get('market', {}).get('pct_min') == 1.5, query_body
    assert query_body.get('market', {}).get('exclude_st') is True, query_body
    assert query_body['persist_candidate_query'] is True, query_body
    page.locator('#c6SnapshotArchives').click()
    expect(page.locator('#c6SnapshotArchiveList')).to_contain_text('基座 120 / 命中 42 / 排除 78')
    expect(page.locator('#c6SnapshotArchiveList')).to_contain_text('caller_declared_unverified')
    assert '<synthetic-source>' not in page.locator('#c6SnapshotArchiveList').inner_html(), 'source rendered as HTML'
    assert page.evaluate('Object.keys(localStorage).length + Object.keys(sessionStorage).length') == 0
    page.screenshot(path='/out/candidate-desktop.png', full_page=True)
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'mobile horizontal overflow'
    page.screenshot(path='/out/candidate-mobile.png', full_page=True)
    page.locator('#c6AuthLogout').click()
    expect(page.locator('#c6SnapshotArchives')).to_be_hidden()
    expect(page.locator('#c6SnapshotArchiveList')).to_be_empty()
    assert not errors, errors
    page.close()

    failed_page = serve_page('archive_failure')
    failed_page.locator('#c6AuthUsername').fill('fixture-user')
    failed_page.locator('#c6AuthPassword').fill('fixture-password')
    failed_page.locator('#c6AuthLogin').click()
    failed_page.locator('#scrPctMin').fill('1.5')
    failed_page.locator('#scrRunBtn').click()
    expect(failed_page.locator('#scrSaveC6SnapshotStatus')).to_contain_text('快照归档失败')
    expect(failed_page.locator('#scrSaveC6SnapshotStatus')).to_contain_text('未标记为已保存')
    assert not errors, errors
    failed_page.close()
    browser.close()

Path('/out/candidate-result.json').write_text(json.dumps({
    'status': 'passed', 'data_kind': 'synthetic',
    'scope': 'actual Chromium; current desktop template/CSS, extracted real screener handler and C6 JS; API responses intercepted',
    'scenarios': ['unauthenticated_query_blocked_before_api', 'login_and_clear_password',
                  'real_screener_button_to_authenticated_archive',
                  'authenticated_full_denominator_archive',
                  'archive_history_xss_safe_render', 'logout_clears_archive',
                  'archive_failure_not_reported_as_saved', 'mobile_no_horizontal_overflow'],
    'request_paths': requests, 'page_errors': errors,
    'screener_posts': query_requests,
    'source_provenance': 'caller_declared_unverified',
}, indent=2, ensure_ascii=False), encoding='utf-8')
print('CHROMIUM_C6_CANDIDATE_SNAPSHOT_SMOKE_PASSED scenarios=8')
