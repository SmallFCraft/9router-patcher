"""Exercise embedded and standalone logs with all browser requests intercepted."""
import main
from test_dashboard_navigation import dashboard, web, OWN


def test_logs_keep_dashboard_and_filters(dashboard, web, monkeypatch, tmp_path):
    page = dashboard
    monkeypatch.setattr(main.app_paths, 'get_log_dir', lambda: tmp_path)
    (tmp_path / 'router-a.log').write_text('ERROR offline\nINFO ok\n', encoding='utf-8')
    body = web['client'].get('/logs').content
    loads = []
    page.route(OWN + '/logs', lambda route: loads.append(route))
    assert not page.locator('#log-search').count()
    with page.expect_request(OWN + '/logs') as req:
        page.click('[data-nav=logs]', no_wait_after=True)
    assert req.value.resource_type == 'fetch'
    page.click('[data-nav=patches]')
    page.click('[data-nav=logs]')
    page.wait_for_selector('#logs:visible')
    assert len(loads) == 1
    loads[0].fulfill(body=body, content_type='text/html; charset=utf-8')
    page.click('#tab-router')
    assert page.url == OWN + '/#logs/router'
    page.keyboard.press('/')
    assert page.locator('#log-search').evaluate('el => el === document.activeElement')
    page.fill('#log-search', 'offline')
    page.click('[data-level=err]')
    page.wait_for_selector('#pane-router mark')
    page.click('[data-nav=patches]')
    page.fill('#patch-search', 'sse')
    page.go_back()
    page.wait_for_selector('#pane-router mark')
    assert len(loads) == 1
    with page.expect_request(OWN + '/logs'):
        page.click('#scan')
    loads[1].fulfill(body=body, content_type='text/html; charset=utf-8')
    page.wait_for_selector('#logs:not([aria-busy=true]) #pane-router mark')
    assert page.input_value('#log-search') == 'offline'
    assert page.get_attribute('[data-level=err]', 'aria-pressed') == 'true'
    assert page.input_value('#log-clear-scope') == 'router'
    assert page.locator('[id]').evaluate_all('els => new Set(els.map(e => e.id)).size === els.length')
    page.click('#tab-update')
    assert page.url == OWN + '/#logs/update'
    page.click('[data-nav=home]')
    page.evaluate("document.querySelector('#traffic-error').click()")
    page.wait_for_selector('#pane-router:visible')
    assert len(loads) == 2
    for width in (1440, 390, 320):
        page.set_viewport_size({'width': width, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_standalone_log_tabs(dashboard, web, monkeypatch, tmp_path):
    page = dashboard
    monkeypatch.setattr(main.app_paths, 'get_log_dir', lambda: tmp_path)
    body = web['client'].get('/logs').content
    page.route(OWN + '/logs', lambda route: route.fulfill(body=body, content_type='text/html; charset=utf-8'))
    page.goto(OWN + '/logs#router')
    page.wait_for_selector('#pane-router:visible')
    page.click('#tab-app')
    assert page.url == OWN + '/logs#app'
