"""Render the real dashboard model and patch-board UI against a fake backend."""
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import main
from test_web import OWN, REAL_PATCHES, set_scan, web


@pytest.mark.parametrize('mode', ['3d', 'fallback'])
def test_board_and_device_reflect_real_snapshot(web, monkeypatch, tmp_path, mode):
    playwright = pytest.importorskip('playwright.sync_api')
    monkeypatch.setattr(main.app_paths, 'get_app_data_dir', lambda: tmp_path)
    monkeypatch.setattr(main.autostart, 'is_enabled', lambda: False)
    monkeypatch.setattr(main, 'probe_router', lambda: dict(up=True, hung=2))
    monkeypatch.setattr(main, 'probe_headroom', lambda: dict(up=True, installed=True, detail='ok'))
    pending_groups = {'sse-hang', 'retry-after-honor'}
    group_count = len({p.group for p in REAL_PATCHES})
    pending = [p.id for p in REAL_PATCHES if p.group in pending_groups]
    assert len(pending) == 3
    set_scan(monkeypatch, {patch_id: 'clean' for patch_id in pending})
    client = web['client']
    html = client.get('/').content
    faults, requests, dialogs = [], [], []
    traffic = {'available': True, 'active': [
        {'provider': 'Xingchi GPT', 'model': 'gpt-6', 'client': None, 'count': 2},
        {'provider': 'Anthropic', 'model': 'claude', 'client': 'Claude Code', 'count': 1},
        {'provider': 'Xingchi GPT', 'model': 'gpt-6.3-astra', 'client': None, 'count': 1},
        {'provider': 'Long provider name', 'model': 'long-model-name-0123456789', 'client': None, 'count': 1},
    ], 'error': 'Test provider', 'connectedApps': ['ChatGPT Desktop', 'ZCode']}

    def intercept(route):
        url = urlsplit(route.request.url)
        path, method = url.path, route.request.method
        if url.scheme + '://' + url.netloc == OWN:
            requests.append((method, path))
            if method == 'POST' and path == '/apply':
                return route.fulfill(status=204)
            if method == 'GET' and path == '/':
                return route.fulfill(body=html, content_type='text/html; charset=utf-8')
            if method == 'GET' and path == '/api/self-update/status':
                return route.fulfill(json={'ok': True, 'instance': main.PATCHER_INSTANCE,
                                           'operation': '', 'restart_supported': True})
            if method == 'GET' and path == '/api/traffic':
                return route.fulfill(json=traffic)
            if method == 'GET' and path in ('/api/fingerprint/models', '/api/fingerprint/job'):
                return route.fulfill(json={'ok': True, 'models': [], 'job': None})
            if method == 'GET' and path in ('/font.css', '/favicon.ico', '/ui/device.png',
                        '/ui/device-case.png', '/ui/device-board.png', '/ui/device.js'):
                response = client.get(path)
                assert response.status_code == 200
                return route.fulfill(body=response.content,
                                     content_type=response.headers['content-type'])
        faults.append((method, path))
        route.abort()

    with playwright.sync_playwright() as pw:
        exe = os.environ.get('DASHBOARD_TEST_CHROMIUM')
        if not exe and not Path(pw.chromium.executable_path).exists():
            pytest.skip('set DASHBOARD_TEST_CHROMIUM')
        browser = pw.chromium.launch(executable_path=exe, headless=True,
            args=['--disable-webgl' if mode == 'fallback' else '--enable-unsafe-swiftshader'])
        page = browser.new_page(viewport={'width': 1440, 'height': 940}, reduced_motion='reduce')
        page.set_default_timeout(12000)
        page.route('**/*', intercept)
        page.on('pageerror', lambda error: faults.append(str(error)))
        page.on('dialog', lambda dialog: dialogs.append(dialog.message) or dialog.dismiss())
        page.goto(OWN + '/')
        page.wait_for_function("() => document.querySelector('#product canvas')?.width > 0 || document.querySelector('#product img')?.naturalWidth > 0")
        assert page.locator('[data-pose=case]').get_attribute('aria-pressed') == 'true'
        assert page.locator('#pins').is_hidden()
        assert page.locator('#product canvas').count() == (1 if mode == '3d' else 0)
        if mode == 'fallback':
            page.wait_for_function("() => document.querySelector('#product img')?.naturalWidth > 0")
            assert page.locator('#product').evaluate("el => getComputedStyle(el.querySelector('img')).filter") == 'none'
        assert page.locator('.partRow').count() == 3 and page.locator('.pin').count() == 3
        assert page.locator('.unit').count() == group_count and page.locator('.unit.pending').count() == 2
        assert page.locator('[data-device-view]').all_inner_texts() == ['Luồng', 'Thiết bị']
        assert page.locator('[data-device-view=flow]').get_attribute('aria-pressed') == 'true'
        assert page.locator('.model-poses').is_hidden()
        playwright.expect(page.locator('#traffic-status')).to_have_text('5 yêu cầu đang xử lý')
        assert page.locator('#traffic-flow select').count() == 0
        assert page.locator('#traffic-providers strong').all_text_contents() == [r['provider'] for r in traffic['active']]
        assert page.locator('#traffic-providers .traffic-model').all_text_contents() == [r['model'] for r in traffic['active']]
        assert page.locator('#traffic-clients strong').all_text_contents() == ['Claude Code', 'Chưa rõ ứng dụng', 'ChatGPT Desktop', 'ZCode']
        assert page.locator('#traffic-clients small').all_text_contents() == ['1 yêu cầu', '4 yêu cầu', 'Đã kết nối', 'Đã kết nối']
        fingerprint = page.locator('#traffic-fingerprint')
        assert fingerprint.is_hidden()
        assert 'Test provider' in page.inner_text('#traffic-error')
        assert page.locator('#product').evaluate('el => getComputedStyle(el).opacity') == '1'
        assert '5 yêu cầu đang xử lý' in page.inner_text('#indicators')
        reads = requests.count(('GET', '/api/traffic'))
        assert page.evaluate("""() => {
            const node = document.querySelector('#traffic-providers strong');
            document.querySelector('[data-device-view=model]').click();
            document.querySelector('[data-device-view=flow]').click();
            return node.isConnected && document.querySelector('.device-field').dataset.requests === '5';
        }""")
        assert requests.count(('GET', '/api/traffic')) == reads
        product = page.locator('#product')
        def wheel(delta, ctrl=False):
            return product.evaluate('''(el, [deltaY, ctrlKey]) => !el.dispatchEvent(
                new WheelEvent('wheel', {bubbles:true, cancelable:true, deltaY, ctrlKey}))''', [delta, ctrl])

        many_width = product.bounding_box()['width']
        arrows = page.locator('.traffic-arrows:visible')
        assert arrows.count() == 2
        assert arrows.evaluate_all("els => els.map(el => el.getAttribute('d').split('M').length - 1)") == [6, 6]
        assert not wheel(-120, ctrl=True)
        assert wheel(-120)
        assert product.bounding_box()['width'] > many_width
        page.click('#resetModel')
        assert product.bounding_box()['width'] == pytest.approx(many_width)
        for width in (1440, 1024, 390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert page.locator('#product').bounding_box()['height'] > 100
            assert page.locator('#traffic-providers .traffic-node:visible').count() == 4
            if width < 400:
                page.wait_for_function("""() => [...document.querySelectorAll('.traffic-arrows')].every(
                    el => el.getAttribute('d').split('M').length === 3)""")
            assert page.locator('.traffic-node').evaluate_all('''els => els.every(el =>
                el.getBoundingClientRect().bottom <= document.querySelector('.traffic-readout').getBoundingClientRect().top &&
                [...el.querySelectorAll('strong,small,.traffic-model')].every(x => x.scrollWidth <= x.clientWidth))''')
        page.set_viewport_size({'width': 1440, 'height': 940})
        page.click('[data-device-view=model]')
        assert '2 yêu cầu đang xử lý' in page.inner_text('#indicators')
        assert wheel(-120)
        for _ in range(10):
            wheel(-120)
        playwright.expect(page.locator('#plus')).to_be_disabled()
        assert not wheel(-120)
        assert wheel(120)
        page.click('#resetModel')
        playwright.expect(page.locator('#plus')).to_be_enabled()
        traffic.update(active=traffic['active'][:1], connectedApps=['Codex'])
        page.click('[data-device-view=flow]')
        playwright.expect(page.locator('#traffic-clients strong')).to_have_text(['Chưa rõ ứng dụng', 'ChatGPT (Codex)'])
        assert page.locator('#traffic-clients small').all_text_contents() == ['2 yêu cầu', 'Đã kết nối']
        assert arrows.evaluate_all("els => els.map(el => el.getAttribute('d').split('M').length - 1)") == [2, 2]
        assert '2 yêu cầu' in page.inner_text('#traffic-providers')
        assert product.bounding_box()['width'] > many_width * 1.2
        assert wheel(120)
        adjusted = product.bounding_box()['width']
        traffic['active'][0]['client'] = 'Codex'
        traffic['active'].append(dict(traffic['active'][0], client='Claude Code', count=1))
        playwright.expect(page.locator('#traffic-status')).to_have_text('3 yêu cầu đang xử lý')
        assert page.locator('#traffic-providers small').all_text_contents() == ['3 yêu cầu']
        assert page.locator('#traffic-clients .active strong').all_text_contents() == ['ChatGPT (Codex)', 'Claude Code']
        assert page.locator('#traffic-clients small').all_text_contents() == ['2 yêu cầu', '1 yêu cầu']
        assert arrows.evaluate_all("els => els.map(el => el.getAttribute('d').split('M').length - 1)") == [3, 3]
        assert product.bounding_box()['width'] == pytest.approx(adjusted)
        for _ in range(10):
            wheel(120)
        assert not wheel(120)
        page.click('#resetModel')
        page.emulate_media(reduced_motion='no-preference')
        assert not page.locator('button[data-traffic-direction]').count()
        assert page.locator('.traffic-legend span').all_inner_texts() == ['Yêu cầu', 'Phản hồi']
        pulses = page.locator('.traffic-pulse')
        assert pulses.evaluate_all('els => els.map(el => getComputedStyle(el).animationDirection)') == ['reverse', 'normal']
        assert pulses.evaluate_all('els => new Set(els.map(el => getComputedStyle(el).stroke)).size') == 2
        page.click('#traffic-pause')
        assert pulses.evaluate_all("els => els.every(el => getComputedStyle(el).animationPlayState === 'paused')")
        assert arrows.count() == 2
        page.emulate_media(reduced_motion='reduce')
        assert page.locator('#traffic-pause').get_attribute('aria-pressed') == 'true'
        assert page.locator('.device-field').get_attribute('data-traffic-paused') == 'true'
        assert page.locator('.device-field').get_attribute('data-mode') == 'case'
        assert page.locator('#product canvas').count() == (1 if mode == '3d' else 0)
        page.click('[data-device-view=model]')
        traffic.update(connectedApps=[], active=[dict(traffic['active'][0], client=None)])
        page.click('[data-device-view=flow]')
        reads = requests.count(('GET', '/api/traffic'))
        page.evaluate("""() => {
            for (let i = 0; i < 2; i++) document.dispatchEvent(new Event('dashboard:manual-refresh'));
        }""")
        playwright.expect(page.locator('#traffic-clients strong')).to_have_text(['Chưa rõ ứng dụng'])
        assert requests.count(('GET', '/api/traffic')) == reads + 1
        page.click('[data-device-view=model]')
        for sample, state, status in (
            ({'available': True, 'active': [], 'error': 'Xingchi GPT'}, 'error', 'Nhà cung cấp gặp lỗi'),
            ({'available': True, 'active': [], 'error': None}, 'idle', 'Không có yêu cầu đang xử lý'),
            ({'available': False, 'active': [], 'error': None}, 'missing', 'Chưa đọc được dữ liệu luồng'),
        ):
            traffic.update(sample)
            page.click('[data-device-view=flow]')
            page.evaluate("document.dispatchEvent(new Event('dashboard:manual-refresh'))")
            playwright.expect(page.locator('#traffic-status')).to_have_text(status)
            assert page.locator('.device-field').get_attribute('data-traffic-state') == state
            assert page.locator('#traffic-pause').is_disabled()
            assert page.locator('.traffic-pulse:visible').count() == 0
            assert arrows.count() == 0
            page.click('[data-device-view=model]')
        page.click('[data-pose=layers]')
        page.wait_for_selector('#guides .wire', state='attached')
        page.click('[data-pose=board]')
        page.wait_for_function("() => !document.querySelector('#pins').hidden")
        assert page.locator('#pins').is_visible()
        page.click('#pins [data-part="2"]') if mode == 'fallback' else page.click('#indicators [data-part="2"]')
        page.wait_for_selector('#patches:visible')
        assert page.locator('.lab-key').count() == group_count
        assert page.locator('.lab-key.lab-pending').count() == 2
        page.click('[data-nav=home]')
        page.wait_for_selector('#home:visible')
        if mode == '3d':
            page.wait_for_function("() => document.querySelector('#product canvas')?.width > 0")
        else:
            page.wait_for_function("() => document.querySelector('#product img')?.naturalWidth > 0")
        page.click('[data-nav=patches]')
        page.wait_for_selector('#chipLab .lab-key')
        page.fill('#patch-search', 'sse-hang')
        assert page.locator('.lab-key:enabled').count() == 1
        assert 'SSE' in page.inner_text('#chipLab .lab-detail')
        page.fill('#patch-search', '')
        page.locator('.lab-key.lab-ready').first.click()
        page.click('#chipLab [data-board-action=revert]')
        assert dialogs and 'Gỡ toàn bộ' in dialogs[-1]
        assert not any(method != 'GET' for method, _ in requests)
        if mode == '3d':
            page.locator('[data-lab-id="sse-hang"]').click()
            with page.expect_request(lambda req: req.method == 'POST') as submitted:
                page.click('#chipLab [data-board-action=apply]')
            assert submitted.value.url == OWN + '/apply'
            assert parse_qs(submitted.value.post_data or '') == {'ids': ['sse-hang']}
        page.click('[data-nav=home]')
        page.wait_for_selector('#home:visible')
        assert page.locator('#product canvas').count() == (1 if mode == '3d' else 0)
        page.click('#layout-toggle')
        page.wait_for_function("() => !document.querySelector('.device-field').getClientRects().length")
        assert page.locator('#product canvas').count() == (1 if mode == '3d' else 0)
        assert page.locator('#miniBoard').is_hidden()
        page.reload()
        page.wait_for_function("() => !document.querySelector('.device-field').getClientRects().length")
        assert page.locator('#product canvas').count() == 0
        assert page.locator('#miniBoard').is_hidden()
        page.click('#layout-toggle')
        page.wait_for_function("() => document.querySelector('#product canvas')?.width > 0 || document.querySelector('#product img')?.naturalWidth > 0")
        assert page.locator('#miniBoard .unit').count() == group_count
        page.locator('[data-board-open]').click()
        page.wait_for_selector('#chipLab .lab-key')
        assert page.locator('.lab-key:enabled').count() == group_count
        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            if page.locator('#home').is_hidden():
                page.click('#openNav')
                page.click('[data-nav=home]')
                page.wait_for_selector('#home:visible')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        traffic.update({'available': True, 'active': [], 'error': 'Xingchi GPT'})
        page.click('[data-device-view=flow]')
        page.evaluate("document.dispatchEvent(new Event('dashboard:manual-refresh'))")
        playwright.expect(page.locator('#traffic-providers strong')).to_have_text('Xingchi GPT')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.click('[data-device-view=model]')
        page.locator('#indicators [data-part="1"]').click()
        assert page.locator('#service-dialog').is_visible()
        page.keyboard.press('Escape')
        traffic.update(active=[{'provider': 'Xingchi GPT', 'model': 'gpt-6',
                                'client': None, 'count': 1}],
                       error=None, fingerprint={'round': 2, 'sample': 3, 'samples': 3})
        page.click('[data-device-view=flow]')
        page.evaluate("document.dispatchEvent(new Event('dashboard:manual-refresh'))")
        playwright.expect(fingerprint).to_be_visible()
        assert 'Vòng 2' in fingerprint.inner_text() and 'Đang gửi mẫu 3/3' in fingerprint.inner_text()
        assert page.locator('#traffic-status').inner_text() == '1 yêu cầu đang xử lý'
        assert page.locator('#traffic-clients small').all_text_contents() == ['1 yêu cầu']
        page.click('[data-device-view=model]')
        reads = requests.count(('GET', '/api/traffic'))
        page.evaluate("document.dispatchEvent(new Event('dashboard:manual-refresh'))")
        page.wait_for_timeout(3100)
        assert requests.count(('GET', '/api/traffic')) == reads
        traffic.update(available=False, active=[])
        assert page.evaluate("""() => {
            document.querySelector('[data-device-view=flow]').click();
            const field = document.querySelector('.device-field');
            return field.dataset.requests === '' && field.dataset.trafficState !== 'active'
                && document.querySelector('#traffic-providers strong').textContent === 'Xingchi GPT'
                && document.querySelector('#traffic-clients small').textContent === 'Lần gần nhất'
                && document.querySelector('#traffic-fingerprint').hidden;
        }""")
        playwright.expect(page.locator('#traffic-status')).to_have_text('Dữ liệu tạm gián đoạn · Đang thử lại')
        assert page.inner_text('#traffic-providers strong') == 'Xingchi GPT'
        assert page.inner_text('#traffic-clients small') == 'Lần gần nhất'
        assert page.locator('.device-field').get_attribute('data-requests') == ''
        assert not page.locator('.traffic-pulse:visible').count()
        assert fingerprint.is_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        progress = traffic.pop('fingerprint')
        playwright.expect(fingerprint).to_be_hidden()
        assert page.inner_text('#traffic-status') == 'Chưa đọc được dữ liệu luồng'
        traffic.update(available=True, active=[])
        traffic['fingerprint'] = progress
        page.click('.traffic-retry')
        playwright.expect(fingerprint).to_be_visible()
        assert page.inner_text('#traffic-status') == 'Không có yêu cầu đang xử lý'
        fingerprint.click()
        page.wait_for_selector('#fingerprint:visible')
        browser.close()
    assert faults == []
    assert [path for method, path in requests if method == 'POST'] == (
        ['/apply'] if mode == '3d' else []
    )
