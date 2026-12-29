"""Exercise the lock panel without running a real handle scan."""
from test_dashboard_navigation import dashboard
from test_web import OWN, web


def test_inline_lock_probe(dashboard, web):
    page = dashboard
    html = web['client'].get('/update').content
    page.route(OWN + '/update', lambda route: route.fulfill(
        body=html, content_type='text/html; charset=utf-8'))
    pending = []
    page.route(OWN + '/update/locks', lambda route: pending.append(route))
    with page.expect_request(OWN + '/update/locks'):
        page.goto(OWN + '/update')
    panel = page.locator('#lock-panel')
    check = panel.locator('a[href="/update?probe=1"]')
    assert check.get_attribute('aria-disabled') == 'true'
    check.evaluate('el => el.click()')
    pending.pop().fulfill(json={
        'locks': [{'pid': 321, 'name': '<b>node</b>', 'path': 'private-file'}],
        'error': '', 'job_running': False,
    })
    panel.locator('.locklist').wait_for()
    assert '<b>node</b> · PID 321' in panel.inner_text()
    assert not panel.locator('b').count()
    assert 'private-file' not in panel.inner_text()
    assert not pending

    for result, message in [
        ({'locks': [], 'error': ''}, 'Không phát hiện tiến trình'),
        ({'locks': [], 'error': 'probe failed'}, 'Không thể kiểm tra'),
        ({'locks': []}, 'Không thể kiểm tra'),
        ({'locks': [], 'error': '', 'job_running': True}, 'đang cập nhật'),
    ]:
        with page.expect_request(OWN + '/update/locks'):
            check.click()
        pending.pop().fulfill(json=result)
        panel.get_by_text(message).wait_for()
        assert not panel.locator('.locklist').count()
        assert check.get_attribute('aria-disabled') != 'true'
        assert page.url == OWN + '/update'
