"""Strip embedded NUL characters from tool output before serializing a request.

A binary file read can put U+0000 into role=tool messages. Some providers reject
that body with HTTP 400. Clean requests keep their original references.

strip-nul-from-request-body: in the base transport's execute (module 74957, 8553.js and its
6492.js copy), strip U+0000 from every string in the body right before JSON.stringify; clean
bodies keep their references; 9R_STRIP_NUL=0/false/no/off turns it off.
"""
import json

import engine
from test_reasoning_scope import _run_node


def test_strip_nul_removes_u0000_from_wire_body_and_keeps_clean_bodies():
    patches = {p.id: p for p in engine.load_patches(engine.PATCHES_FILE)}
    assert "strip-nul-from-request-body" in patches
    patch = patches["strip-nul-from-request-body"]
    chunk_dir = engine.build_dir() / "server" / "chunks"
    sites = [f.name for f in sorted(chunk_dir.glob("*.js"))
             if patch.find in f.read_text(encoding="utf-8")
             or patch.replace in f.read_text(encoding="utf-8")]
    assert sites == ["6492.js", "8553.js"], sites
    script = r"""
'use strict';
const assert = require('node:assert/strict');
const FIND = __FIND__, REPLACE = __REPLACE__;
const src = 'function body(u){' + FIND + 'return c}';
assert.equal(src.split(FIND).length - 1, 1);
const fn = new Function('return (' + src.replace(FIND, REPLACE) + ')')();
const u = {model: 'm', messages: [{role: 'tool', content: 'a\u0000b', list: ['x\u0000', {deep: '\u0000\u0000'}]}], n: 5, ok: true};
const snap = JSON.stringify(u);
const raw = fn(u);
assert.equal(JSON.stringify(u), snap, 'input body must not be mutated');
assert.notEqual(raw, snap, 'wire JSON must differ from the NUL-carrying body');
assert.ok(!raw.includes('\\u0000'), 'wire JSON still carries a NUL escape');
const parsed = JSON.parse(raw);
assert.equal(parsed.messages[0].content, 'ab');
assert.equal(parsed.messages[0].list[0], 'x');
assert.equal(parsed.messages[0].list[1].deep, '');
assert.equal(parsed.n, 5);
assert.equal(parsed.ok, true);
const clean = {messages: [{role: 'user', content: 'hi'}]};
assert.equal(fn(clean), JSON.stringify(clean));
const lit = {t: '\\u0000'};
assert.equal(fn(lit), JSON.stringify(lit), 'literal backslash text must survive');
process.env['9R_STRIP_NUL'] = '0';
assert.equal(fn({t: 'a\u0000b'}), JSON.stringify({t: 'a\u0000b'}), 'kill switch off');
delete process.env['9R_STRIP_NUL'];
assert.equal(fn({t: 'a\u0000b'}), JSON.stringify({t: 'ab'}));
console.log('STRIP-NUL-OK');
""".replace("__FIND__", json.dumps(patch.find)).replace("__REPLACE__", json.dumps(patch.replace))
    _run_node(script, "STRIP-NUL-OK")
