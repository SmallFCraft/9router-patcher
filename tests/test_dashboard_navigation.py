"""Run the assembled dashboard in Chromium with all browser traffic intercepted."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

import main
from test_web import OWN, REAL_PATCHES, set_scan, web


@pytest.fixture
def dashboard(web, monkeypatch, tmp_path):
    playwright = pytest.importorskip('playwright.sync_api')
    monkeypatch.setattr(main.app_paths, 'get_app_data_dir', lambda: tmp_path)
    monkeypatch.setattr(main.autostart, 'is_enabled', lambda: False)
    monkeypatch.setattr(main, 'probe_router', lambda: dict(up=True, hung=0))
    monkeypatch.setattr(main, 'probe_headroom', lambda: dict(up=True, installed=True, detail='ok'))
    set_scan(monkeypatch, {p.id: 'clean' for p in REAL_PATCHES if p.group == 'sse-hang'})
    client = web['client']
    html = client.get('/')
    assert html.status_code == 200
    errors = []

    def intercept(route):
        url = urlsplit(route.request.url)
        if url.scheme + '://' + url.netloc == OWN and route.request.method == 'GET':
            if url.path == '/':
                headers = {k:v for k,v in route.request.headers.items() if k.startswith('x-dashboard-')}
                response = client.get('/', headers=headers) if headers else html
                return route.fulfill(body=response.content, content_type='text/html; charset=utf-8')
            if url.path == '/api/self-update/status':
                return route.fulfill(json={'ok': True, 'instance': main.PATCHER_INSTANCE})
            if url.path == '/api/traffic':
                return route.fulfill(json={'available': True, 'active': [], 'connectedApps': []})
            if url.path in ('/font.css', '/favicon.ico', '/ui/device.png', '/ui/device-case.png', '/ui/device-board.png'):
                response = client.get(url.path)
                return route.fulfill(body=response.content, content_type=response.headers['content-type'])
            if url.path == '/ui/device.js':
                return route.fulfill(content_type='text/javascript', body='''
                    window.mountDevice = host => {
                      host.append(document.createElement('canvas'));
                      const api = {
                        update: () => {}, change: () => {}, zoom: () => 1, refresh: () => {}, pause: () => {}, resume: () => {},
                        destroy: () => {}
                      };
                      return api;
                    };
                ''')
        errors.append((route.request.method, url.path))
        route.abort()

    with playwright.sync_playwright() as pw:
        executable = os.environ.get('DASHBOARD_TEST_CHROMIUM')
        if not executable and not Path(pw.chromium.executable_path).exists():
            pytest.skip('Set DASHBOARD_TEST_CHROMIUM to a local Chromium executable')
        browser = pw.chromium.launch(executable_path=executable, headless=True)
        page = browser.new_page()
        page.set_default_timeout(3000)
        page.route('**/*', intercept)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto(OWN + '/')
        yield page
        browser.close()
    assert not errors


def test_patch_update_switches_reuse_page_and_pending_work(dashboard, web):
    page = dashboard
    update = web['client'].get('/update').content
    requests, probes, documents = [], [], []
    page.on('request', lambda req: documents.append(req.url) if req.resource_type == 'document' else None)
    page.route(OWN + '/update', lambda route: requests.append(route))
    page.route(OWN + '/update/locks', lambda route: probes.append(route))
    page.click('[data-nav=patches]')
    page.fill('#patch-search', 'sse-hang')
    page.wait_for_selector('#chipLab .lab-key')
    first_chip = page.locator('#chipLab .lab-key').first.element_handle()
    page.click('.fchip[data-state=pending]')
    assert page.locator('.lab-key:enabled').count() == 1
    assert not requests
    with page.expect_request(OWN + '/update') as first:
        page.click('[data-nav=update]', no_wait_after=True)
    assert first.value.resource_type == 'fetch'
    page.wait_for_selector('#update:visible')
    assert not page.is_visible('#scan')
    page.click('[data-nav=patches]')
    page.wait_for_selector('#patches:visible')
    assert page.input_value('#patch-search') == 'sse-hang'
    assert page.locator('#chipLab .lab-key').count() == len({p.group for p in REAL_PATCHES})
    assert page.locator('.lab-key:enabled').count() == 1
    assert first_chip.evaluate("el => el === document.querySelector('#chipLab .lab-key')")
    page.click('[data-nav=update]')
    page.wait_for_selector('#update:visible')
    assert len(requests) == 1
    with page.expect_request(OWN + '/update/locks'):
        requests[0].fulfill(body=update, content_type='text/html; charset=utf-8')
    page.click('[data-key=latest-update] summary')
    page.uncheck('[name=autostop]')
    page.go_back()
    page.wait_for_selector('#patches:visible')
    assert page.get_attribute('.fchip[data-state=pending]', 'aria-pressed') == 'true'
    with page.expect_response(lambda r: r.url.split('#')[0] == OWN + '/'):
        page.click('#scan')
    page.wait_for_selector('#scan:enabled')
    assert page.input_value('#patch-search') == 'sse-hang'
    probes[0].fulfill(json={'locks': [{'pid': 401, 'name': 'worker'}], 'error': ''})
    page.wait_for_selector('#lock-panel .locklist', state='attached')
    assert page.is_visible('#patches')
    page.go_forward()
    page.wait_for_selector('.update-page:visible')
    assert page.is_visible('[name=autostop]') and not page.is_checked('[name=autostop]')
    assert 'PID 401' in page.inner_text('#lock-panel')
    assert len(requests) == len(probes) == 1
    assert not documents


def test_update_tab_can_retry_without_leaving_dashboard(dashboard, web):
    page = dashboard
    update = web['client'].get('/update').content
    page.route(OWN + '/update/locks', lambda route: route.fulfill(json={'locks': [], 'error': ''}))
    page.route(OWN + '/update', lambda route: route.fulfill(body=update, content_type='text/html'))
    page.route(OWN + '/update', lambda route: route.fulfill(status=503), times=1)
    page.click('#layout-toggle')
    page.click('[data-nav=settings]')
    page.click('#settings a[href="/update"]')
    page.click('#update button[data-retry]')
    page.wait_for_selector('#update .update-page:visible')
    assert page.url == OWN + '/#update'
    assert page.get_attribute('[data-nav=update]', 'aria-current') == 'page'
    assert page.get_attribute('#layout-toggle', 'aria-pressed') == 'true'


def test_embedded_update_uses_one_job_and_keeps_console_in_background(dashboard, web):
    page = dashboard
    update = web['client'].get('/update').content
    page.route(OWN + '/update', lambda route: route.fulfill(body=update, content_type='text/html'))
    page.route(OWN + '/update/locks', lambda route: route.fulfill(json={'locks': [], 'error': ''}))
    page.route(OWN + '/update/start', lambda route: route.fulfill(json={'ok': True}))
    page.route(OWN + '/router/align-target', lambda route: route.fulfill(status=409, json={'ok': False}))
    page.evaluate('''() => {
      window.confirmations = 0;
      window.confirm = () => { window.confirmations++; return true; };
      window.EventSource = class {
        constructor() { window.stream = this; }
        close() {}
      };
    }''')
    posts = []
    page.on('request', lambda req: posts.append(req.url) if req.method == 'POST' else None)
    page.click('[data-nav=patches]')
    page.fill('#patch-search', 'sse-hang')
    page.click('[data-nav=update]')
    page.click('#update #align-target-form button')
    page.wait_for_selector('#console-panel:visible')
    assert posts == [OWN + '/update/start']
    assert page.evaluate('window.confirmations') == 1
    page.click('[data-nav=patches]')
    page.wait_for_selector('#patches:visible')
    page.focus('#patch-search')
    page.evaluate('''() => window.stream.onmessage({data: JSON.stringify({type:'done', ok:true})})''')
    assert page.input_value('#patch-search') == 'sse-hang'
    with page.expect_response(lambda r: r.url.split('#')[0] == OWN + '/'):
        page.locator('#patch-search').blur()
    page.wait_for_selector('#scan:enabled')
    assert page.input_value('#patch-search') == 'sse-hang'
    page.click('[data-nav=update]')
    page.wait_for_selector('#con-reload:visible')
    assert page.inner_text('#con-status') == 'thành công'
    assert not page.locator('#update .is-loading').count()
    page.click('#con-reload')
    page.wait_for_selector('#console-panel', state='hidden')
    page.click('[data-nav=patches]')
    assert page.input_value('#patch-search') == 'sse-hang'


def test_loading_job_results_cannot_detach_a_new_console(dashboard, web):
    page = dashboard
    update = web['client'].get('/update').content
    page.route(OWN + '/update', lambda route: route.fulfill(body=update, content_type='text/html'))
    page.route(OWN + '/update/locks', lambda route: route.fulfill(json={'locks': [], 'error': ''}))
    page.route(OWN + '/update/start', lambda route: route.fulfill(json={'ok': True}))
    page.evaluate('''() => {
      window.EventSource = class {
        constructor() { window.stream = this; }
        close() {}
      };
    }''')
    page.click('[data-nav=update]')
    page.click('[data-key=latest-update] summary')
    page.click('#update-form button')
    page.wait_for_selector('#console-panel:visible')
    with page.expect_response(OWN + '/'):
        page.evaluate('''() => window.stream.onmessage({data: JSON.stringify({type:'done', ok:false})})''')
    pending = []
    page.route(OWN + '/update', lambda route: pending.append(route))
    with page.expect_request(OWN + '/update'):
        page.click('#con-reload')
    assert page.is_disabled('#update-form button')
    pending[0].fulfill(status=503)
    page.wait_for_selector('#update-form button:enabled')
    assert page.inner_text('#con-status') == 'thất bại'


def test_drafts_and_open_sections_survive_navigation_and_refresh(dashboard):
    page = dashboard
    page.click('[data-nav=guard]')
    page.click('details[data-key=guard-advanced] summary')
    page.fill('[name=models]', 'draft-*')
    page.click('[data-nav=home]')
    page.wait_for_selector('#home:visible')
    page.click('[data-nav=guard]')
    page.wait_for_selector('#guard:visible')
    assert page.input_value('[name=models]') == 'draft-*'
    with page.expect_response(lambda r: r.url.split('#')[0] == OWN + '/'):
        page.click('#scan')
    page.wait_for_selector('#scan:enabled')
    assert page.input_value('[name=models]') == 'draft-*'
    assert page.locator('details[data-key=guard-advanced]').evaluate('el => el.open')


def test_layout_and_patch_navigation(dashboard):
    page = dashboard
    page.wait_for_selector('#product canvas', state='attached')
    page.click('#layout-toggle')
    page.reload()
    assert page.get_attribute('#layout-toggle', 'aria-pressed') == 'true'
    assert not page.locator('#product canvas').count()
    page.click('#layout-toggle')
    page.wait_for_selector('#product canvas', state='attached')
    page.click('.todo[href="#patches/sse-hang"]')
    page.wait_for_selector('[data-gname="sse-hang"] .gbody:visible')
    page.fill('#patch-search', 'nothing-will-match-this')
    assert page.is_visible('#patch-empty')
    page.click('[data-nav=home]')
    page.click('#summary .panel-head a')
    page.wait_for_selector('#patches:visible')
    assert page.input_value('#patch-search') == ''
    assert not page.is_visible('#patch-empty')
    page.click('#fold-all')
    assert page.inner_text('#fold-all') == 'Mở rộng'
    page.click('#fold-all')
    assert page.inner_text('#fold-all') == 'Thu gọn'


def test_quick_returns_and_incremental_refresh(dashboard, monkeypatch):
    page = dashboard
    page.wait_for_selector('#product canvas', state='attached')
    page.check('#autorefresh')
    page.evaluate("""() => {
        window.before = ['main','#home','#product canvas','#patches','#settings','#fingerprint'].map(s=>document.querySelector(s));
        window.calls = [];
        const send = window.fetch;
        window.fetch = (p,opts) => {calls.push(p);return send(p,opts)};
        window.visible = value => {
            Object.defineProperty(document,'hidden',{value:!value,configurable:true});
            document.dispatchEvent(new Event('visibilitychange'));
        };
        for(let n=0;n<3;n++){visible(false);visible(true)}
    }""")
    assert page.evaluate('calls') == []
    with page.expect_response(lambda r: r.url.split('#')[0] == OWN + '/') as response:
        page.click('#scan')
    page.wait_for_selector('#scan:enabled')
    assert len(response.value.body()) < 1024
    assert page.evaluate('before.every(node=>node.isConnected)')
    page.wait_for_function("calls.includes('/api/traffic')")
    monkeypatch.setattr(main, 'probe_router', lambda: dict(up=False, hung=0))
    with page.expect_response(lambda r: r.url.split('#')[0] == OWN + '/') as changed:
        page.click('#scan')
    page.wait_for_selector('#home [data-service=router][data-up="0"]')
    assert b'id="patches"' not in changed.value.body()
    assert page.evaluate('before.every((node,i)=>i===1 || node.isConnected)')


def test_update_notice_is_keyboard_dismissible(dashboard):
    page = dashboard
    page.evaluate('''() => {
      const instance = document.querySelector('[data-instance]').dataset.instance;
      window.fetch = async () => ({ok:true, json: async () => ({
        ok:true, instance, has_update:true, remote_version:'9.9.9'
      })});
      document.dispatchEvent(new Event('visibilitychange'));
    }''')
    page.wait_for_selector('#self-update-modal:visible', timeout=5000)
    assert page.is_visible('#btn-self-update-open')
    assert not page.is_visible('#btn-self-update-restart')
    page.keyboard.press('Escape')
    page.wait_for_selector('#self-update-modal', state='hidden')
    page.wait_for_function("sessionStorage.getItem('_9r_dismissed_update') === 'has_update:9.9.9'")


def test_service_transition_refreshes_once(dashboard):
    page = dashboard
    page.evaluate('window.confirm = () => true')
    calls = []
    page.route(OWN + '/router/stop', lambda route: route.fulfill(status=202, json={'ok':True}))
    def action(route):
        done = bool(calls)
        calls.append('poll')
        route.fulfill(json={'name':'router-stop', 'running':not done, 'done':done,
                            'router':{'up':not done}, 'headroom':{'up':not done}})
    page.route(OWN + '/action/status', action)
    page.on('request', lambda req: calls.append('refresh') if req.url == OWN + '/' else None)
    page.evaluate("document.querySelector('#logs').setAttribute('aria-busy', 'true')")
    page.click('#services')
    with page.expect_response(OWN + '/', timeout=5000):
        page.click('form[action="/router/stop"] button')
    page.wait_for_selector('#scan:enabled')
    assert calls == ['poll', 'poll', 'refresh']


def test_guard_only_refresh_preserves_fp_blocks(dashboard, monkeypatch):
    page = dashboard
    config = main._model_guard_config()
    monkeypatch.setattr(main, '_model_guard_config', lambda: {**config, 'models':['offline-test']})
    page.click('[data-nav=guard]')
    page.evaluate("""() => {
        window.fp = document.getElementById('fingerprint');
        document.getElementById('guard-blocked').textContent='provider/test';
    }""")
    page.click('#scan')
    page.wait_for_function("document.querySelector('#model-guard-form [name=models]').value === 'offline-test'")
    assert page.evaluate('fp.isConnected')
    assert page.inner_text('#guard-blocked') == 'provider/test'
