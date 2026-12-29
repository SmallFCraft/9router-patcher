"""Exercise the dashboard tools with a detached DOM and fake fetch responses."""
import os
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader


@pytest.fixture()
def tools_page():
    playwright = pytest.importorskip('playwright.sync_api')
    root = Path(__file__).resolve().parents[1] / 'templates'
    env = Environment(loader=FileSystemLoader(root), autoescape=True)
    env.globals.update(icon=lambda name: '')
    panels = ''.join(env.get_template(f'panels/{name}.html').render(
        model_guard=dict(mode='balanced', retry=True, normalize={}, models=[], blocked=[], aliases=[], rules={}),
        fingerprint=dict(enabled=True, settings=dict(max_rounds=3, threshold=.75), package={}, blocked=[]),
        ua_versions=dict(effective=dict(cli='claude-cli/2.3.4 (external, cli)', codex='codex_cli_rs/0.123.0 (Windows)'),
                         fallback={}, auto=False),
    ) for name in ('guard', 'fingerprint', 'settings'))
    with playwright.sync_playwright() as pw:
        executable = os.environ.get('DASHBOARD_TEST_CHROMIUM')
        if not executable and not Path(pw.chromium.executable_path).exists():
            pytest.skip('Set DASHBOARD_TEST_CHROMIUM to a local Chromium executable')
        browser = pw.chromium.launch(executable_path=executable, headless=True)
        page = browser.new_page(offline=True)
        page.set_default_timeout(2500)
        page.set_content(f'<main>{panels}</main>')
        page.evaluate('''() => {
          window.toast = () => {};
          window.calls = [];
          window.visibility = hidden => {
            Object.defineProperty(document, 'hidden', {value:hidden, configurable:true});
            document.dispatchEvent(new Event('visibilitychange'));
          };
          window.fetch = async (url, options) => {
            calls.push([url, Object.fromEntries(new URLSearchParams(options.body))]);
            return {json: async () => ({ok:true, auto:true, effective:{codex:'new',cli:'new'},
              models:[{node:'sample',full:'demo/test',upstream:'test',provider:'demo',kind:'responses'}]})};
          };
          window.navigate = page => {
            document.documentElement.dataset.page = page;
            document.dispatchEvent(new CustomEvent('9r:page', {detail:{page}}));
          };
          const main = document.querySelector('main'), original = main.innerHTML;
          window.refresh = () => {main.innerHTML = original; navigate(document.documentElement.dataset.page)};
        }''')
        for name in ('guard', 'settings', 'fingerprint'):
            page.add_script_tag(content=(root / 'scripts' / f'{name}.js').read_text(encoding='utf-8'))
        yield page
        browser.close()


def test_only_load_models_on_fingerprint_page_and_preserve_form(tools_page):
    page = tools_page
    page.evaluate("navigate('guard')")
    assert page.evaluate('calls') == []
    page.evaluate("navigate('fingerprint')")
    page.get_by_role('combobox', name='Mô hình', exact=True).fill('samp')
    page.press('#fp-filter', 'ArrowDown')
    page.press('#fp-filter', 'Enter')
    assert page.is_hidden('#fp-model')
    page.select_option('[name=kind]', 'messages')
    page.select_option('[name=rounds]', '3')
    page.fill('[name=threshold]', '0.92')
    page.evaluate('refresh()')
    assert 'demo/test' in page.input_value('#fp-filter')
    assert page.input_value('[name=model]') == 'demo/test'
    assert page.input_value('[name=kind]') == 'messages'
    assert page.input_value('[name=rounds]') == '3'
    assert page.input_value('[name=threshold]') == '0.92'
    urls = [url for url, _ in page.evaluate('calls')]
    assert urls.count('/api/fingerprint/models') == 1
    assert set(urls) <= {'/api/fingerprint/models', '/api/fingerprint/job'}


@pytest.mark.parametrize('source', ['router', 'custom'])
def test_fingerprint_sources_share_model_controls_and_submission(tools_page, source):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      window.fetch = async (url, options) => {
        const response = await base(url, options);
        if (url.endsWith('/custom/models')) return {json:async()=>({ok:true,models:[{id:'demo/test'}]})};
        if (url.endsWith('/run')) return {json:async()=>({ok:false,error:'Busy'})};
        return response;
      };
      navigate('fingerprint');
    }""")
    if source == 'custom':
        page.click('#fp-custom')
        page.fill('#fp-base', 'https://example.org/v1')
        page.fill('#fp-key', 'fixture')
    assert page.is_visible('#fp-fetch')
    page.select_option('[name=kind]', 'messages')
    page.click('#fp-fetch')
    page.fill('#fp-filter', 'demo')
    page.press('#fp-filter', 'Enter')
    page.fill('#fp-filter', 'wrong')
    page.press('#fp-filter', 'Escape')
    assert page.input_value('[name=model]') == 'demo/test'
    assert page.input_value('[name=kind]') == 'messages'
    page.select_option('[name=rounds]', '2')
    page.fill('[name=threshold]', '0.85')
    page.evaluate('refresh()')
    assert '6 yêu cầu' in page.inner_text('#fp-count')
    page.click('#fingerprint-form [type=submit]')
    assert page.inner_text('#fp-error') == 'Busy'
    body, = page.evaluate("calls.filter(([url])=>url.endsWith('/run')).map(([,body])=>body)")
    assert (body['model'], body['kind'], body['rounds'], body['threshold']) == ('demo/test','messages','2','0.85')
    assert ('api_key' in body) == (source == 'custom')
    assert ('provider' in body) == (source == 'router')


def test_reload_models_when_returning_to_fingerprint(tools_page):
    page = tools_page
    page.evaluate("""() => {
      window.now = 0;
      performance.now = () => now;
      navigate('fingerprint');
    }""")
    page.click('#fp-filter')
    page.locator('#fp-model [role=option]').first.click()
    page.evaluate("now = 59999; navigate('guard');refresh();navigate('fingerprint');visibility(true);visibility(false)")
    assert page.evaluate("calls.filter(([url])=>url.endsWith('/models')).length") == 1
    assert page.input_value('[name=model]') == 'demo/test'
    page.evaluate("""() => {
      now = 60000;
      navigate('guard');
      window.fetch = async () => ({json: () => new Promise(resolve => window.finish = resolve)});
      navigate('fingerprint');
    }""")
    page.click('#fp-filter')
    assert page.locator('#fp-model [role=option]').count() == 1
    assert page.input_value('[name=model]') == 'demo/test'
    assert page.is_disabled('#fingerprint-form [type=submit]')
    page.evaluate("finish({ok:true, models:[]})")
    assert page.locator('#fp-model [role=option]').count() == 0
    assert page.input_value('[name=model]') == ''
    assert page.is_disabled('#fingerprint-form [type=submit]')


def test_refresh_bypasses_router_cache_only_on_active_router_page(tools_page):
    page = tools_page
    page.evaluate("""() => {
      window.manual = () => document.dispatchEvent(new Event('dashboard:manual-refresh'));
      navigate('fingerprint');
    }""")
    page.click('#fp-fetch')
    page.evaluate("manual()")
    assert page.evaluate("calls.filter(([url])=>url.endsWith('/models')).length") == 3
    page.click('#fp-custom')
    page.fill('#fp-base', 'https://example.org/v1')
    page.fill('#fp-key', 'fixture')
    page.evaluate("manual();navigate('guard');manual();navigate('fingerprint')")
    assert not page.input_value('#fp-key')
    page.click('#fp-router')
    assert page.evaluate("calls.filter(([url])=>url.endsWith('/models')).length") == 3


def test_failed_router_refresh_keeps_choice_but_blocks_run_until_revalidated(tools_page):
    page = tools_page
    page.evaluate("navigate('fingerprint')")
    page.click('#fp-filter')
    page.locator('#fp-model [role=option]').click()
    page.evaluate("""() => {
      window.base = window.fetch;
      window.fetch = async () => ({json:async()=>({ok:false,error:'offline'})});
    }""")
    page.click('#fp-fetch')
    assert page.input_value('[name=model]') == 'demo/test'
    assert page.is_disabled('#fingerprint-form [type=submit]')
    page.evaluate("() => { window.fetch = base; }")
    page.click('#fp-fetch')
    assert page.is_enabled('#fingerprint-form [type=submit]')


def test_live_job_pauses_only_for_hidden_browser_tab(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      window.fetch = async (url, options) => {
        const res = await base(url, options);
        const job = {id:'pending',state:'sampling',target:{model:'test'},rounds:[]};
        if (url.endsWith('/job')) return {json:async()=>({ok:true,job})};
        if (url.includes('/job?')) return {json:async()=>({ok:true,job:{...job,
          state:'done',finished:1,verdict:{verdict:'cancelled'}}})};
        return res;
      };
      navigate('fingerprint');
    }""")
    assert page.is_visible('#fp-stop')
    page.evaluate("navigate('guard');visibility(true)")
    page.wait_for_timeout(1100)
    assert page.evaluate("calls.every(([url])=>!url.includes('/job?'))")
    page.evaluate("visibility(false)")
    page.wait_for_selector('#fp-stage[data-state=cancelled]', timeout=700)
    assert page.evaluate("calls.filter(([url])=>url.endsWith('/job?id=pending')).length") == 1


def test_fingerprint_sources_keep_independent_rounds_and_threshold(tools_page):
    page = tools_page
    page.evaluate("navigate('fingerprint')")
    page.select_option('[name=rounds]', '3')
    page.fill('[name=threshold]', '0.9')
    page.click('#fp-custom')
    assert page.input_value('[name=rounds]') == '1'
    assert page.input_value('[name=threshold]') == '0.75'
    page.select_option('[name=rounds]', '2')
    page.evaluate('refresh()')
    assert '6 yêu cầu' in page.inner_text('#fp-count')
    page.click('#fp-router')
    assert '9 yêu cầu' in page.inner_text('#fp-count')
    assert page.input_value('[name=threshold]') == '0.9'


@pytest.mark.parametrize('source', ['router', 'custom'])
def test_model_list_cannot_cross_sources(tools_page, source):
    page = tools_page
    page.evaluate("""source => {
      const base = window.fetch;
      window.fetch = (url, opts) => {
        if (url.endsWith('/models') && url.includes('/custom/') === (source === 'custom'))
          return new Promise(resolve => window.finishList = () => resolve({json:async()=>({
            ok:true,models:[{id:'stale',full:'stale'}]
          })}));
        return base(url, opts);
      };
      navigate('fingerprint');
    }""", source)
    page.click('#fp-custom')
    if source == 'custom':
        page.fill('#fp-base', 'https://example.org/v1')
        page.fill('#fp-key', 'fixture')
        page.click('#fp-fetch')
        page.click('#fp-router')
    page.evaluate('finishList()')
    page.click('#fp-filter')
    assert page.locator('#fp-model [role=option]').count() == int(source == 'custom')
    assert 'stale' not in page.text_content('#fp-model')
    assert not page.input_value('#fp-key')
    assert page.is_disabled('#fingerprint-form [type=submit]')


def test_slow_result_restore_respects_selected_source(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      window.fetch = (url, options) => url.endsWith('/job') ?
        new Promise(resolve => window.reply = job => resolve({json:async()=>({ok:true,job})})) : base(url,options);
      navigate('fingerprint');
    }""")
    page.click('#fp-custom')
    page.fill('#fp-filter', 'manual/test')
    page.evaluate("""reply({id:'old',mode:'router',state:'done',finished:1,target:{model:'demo/test'},
      can_retry:true,rounds:[{samples:[]}],verdict:{verdict:'unsure'}})""")
    assert page.is_hidden('#fp-result')
    assert page.input_value('#fp-filter') == 'manual/test'
    page.click('#fp-router')
    assert page.is_visible('[data-retry=round]')


def test_custom_models_are_explicit_searchable_and_private(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      window.fetch = async (url, options) => {
        const r = await base(url, options);
        if (url.endsWith('/custom/models')) return {json:async()=>({ok:true,models:[{id:'a/chat'},{id:'b/test'}]})};
        if (url.endsWith('/run')) return {json:async()=>({ok:true,job:{
          id:4,mode:'custom',finished:1,rounds:[],target:{model:'b/test'},verdict:{verdict:'fake'}}})};
        return r;
      };
      navigate('fingerprint');
    }""")
    page.click('#fp-filter')
    page.locator('#fp-model [role=option]').click()
    page.click('#fp-custom')
    page.fill('#fp-base', 'https://example.org/v1')
    assert page.is_hidden('#fp-endpoint')
    assert page.get_by_role('combobox', name='Endpoint', exact=True).is_visible()
    page.fill('#fp-key', 'fixture')
    page.select_option('[name=kind]', 'responses')
    page.evaluate('refresh()')
    assert page.input_value('#fp-key') == 'fixture'
    assert all('custom' not in url for url, _ in page.evaluate('calls'))
    page.click('#fp-fetch')
    page.fill('#fp-filter', 'tes')
    assert page.locator('#fp-model [role=option]').count() == 1
    page.press('#fp-filter', 'Enter')
    assert page.input_value('[name=model]') == 'b/test'
    assert page.input_value('[name=kind]') == 'responses'
    assert page.evaluate('calls.at(-1)[0]') == '/api/fingerprint/custom/models'
    assert page.evaluate('calls.at(-1)[1].endpoint') == '/v1/responses'
    page.evaluate("navigate('guard');navigate('fingerprint')")
    assert not page.input_value('#fp-key')
    page.fill('#fp-key', 'fixture')
    assert page.input_value('[name=model]') == 'b/test'
    page.click('#fingerprint-form [type=submit]')
    assert 'API tùy chỉnh' in page.inner_text('#fp-result')
    assert not page.locator('#fp-result button').count()
    url, body = page.evaluate('calls.at(-1)')
    assert url == '/api/fingerprint/run'
    assert body['mode'] == 'custom' and body['model'] == 'b/test'
    assert body['endpoint'] == '/v1/responses' and body['api_key'] == 'fixture'
    assert not body.get('provider') and not body.get('upstream')
    page.click('#fp-router')
    assert page.input_value('#fp-key') == ''
    assert page.get_by_role('combobox', name='Endpoint', exact=True).is_visible()
    assert page.is_hidden('#fp-override')
    assert page.input_value('[name=model]') == 'demo/test'
    page.click('#fingerprint-form [type=submit]')
    assert 'api_key' not in page.evaluate('calls.at(-1)[1]')


def test_custom_endpoint_keeps_one_inline_error_and_does_not_leak_to_router(tools_page):
    page = tools_page
    page.evaluate("""() => {
      window.alerts = [];
      window.toast = text => alerts.push(text);
      const fetch = window.fetch;
      window.fetch = async (url, options) => {
        const response = await fetch(url, options);
        return url.endsWith('/run') ? {json:async()=>({ok:false,error:'Kiểm tra đường dẫn.'})} : response;
      };
      navigate('fingerprint');
    }""")
    page.click('#fp-custom')
    page.fill('#fp-base', 'https://api.example.org/v1')
    page.fill('#fp-key', 'fixture')
    page.fill('#fp-filter', 'demo/model')
    assert page.locator('[name=kind] option').all_text_contents() == [
        'Tự động', 'chat/completions', 'responses', 'messages', 'Đường dẫn tùy chỉnh']
    page.select_option('[name=kind]', 'other')
    assert page.is_disabled('#fp-fetch')
    assert page.is_hidden('#fp-format')
    page.fill('#fp-endpoint', 'custom/generate')
    assert page.is_disabled('#fp-fetch')
    page.select_option('#fp-format', 'messages')
    page.evaluate('refresh()')
    assert page.input_value('#fp-endpoint') == 'custom/generate'
    assert page.input_value('#fp-format') == 'messages'
    for _ in range(2):
        page.click('#fingerprint-form [type=submit]')
        assert page.inner_text('#fp-error') == 'Kiểm tra đường dẫn.'
    assert page.evaluate('alerts') == []
    assert page.evaluate('calls.at(-1)[1].kind') == 'messages'
    assert page.evaluate('calls.at(-1)[1].endpoint') == 'custom/generate'
    page.fill('#fp-endpoint', 'chat/completions')
    assert page.is_hidden('#fp-format')
    page.click('#fp-fetch')
    assert page.evaluate('calls.at(-1)[1].kind') == 'chat'
    page.select_option('[name=kind]', 'chat')
    assert page.is_hidden('#fp-endpoint')
    assert not page.text_content('#fp-error')
    page.click('#fp-fetch')
    assert page.evaluate('calls.at(-1)[1].endpoint') == '/v1/chat/completions'
    page.click('#fp-router')
    assert page.input_value('[name=kind]') == 'auto'
    assert page.input_value('#fp-key') == ''


def test_endpoint_preview_matches_request_without_contacting_provider(tools_page):
    import fingerprint as fp

    page = tools_page
    page.evaluate("navigate('fingerprint')")
    page.select_option('[name=kind]', 'responses')
    assert '/v1/responses' in page.inner_text('#fp-preview')
    page.click('#fp-custom')
    for prefix, choice, manual, expected, kind in [
        ('', 'auto', '', '/v1/chat/completions', 'chat'),
        ('/v1/', 'messages', '', '/v1/messages', 'messages'),
        ('/proxy/v2/responses', 'messages', '', '/proxy/v2/messages', 'messages'),
        ('/proxy/v2', 'auto', '', '/proxy/v2/chat/completions', 'chat'),
        ('/custom/responses', 'auto', '', '/custom/responses', 'responses'),
        ('/proxy/v1', 'other', '/v1/messages/', '/proxy/v1/messages', 'messages'),
        ('/v1', 'other', 'chat/completions', '/v1/chat/completions', 'chat'),
        ('/v1', 'other', 'private/generate', '/v1/private/generate', 'responses'),
    ]:
        previous = page.evaluate('calls.length')
        base = 'https://api.example.org' + prefix
        page.fill('#fp-base', base)
        page.select_option('[name=kind]', choice)
        if manual:
            page.fill('#fp-endpoint', manual)
        if manual == 'private/generate':
            page.select_option('#fp-format', kind)
        else:
            assert page.is_hidden('#fp-format')
        page.fill('#fp-key', 'fixture')
        page.evaluate('refresh()')
        preview = page.inner_text('#fp-preview')
        assert 'https://api.example.org' + expected in preview
        assert ('Claude Code 2.3.4' if kind == 'messages' else 'Codex CLI 0.123.0') in preview
        assert 'fixture' not in preview and page.evaluate('calls.length') == previous
        page.click('#fp-fetch')
        body = page.evaluate('calls.at(-1)[1]')
        assert fp._custom_request_path(prefix, body['endpoint'].rstrip('/'), body['kind']) == expected
        assert fp.custom_kind('https://api.example.org' + expected, body['kind']) == kind
    for url in ['https://user:fixture@example.org/', 'https://example.org/?key=fixture', 'http://example.org/']:
        page.fill('#fp-base', url)
        assert 'fixture' not in page.text_content('#fp-preview')
        assert page.is_hidden('#fp-preview')


def test_custom_models_discard_old_results_and_allow_manual_id(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      window.fetch = (url, options) => url.endsWith('/custom/models') ?
        new Promise(resolve => window.reply = data => resolve({json: async () => data})) : base(url,options);
      navigate('fingerprint');
    }""")
    page.click('#fp-custom')
    page.fill('#fp-base', 'https://one.example/v1')
    page.fill('#fp-key', 'fixture')
    page.click('#fp-fetch')
    page.fill('#fp-base', 'https://two.example/v1')
    page.evaluate("reply({ok:true,models:[{id:'stale'}]})")
    page.click('#fp-filter')
    assert not page.locator('#fp-model [role=option]').count()
    page.fill('#fp-key', 'fixture')
    page.click('#fp-fetch')
    page.evaluate("refresh();reply({ok:false,error:'Không có danh sách.'})")
    assert 'Không có danh sách' in page.inner_text('#fp-list-status')
    page.fill('#fp-filter','manual/id')
    page.press('#fp-filter','Enter')
    assert page.input_value('[name=model]') == 'manual/id'
    assert page.is_enabled('#fingerprint-form [type=submit]')
    assert not any('/run' in url for url, _ in page.evaluate('calls'))
    page.evaluate("navigate('guard');refresh();navigate('fingerprint')")
    assert page.input_value('#fp-key') == ''


def test_model_search_is_keyboard_safe_and_searches_all_results(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      const models = Array.from({length:450}, (_,i)=>({
        node:'Việt Nam',full:'p/chat-'+i,upstream:'chat-'+i,provider:'x',kind:'chat'}));
      window.fetch = async (url, options) => url.endsWith('/models') ?
        {json:async()=>({ok:true,models})}:base(url, options);
      navigate('fingerprint');
    }""")
    page.fill('#fp-filter', 'viet 449')
    assert page.locator('#fp-model [role=option]').count() == 1
    page.press('#fp-filter', 'Enter')
    assert page.input_value('[name=model]') == 'p/chat-449'
    page.fill('#fp-filter', 'no-match')
    assert page.is_disabled('#fingerprint-form [type=submit]')
    assert 'Không tìm thấy' in page.inner_text('#fp-found')
    page.press('#fp-filter','Escape')
    assert page.input_value('[name=model]') == 'p/chat-449'
    assert not any('/run' in url for url,_ in page.evaluate('calls'))


@pytest.mark.parametrize('whole', [False, True])
def test_fingerprint_retries_only_on_explicit_action(tools_page, whole):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      const good = {state:'done',accepted:true,lang:'en',count:296,expected_count:296,ms:2010};
      const failed = {state:'failed',accepted:false,lang:'ja',count:0,expected_count:312,ms:210,
        can_retry:true,reported:'served-id',http:400,error:'{"error":{"message":"content-blocked (request id: abc)"}}'};
      const job = {id:'j',finished:1,state:'done',target:{model:'demo/test',upstream:'test',provider:'demo'},
        requests:3,kind:'chat',threshold:.75,can_retry:true,rounds:[{samples:[good, good, failed]}],
        flags:{rea:true, custom:true},verdict:{verdict:'unsure',top:[{name:'Demo'}],note:'very long note'}};
      window.fetch = async (url, options) => {
        const r=await base(url,options);
        if (url.endsWith('/job')) return {json:async()=>({ok:true,job})};
        if (url.endsWith('/retry')) return {json:async()=>({ok:false,error:'Đang bận'})};
        return r;
      };
      navigate('fingerprint');
    }""")
    page.wait_for_selector('#fp-result [data-retry]')
    assert '2/3 mẫu' in page.inner_text('#fp-stage')
    assert 'Demo' in page.inner_text('#fp-stage')
    assert 'Nội dung bị chặn' in page.inner_text('#fp-result')
    assert 'served-id' in page.inner_text('#fp-result')
    assert 'request id' not in page.inner_text('#fp-result')
    assert 'REA Allow' in page.inner_text('#fp-result')
    assert page.locator('#fp-result [data-retry]').count()==2
    assert page.get_attribute('[data-retry="sample"]','aria-describedby') == 'fp-fee'
    page.select_option('.fp-sample select', 'vi')
    page.evaluate("refresh()")
    assert page.input_value('.fp-sample select') == 'vi'
    assert '/api/fingerprint/retry' not in [url for url,_ in page.evaluate('calls')]
    page.click('[data-retry="round"]' if whole else '[data-retry="sample"]')
    expected = {'id':'j','round':'0'}
    if whole:
        expected.update(whole='1')
    else:
        expected.update(sample='2',language='vi')
    assert page.evaluate('calls.filter(([url])=>url.endsWith("/retry"))') == [['/api/fingerprint/retry',expected]]
    assert '2/3 mẫu' in page.inner_text('#fp-stage')
    assert page.input_value('.fp-sample select') == 'vi'


@pytest.mark.parametrize('supported, whole', [(False, False), (True, False), (True, True)])
def test_custom_retry_with_same_connection(tools_page, supported, whole):
    page = tools_page
    page.evaluate("""supported => {
      const base = window.fetch;
      const good = {state:'done',accepted:true,reported:'kimi',lang:'it',count:305,expected_count:305};
      const failed = {state:'failed',accepted:false,lang:'ja',error:'{"error":{"message":"queue full","code":"LX-503-QUEUE"}}',http:503,
                      count:0,expected_count:324,can_retry:supported};
      const job = {id:'original',mode:'custom',state:'done',finished:1,kind:'chat',target:{model:'kimi'},
        can_retry:supported,rounds:[{samples:[good, failed, good]}],verdict:{verdict:'unsure'}};
      window.fetch = async (url,options) => {
        const r = await base(url,options);
        if (url.endsWith('/job')) return {json:async()=>({ok:true,job})};
        if (url.endsWith('/retry')) return {json:async()=>({ok:true,job:{...job,id:'second',
          can_retry:true,rounds:[{samples:[good,good,good]}]}})};
        return r;
      };
      navigate('fingerprint');
    }""", supported)
    page.wait_for_selector('.fp-sample')
    assert page.get_attribute('#fp-custom','aria-pressed') == 'true'
    assert page.locator('[data-retry=round]').count() == int(supported)
    assert page.locator('.fp-sample').count() == 3
    button = page.locator('.fp-sample').nth(1).get_by_role('button', name='Thử lại mẫu 2')
    if not supported:
        assert button.is_disabled()
        assert 'chưa hỗ trợ' in page.inner_text('#fp-result')
        return
    page.click('#fp-router')
    page.click('#fp-custom')
    assert page.locator('.fp-sample').count() == 3
    if whole:
        button = page.get_by_role('button', name='Chạy lại vòng 1, 3 yêu cầu')
    page.click('.fp-sample summary')
    assert 'LX-503-QUEUE' in page.inner_text('.fp-sample details')
    assert 'queue full' in page.inner_text('.fp-sample details')
    assert '{"error"' not in page.inner_text('.fp-sample details')
    page.select_option('.fp-retry-actions select','vi')
    page.click('#fp-router')
    page.click('#fp-custom')
    assert page.input_value('.fp-retry-actions select') == 'vi'
    assert page.is_visible('details[open] p')
    button.click()
    assert page.evaluate("document.activeElement.id") == 'fp-base'
    page.fill('#fp-base','https://provider.example/v1')
    page.fill('#fp-key','fixture')
    page.evaluate('refresh()')
    assert page.is_visible('details[open] p')
    button.click()
    requests = page.evaluate("calls.filter(([url]) => url.endsWith('/retry') || url.endsWith('/run'))")
    action = {'whole':'1'} if whole else {'sample':'1','language':'vi'}
    assert requests == [['/api/fingerprint/retry', dict(id='original', mode='custom', round='0', **action,
        base_url='https://provider.example/v1', api_key='fixture', endpoint='/v1/chat/completions', kind='chat')]]
    assert not page.locator('[data-retry=sample]').count()
    assert page.locator('[data-retry=round]').count() == 1
    assert page.locator('.fp-sample').count() == 3


def test_retry_preserves_result_across_refresh_and_stops_duplicate_submit(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      const job = {id:'j',finished:1,state:'done',target:{model:'demo/test'},can_retry:true,
        rounds:[{samples:[{state:'failed',lang:'ja',can_retry:true}]}],verdict:{verdict:'unsure'}};
      window.fetch = async (url, options) => {
        const r=await base(url,options);
        if (url.endsWith('/job')) return {json:async()=>({ok:true,job})};
        if (url.endsWith('/retry')) return {json:()=>new Promise(resolve=>window.reply=resolve)};
        return r;
      };
      navigate('fingerprint');
    }""")
    page.select_option('.fp-sample select', 'vi')
    page.click('[data-retry="sample"]')
    assert page.is_disabled('[data-retry="round"]')
    page.evaluate("refresh();reply({ok:false,error:'Đang bận'})")
    assert page.is_enabled('[data-retry="sample"]')
    assert page.input_value('.fp-sample select') == 'vi'


def test_settings_and_guard_survive_dom_swap(tools_page):
    page = tools_page
    page.evaluate("navigate('settings');refresh()")
    page.check('#ua-auto')
    page.click('#ua-refresh')
    assert page.inner_text('#ua-codex') == 'new'
    page.evaluate("navigate('guard')")
    page.fill('[name=models]', 'demo-*')
    assert page.get_attribute('#model-guard-form', 'data-dirty') == '1'
    page.click('#model-guard-form [type=submit]')
    auto, refresh, guard = page.evaluate('calls')
    assert auto == ['/api/ua-versions/auto', {'auto':'1'}]
    assert refresh[0] == '/api/ua-versions/refresh'
    assert guard[0] == '/settings/model-guard' and guard[1]['models'] == 'demo-*'
    assert page.get_attribute('#model-guard-form', 'data-dirty') is None


def test_fingerprint_block_and_unblock_sync_guard(tools_page):
    page = tools_page
    page.evaluate('''() => {
      const base = window.fetch;
      let blocked = false;
      window.confirm = () => true;
      window.fetch = async (url, options) => {
        const response = await base(url, options);
        const item = {key:'demo/test', model:'test', provider:'demo'};
        if (url === '/api/fingerprint/job') return {json: async () => ({ok:true, job:{
          id:1, finished:1, rounds:[], verdict:{verdict:'fake'},
          target:{model:'demo/test', upstream:'test', provider:'demo'}
        }})};
        if (url === '/api/model-guard') return {json: async () => ({ok:true, config:{
          models:['test'], rules:blocked ? {'demo/test':{blocked:['*']}} : {}
        }})};
        if (url.endsWith('/block') || url.endsWith('/unblock')) {
          blocked = url.endsWith('/block');
          return {json: async () => ({ok:true,key:item.key,blocked:blocked ? [item] : []})};
        }
        return response;
      };
      navigate('fingerprint');
    }''')
    page.click('#fp-result button')
    assert 'demo/test' in page.input_value('[name=rules]')
    assert page.input_value('[name=models]') == 'test'
    page.evaluate("navigate('guard')")
    page.click('#guard-blocked [data-unblock]')
    assert page.input_value('[name=rules]') == ''
    assert page.inner_text('#fp-blocked') == ''
    assert '/api/fingerprint/run' not in [url for url, _ in page.evaluate('calls')]


@pytest.mark.parametrize('mode,rules,model,expected', [
    ('off', {}, 'test', 'đang tắt'),
    ('monitor', {}, 'test', 'chỉ ghi nhật ký'),
    ('balanced', {}, 'test', 'Cân bằng'),
    ('strict', {}, 'test', 'Nghiêm ngặt'),
    ('off', {'demo/test': {'mode':'strict'}}, 'test', 'đang tắt'),
    ('balanced', {'demo': {'mode':'monitor'}}, 'test', 'Cân bằng'),
    ('balanced', {'demo/test': {'mode':'off'}, 'demo': {'mode':'strict'}}, 'test', 'đang tắt'),
    ('strict', {}, 'auto', 'chỉ ghi nhật ký'),
    ('monitor', {'demo/auto': {'mode':'strict'}}, 'auto', 'Nghiêm ngặt'),
])
def test_fingerprint_block_copy_matches_effective_guard_mode(tools_page, mode, rules, model, expected):
    page = tools_page
    page.evaluate("""([mode,rules,model]) => {
      const base = window.fetch;
      window.notices = [];
      window.toast = message => notices.push(message);
      window.confirm = message => {window.confirmation = message; return true};
      const item = {key:'demo/'+model,provider:'demo',model};
      const config = {mode,rules,models:[]};
      window.fetch = async (url, options) => {
        const response = await base(url, options);
        if (url.endsWith('/job')) return {json:async()=>({ok:true,job:{id:'copy',mode:'router',
          finished:1,target:{model,upstream:model},rounds:[],verdict:{verdict:'fake'}}})};
        if (url === '/api/model-guard') return {json:async()=>({ok:true,config})};
        if (url.endsWith('/block')) {
          config.rules = {...rules, [item.key]:{...rules[item.key],blocked:['*']}};
          return {json:async()=>({ok:true,key:item.key,blocked:[item]})};
        }
        return response;
      };
      navigate('fingerprint');
    }""", [mode, rules, model])
    page.fill('.fp-provider', 'demo')
    page.get_by_role('button', name='Chặn cặp này trong Model Guard').click()
    page.wait_for_function('window.confirmation && notices.length > 0')
    assert expected in page.evaluate('confirmation')
    assert expected in page.inner_text('#fp-blocked')
    assert expected in page.inner_text('#guard-blocked')
    assert expected in page.evaluate('notices.join(" ")')
    if expected in ('Cân bằng', 'Nghiêm ngặt'):
        assert 'Trong phạm vi kiểm tra' in page.evaluate('confirmation')
        assert ('kể cả ID khớp' if expected == 'Cân bằng' else 'cả phản hồi có ID lẫn thiếu ID') in page.evaluate('confirmation')
    assert not page.evaluate("calls.some(([url]) => url === '/settings/model-guard')")


def test_saving_guard_updates_fingerprint_block_status_immediately(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      window.fetch = async (url, options) => {
        if (url !== '/settings/model-guard') return base(url, options);
        const mode = new URLSearchParams(options.body).get('mode');
        return {json:async()=>({ok:true,blocked:[{key:'demo/test',provider:'demo',model:'test',mode}]})};
      };
      navigate('guard');
    }""")
    for mode, expected in [('off', 'đang tắt'), ('strict', 'Nghiêm ngặt')]:
        page.select_option('#model-guard-form [name=mode]', mode)
        page.click('#model-guard-form [type=submit]')
        page.wait_for_selector('#model-guard-form:not([data-dirty])')
        assert expected in page.inner_text('#guard-blocked')
        assert expected in page.inner_text('#fp-blocked')


@pytest.mark.parametrize('readable', [False, True])
def test_fingerprint_block_needs_saved_guard_mode_and_confirmation(tools_page, readable):
    page = tools_page
    page.evaluate("""readable => {
      const base = window.fetch;
      window.notices = [];
      window.toast = message => notices.push(message);
      window.confirm = () => false;
      window.fetch = async (url, options) => {
        const response = await base(url, options);
        if (url.endsWith('/job')) return {json:async()=>({ok:true,job:{id:'copy',mode:'router',
          finished:1,target:{model:'demo/test',upstream:'test',provider:'demo'},rounds:[],verdict:{verdict:'fake'}}})};
        if (url === '/api/model-guard') {
          if (!readable) throw Error('offline');
          return {json:async()=>({ok:true,config:{mode:'off',models:[],rules:{}}})};
        }
        return response;
      };
      navigate('fingerprint');
    }""", readable)
    button = page.get_by_role('button', name='Chặn cặp này trong Model Guard')
    button.click()
    assert button.is_enabled()
    assert not page.evaluate("calls.some(([url]) => url.endsWith('/block'))")
    if not readable:
        assert 'Chưa chặn' in page.evaluate('notices.join(" ")')


def test_fingerprint_open_errors_survive_progress_completion_and_refresh(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch, timeout = window.setTimeout;
      window.setTimeout = (fn, ms, ...args) => {
        if (ms !== 1000) return timeout(fn, ms, ...args);
        window.tick = fn;
        return 1;
      };
      const failed = {state:'failed',http:503,lang:'fr',error:'service busy',count:0,expected_count:314};
      const current = {state:'sending',count:0,expected_count:311};
      window.liveJob = {id:'first',mode:'custom',finished:null,state:'sampling',requests:2,
        target:{model:'test'},rounds:[{samples:[failed,{...failed,lang:'ja'},current]}]};
      window.fetch = async (url, options) => url.startsWith('/api/fingerprint/job')
        ? {json:async()=>({ok:true,job:structuredClone(liveJob)})} : base(url, options);
      navigate('fingerprint');
    }""")
    errors = page.locator('.fp-sample details')
    errors.first.locator('summary').click()
    errors.last.locator('summary').press('Enter')
    page.evaluate("window.focused = document.activeElement; liveJob.rounds[0].samples[2].count=88; tick()")
    page.wait_for_selector('text=88/311')
    assert page.locator('.fp-sample details[open]').count() == 2
    assert page.evaluate('focused === document.activeElement && focused.isConnected')
    assert page.get_attribute('#fp-custom', 'aria-pressed') == 'true'
    assert page.input_value('#fp-filter') == 'test'
    assert 'Chi tiết' not in page.inner_text('.fp-table thead')
    assert '2 lỗi' in page.inner_text('#fp-stage')
    errors.last.locator('summary').press('Space')
    page.evaluate("tick()")
    assert errors.first.evaluate('e=>e.open') and not errors.last.evaluate('e=>e.open')
    page.evaluate("""() => {
      Object.assign(liveJob, {finished:1,state:'done',requests:3,verdict:{verdict:'unsure',top:[{name:'test'}]}});
      Object.assign(liveJob.rounds[0].samples[2],{state:'done',count:311});
      tick();
    }""")
    page.wait_for_selector('.fp-verdict')
    assert errors.first.evaluate('e=>e.open')
    assert page.evaluate('focused === document.activeElement')
    page.click('.fp-verdict summary')
    page.evaluate("refresh()")
    assert page.locator('#fp-result details[open]').count() == 2
    assert not errors.last.evaluate('e=>e.open')
    page.click('#fp-router')
    assert not page.locator('#fp-result details[open]:visible').count()


@pytest.mark.parametrize('action', ['run', 'retry'])
@pytest.mark.parametrize('recovered', [True, False])
def test_fingerprint_recovers_lost_reply_without_another_post(tools_page, action, recovered):
    page = tools_page
    page.evaluate("""([action,recovered]) => {
      const base = window.fetch;
      let last = {id:'first', mode:'router', finished:1, state:'done', target:{model:'demo/test'},
        rounds:[{samples:[{state:'failed', lang:'ja', can_retry:true}]}],can_retry:true,verdict:{verdict:'unsure'}};
      window.fetch = async (url, options) => {
        const response = await base(url,options);
        if (url.endsWith('/job')) {
          if (!recovered && last.id === 'recovered') throw Error('offline');
          return {json:async()=>({ok:true,job:last})};
        }
        if (url.endsWith('/'+action)) {
          last = {...last,id:'recovered',state:'sampling',finished:null,can_retry:false,verdict:{}};
          throw Error('lost response');
        }
        return response;
      };
      navigate('fingerprint');
    }""", [action,recovered])
    if action == 'run':
        page.click('#fp-filter')
        page.locator('#fp-model [role=option]').click()
        page.click('#fingerprint-form [type=submit]')
    else:
        page.click('[data-retry=sample]')
    if recovered:
        assert page.is_visible('#fp-stop')
        assert page.get_attribute('#fp-result', 'data-job') == 'recovered'
    else:
        page.evaluate('refresh()')
        assert page.is_disabled('[data-retry=sample]')
        assert page.is_disabled('#fingerprint-form [type=submit]')
        assert 'Chưa xác nhận' in page.inner_text('#fp-progress-note')
    assert page.evaluate("calls.filter(([url]) => /\\/(run|retry)$/.test(url)).length") == 1


def test_fingerprint_stop_feedback_and_network_recovery(tools_page):
    page = tools_page
    page.evaluate("""() => {
      const base = window.fetch;
      const job = {id:'pending',state:'sampling',target:{model:'test'},rounds:[]};
      window.fetch = async (url, options) => {
        const res = await base(url,options);
        if (url.endsWith('/job')) return {json:async()=>({ok:true,job})};
        if (url.includes('/job?')) {
          if (!window.online) throw Error('offline');
          return {json:async()=>({ok:true,job:{...job,state:'done',finished:1,verdict:{verdict:'cancelled'}}})};
        }
        if (url.endsWith('/stop')) return {json:()=>new Promise(resolve=>window.done=resolve)};
        return res;
      };
      navigate('fingerprint');
    }""")
    page.click('#fp-stop')
    assert page.is_disabled('#fp-stop')
    page.evaluate("done({ok:false,error:'Không dừng được'})")
    assert 'Không dừng được' in page.inner_text('#fp-error')
    assert page.is_enabled('#fp-stop')
    page.wait_for_selector('#fp-progress-note:not(:empty)')
    page.evaluate("window.online = true")
    page.wait_for_selector('#fp-stage[data-state=cancelled]')
    assert not page.inner_text('#fp-progress-note')
    assert page.is_hidden('#fp-stop')


def test_run_only_on_explicit_submit_then_stop(tools_page):
    page = tools_page
    page.evaluate('''() => {
      const base = window.fetch;
      window.fetch = async (url, options) => {
        const response = await base(url, options);
        if (url === '/api/fingerprint/run') return {json: async () => ({ok:true, job:{
          id:2, finished:null, state:'sampling', rounds:[{samples:[{state:'done'}, {state:'sending'}, {state:'waiting'}]}],
          target:{model:'demo/test', upstream:'test', provider:'demo'}
        }})};
        return response;
      };
      navigate('fingerprint');
    }''')
    page.click('#fp-filter')
    page.locator('#fp-model [role=option]').click()
    page.select_option('[name=rounds]', '2')
    assert '6 yêu cầu' in page.inner_text('#fp-count')
    page.press('#fp-filter', 'Enter')
    page.press('[name=threshold]', 'Enter')
    assert '/api/fingerprint/run' not in [url for url, _ in page.evaluate('calls')]
    page.click('#fingerprint-form [type=submit]')
    assert page.is_disabled('#fingerprint-form [type=submit]')
    assert '1/3 mẫu' in page.inner_text('#fp-stage')
    assert '%' not in page.inner_text('#fp-score')
    page.click('#fp-stop')
    run, stop = page.evaluate('calls.slice(-2)')
    assert run[0] == '/api/fingerprint/run' and run[1]['rounds'] == '2'
    assert run[1]['provider'] == 'demo' and run[1]['model'] == 'demo/test'
    assert stop == ['/api/fingerprint/stop', {'id':'2'}]


@pytest.mark.parametrize('verdict, score, expected', [
    ('real', .96, 'Khớp mô hình đã chọn'), ('fake', .96, 'Khớp mô hình khác'),
    ('unsure', .62, 'Chưa đủ tin cậy'), ('unsure', None, 'Chưa đủ tin cậy'),
    ('unlisted', .96, 'Chưa có mẫu đối chiếu'),
    ('blocked', None, 'Model Guard đã chặn'),
])
def test_fingerprint_display_names_the_scored_model(tools_page, verdict, score, expected):
    page = tools_page
    page.evaluate('''([verdict, percent]) => {
      const base = window.fetch;
      const name = verdict === 'real' ? 'A' : 'B';
      const job = {id:3, finished:1, state:'done', threshold:.75, rounds:[{samples:[]}],
        target:{model:'demo/A', upstream:'A'}, guard:{},
        verdict:{verdict, percent, source:verdict === 'blocked' ? 'guard' : '', top:percent === null ? [] : [{name, p:percent}],
          named:verdict === 'fake' ? {name:'A',p:.02} : null}};
      window.fetch = async (url, options) => url === '/api/fingerprint/job'
        ? {json: async () => ({ok:true, job})} : base(url, options);
      navigate('fingerprint');
    }''', [verdict, score])
    page.wait_for_function("v => document.querySelector('#fp-stage')?.dataset.state === v", arg=verdict)
    assert expected in page.inner_text('#fp-stage')
    assert ('%' in page.inner_text('#fp-score')) == (score is not None)
    if verdict == 'fake':
        assert '96%' in page.inner_text('#fp-score') and 'B' in page.inner_text('#fp-match')
        assert '2%' in page.inner_text('#fp-stage')
    if verdict == 'blocked':
        assert not page.locator('#fp-result button').count()


@pytest.mark.parametrize('mode', ['router', 'custom'])
@pytest.mark.parametrize('suffix', ['-uncensored', ':Uncensored:free'])
def test_unlisted_variant_labels_the_nearest_reference(tools_page, mode, suffix):
    page = tools_page
    page.add_style_tag(path=str(Path(__file__).parents[1] / 'templates/styles/tools.css'))
    page.evaluate("""([mode, suffix]) => {
      const original = window.fetch;
      const job = {mode, id:7, finished:1, state:'done', rounds:[{samples:[]}],
        target:{model:'deepseek-4.1-flash-1214' + suffix},
        verdict:{verdict:'unlisted', percent:.9966, top:[{name:'deepseek-v4.1-flash-1214', p:.9966}]}};
      window.fetch = (url, opts) => url.endsWith('/job') ?
        Promise.resolve({json:async()=>({ok:true,job})}) : original(url, opts);
      navigate('fingerprint');
    }""", [mode, suffix])
    page.wait_for_selector('#fp-stage[data-state=unlisted]')
    page.evaluate('refresh()')
    assert page.inner_text('#fp-state') == 'Chưa thể xác minh biến thể'
    assert page.inner_text('#fp-match') == 'deepseek-v4.1-flash-1214'
    assert page.inner_text('#fp-score') == 'Gần nhất · 99,66%'
    assert 'uncensored' in page.inner_text('#fp-context')
    page.click('.fp-verdict summary')
    assert page.evaluate("""() => {
      const css = s => getComputedStyle(document.querySelector(s));
      return css('#fp-state').color === css('.fp-verdict meter').accentColor &&
             css('#fp-arc').strokeDasharray.includes(',');
    }""")


def test_fingerprint_portrait_survives_compact_and_refresh(tools_page):
    page = tools_page
    page.evaluate('''() => {
      const home = document.createElement('div');
      home.id = 'home';
      home.dataset.deviceScript = 'data:text/javascript,void 0';
      document.body.appendChild(home);
      window.createFingerprintBot = () => {
        const canvas = document.createElement('canvas');
        canvas.style.display = 'block';
        canvas.dataset.id = String(window.count = (window.count || 0) + 1);
        return {canvas, pose() {}};
      };
      navigate('fingerprint');
      document.dispatchEvent(new Event('dashboard:layout'));
    }''')
    page.wait_for_selector('#fp-bot canvas')
    page.evaluate("document.documentElement.classList.add('compact');document.dispatchEvent(new Event('dashboard:layout'))")
    assert page.locator('#fp-bot canvas').is_hidden()
    page.evaluate("document.documentElement.classList.remove('compact');refresh()")
    assert page.get_attribute('#fp-bot canvas', 'data-id') == '1'
