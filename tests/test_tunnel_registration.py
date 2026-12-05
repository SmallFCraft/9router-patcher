"""Offline tests for tunnel registration status handling."""
from test_catalog_05123 import catalog, run_js


def test_tunnel_registration_surfaces_non_success_status(catalog, tmp_path):
    patch = catalog["tunnel-registration-status"]
    run_js(tmp_path, r'''
const V='http://127.0.0.1:20128',requests=[];let status=204;
globalThis.fetch=async(url,options)=>{requests.push({url,options});return{ok:status>=200&&status<300,status}};
''' + patch.replace + r''';
(async()=>{
  await ab('fixture-id','https://tunnel.invalid');
  assert.equal(requests.length,1);assert.equal(requests[0].options.method,'POST');
  assert.deepEqual(JSON.parse(requests[0].options.body),{shortId:'fixture-id',tunnelUrl:'https://tunnel.invalid'});
  status=503;
  await assert.rejects(ab('fixture-id','https://tunnel.invalid'),/Tunnel registration HTTP 503/);
  assert.equal(requests.length,2);
})().catch(error=>{console.error(error);process.exitCode=1});
''')


def test_tunnel_url_change_handles_registration_failure(catalog, tmp_path):
    notify = catalog["tunnel-url-change-error"].replace
    run_js(tmp_path, r'''
const V='https://registry.invalid',unhandled=[],errors=[],saved=[];let status=503;
process.on('unhandledRejection',error=>unhandled.push(error));
console.error=(...args)=>errors.push(args.join(' '));
globalThis.fetch=async()=>({ok:status===204,status});
''' + catalog["tunnel-registration-status"].replace + r''';
let h='old',i='https://new.tunnel.invalid';
const b=async url=>{await ab('fixture-id',url);saved.push(url)};
function notify(){''' + notify + r'''}
(async()=>{
  notify();await new Promise(resolve=>setTimeout(resolve,30));
  assert.deepEqual(unhandled,[],'URL-change callback must consume registration rejection');
  assert.deepEqual(saved,[],'failed registration must not update persisted URL');
  assert.equal(errors.length,1);assert.match(errors[0],/HTTP 503/);
  status=204;i='https://next.tunnel.invalid';notify();
  await new Promise(resolve=>setTimeout(resolve,30));
  assert.deepEqual(saved,[i]);assert.equal(errors.length,1);
})().catch(error=>{process.stderr.write(String(error.stack));process.exitCode=1});
''')
