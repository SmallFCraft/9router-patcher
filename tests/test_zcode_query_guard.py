"""ZCode background memory extraction must be rejected before any provider call."""
import json

from test_catalog_05123 import catalog, run_js


def test_zcode_memory_extract_blocked_by_query_source(catalog, tmp_path):
    patch = catalog["zcode-memory-extract-block"]
    head = "async function F(a,b=null){"
    rest = "let c;try{c=await a.json()}"
    assert patch.find.startswith(head) and patch.replace.startswith(head)
    guard = patch.replace[len(head):patch.replace.index(rest)]
    assert patch.find.endswith(
        rest + 'catch{return w.warn("CHAT","Invalid JSON body"),(0,n.yj)(t.gx.BAD_REQUEST,"Invalid JSON body")}'
    )
    run_js(tmp_path, "const guard=" + json.dumps(guard) + r""";
const run=(headers,env)=>{
  delete process.env['9R_BLOCK_ZCODE_QUERY_SOURCES'];
  if(env!==undefined)process.env['9R_BLOCK_ZCODE_QUERY_SOURCES']=env;
  const n={yj:(status,message)=>({status,message})},t={gx:{BAD_REQUEST:400}};
  const result=(new Function('a','n','t','process',guard))({headers:new Headers(headers)},n,t,process);
  return result??null;
};
const blocked={status:400,message:'Blocked query source: project_memory_extract'};
assert.deepEqual(run({'x-zcode-query-source':'project_memory_extract'}),blocked);
assert.deepEqual(run({'X-Zcode-Query-Source':'project_memory_extract'}),blocked);
assert.equal(run({'x-zcode-query-source':'main_turn'}),null);
assert.equal(run({}),null);
for(const off of ['','off','OFF','0','false','no'])
  assert.equal(run({'x-zcode-query-source':'project_memory_extract'},off),null);
assert.deepEqual(run({'x-zcode-query-source':'project_memory_extract'},'foo, project_memory_extract'),blocked);
assert.equal(run({'x-zcode-query-source':'project_memory_extract'},'main_turn'),null);
""")
