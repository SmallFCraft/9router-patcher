"""Navigation and summary contracts for the local, server-rendered dashboard."""
import re

from test_web import REAL_PATCHES, set_scan, web


def test_home_prioritizes_services_and_pending_patches(web, monkeypatch):
    pending = [p.id for p in REAL_PATCHES if p.group == 'sse-hang']
    assert len(pending) > 1
    set_scan(monkeypatch, {pid: 'clean' for pid in pending})
    html = web['client'].get('/').text
    assert 'lang="vi"' in html
    home = html.split('data-page="home"', 1)[1].split('data-page="patches"', 1)[0]
    assert 'data-service="router"' in home and 'data-hung' in home
    assert f'data-pending="{len(pending)}"' in home
    assert home.count('href="#patches/sse-hang"') == 1
    assert 'id="model-guard-form"' not in home
    assert 'id="patch-search"' not in home
    assert 'action="/revert"' not in home


def test_dashboard_template_supports_pre_refresh_backend(web):
    # A running source Patcher reads edited templates before Python is restarted.
    import main
    context = web['client'].get('/').context.copy()
    context.pop('known')
    context.pop('rev')
    html = main.templates.env.get_template('index.html').render(context)
    assert html.count('</main>') == 1
    assert 'data-page="update"' in html and 'data-page="logs"' in html


def test_offline_views_have_one_destination_each(web, monkeypatch, tmp_path):
    # Live access logs can contain URLs even on pages that don't load those assets.
    monkeypatch.setattr('main.app_paths.get_log_dir', lambda: tmp_path)
    for endpoint in ('/', '/logs', '/update'):
        html = web['client'].get(endpoint).text
        nav = html.split('<nav ', 1)[1].split('</nav>', 1)[0]
        for destination in ('/', '/#patches', '/update', '/logs', '/#guard', '/#fingerprint', '/#settings'):
            assert nav.count(f'href="{destination}"') == 1
        assert 'id="layout-toggle"' in html and 'id="theme-toggle"' in html
        assert 'href="/font.css?v=be-vietnam-pro-1"' in html
        assert not re.search(r'(?:src|href)="https?://', html)
        if endpoint == '/':
            for tab in ('home', 'patches', 'guard', 'fingerprint', 'settings'):
                assert html.count(f'<section data-page="{tab}"') == 1
            assert '/ui/device.js?v=8' in html and '/ui/device.png?v=3' in html
            assert 'data-device-case="/ui/device-case.png?v=3"' in html
            assert 'data-device-board="/ui/device-board.png?v=3"' in html
            assert all(marker in html for marker in ('id="guides"', 'id="pins"', 'data-pose="layers"',
                'data-pose="case"', 'data-pose="board"', 'id="chipLab"', 'id="miniBoard"'))
            assert 'data-device-view="flow"' in html and 'data-mode="case"' in html
            assert 'Tách lớp' in html and 'id="traffic-flow"' in html
            assert '/api/traffic' in html and 'data-traffic-state="idle"' in html
            assert 'Mô phỏng' not in html and 'Bản xem thử' not in html
        else:
            assert '/ui/device.js' not in html


def test_home_never_shows_success_for_a_failed_scan(web, monkeypatch):
    import engine

    def broken(*args, **kwargs):
        raise engine.PatchError('Scan unavailable')

    monkeypatch.setattr(engine, 'scan', broken)
    response = web['client'].get('/')
    assert response.status_code == 200
    assert 'Không quét được' in response.text
    assert 'Đã áp dụng đủ' not in response.text
    assert 'data-scan-error="1"' in response.text
    assert 'form="apply-all-form"' not in response.text


def test_active_requests_alone_are_not_a_stall(web, monkeypatch):
    import main

    monkeypatch.setattr(main, 'probe_router', lambda: {'up': True, 'hung': 2})
    html = web['client'].get('/').text
    assert '9router đang xử lý' in html
    assert 'data-hung="2">2</span>' in html
    assert 'yêu cầu treo' not in html.lower()
    assert 'đang xử lý' in html.lower()


def test_mismatch_blocks_bulk_actions_in_both_views(web, monkeypatch):
    import main

    monkeypatch.setattr(main.updater, 'check_router_compatibility', lambda *_: {
        'local': '0.6.4', 'target': '0.6.5', 'compatible': False, 'relation': 'older',
    })
    html = web['client'].get('/').text
    assert 'form="apply-all-form"' not in html
    bulk = html.split('id="apply-all-form"', 1)[1].split('</form>', 1)[0]
    assert 'disabled' in bulk
    assert 'id="revert-all-form"' in html
