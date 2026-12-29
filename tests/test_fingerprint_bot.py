"""Drive the FP scene with real Three.js geometry and a deterministic frame clock."""
from pathlib import Path
import subprocess

import pytest

import app_paths


def test_fingerprint_bot_motion():
    dashboard = Path(__file__).parents[1] / "tools/dashboard"
    node = app_paths.which_on_path("node")
    if not node or not (dashboard / "node_modules/three").is_dir():
        pytest.skip("dashboard build tools unavailable")
    subprocess.run([node, "--input-type=module", "-e", """
        import assert from 'node:assert/strict';
        import { readFileSync } from 'node:fs';
        import * as three from 'three';
        import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
        const canvas = {isConnected:true, getClientRects:()=>[{}],
            getBoundingClientRect:()=>({left:400,top:200,width:200,height:200})};
        const reduced = new EventTarget(), frames = new Map();
        let tick=0, id=0, observer, head;
        Object.assign(globalThis, {
            window:globalThis, document:new EventTarget(), matchMedia:()=>reduced,
            performance:{now:()=>tick}, requestAnimationFrame:fn=>{frames.set(++id,fn);return id},
            cancelAnimationFrame:key=>frames.delete(key),
            IntersectionObserver:class {constructor(fn){observer=fn} observe(){}}
        });
        function advance(n=40) {
            for(let i=0;i<n;i++) {
                tick+=40;
                const callbacks=[...frames.values()]; frames.clear();
                callbacks.forEach(fn=>fn(tick));
                assert(frames.size<=1);
            }
        }
        class WebGLRenderer {
            domElement=canvas;
            setSize(){}
            render(scene){head=scene.children.find(obj=>obj.isGroup)}
        }
        const src=readFileSync('fingerprint.js','utf8').replace(/^import .*$/gm,'');
        new Function('T','RoundedBoxGeometry',src)({...three,WebGLRenderer},RoundedBoxGeometry);
        const bot=createFingerprintBot();
        bot.pose('idle');
        observer?.([{isIntersecting:true}]);
        for(const state of ['idle','real','fake','unsure','failed']){
            bot.pose(state);
            advance();
            for(const side of [-1,1]){
                document.dispatchEvent(Object.assign(new Event('pointermove'),
                    {clientX:500+400*side, clientY:300+200*side, pointerType:'mouse'}));
                advance();
                assert(head.rotation.y*side>0 && head.rotation.x*side>0,state);
                assert.equal(frames.size,0);
            }
        }
        const eyes = head.children.filter(m=>m.material?.isMeshBasicMaterial);
        const colors = new Set();
        for (const state of ['real','fake','unsure','unlisted','blocked','failed']) {
            bot.pose(state); advance();
            colors.add(eyes[0].material.color.getHex());
        }
        assert.equal(colors.size,6);
        bot.pose('unlisted'); advance(6);
        const tilt = head.rotation.z;
        advance(13);
        assert.notEqual(head.rotation.z,tilt);
        advance();
        const question = head.parent.children.find(m=>m.geometry?.type==='TubeGeometry');
        assert(question?.visible);
        assert.equal(frames.size,0);
        bot.pose('sampling'); advance();
        assert(!question.visible);
        const before=head.rotation.y;
        bot.pose('sampling'); advance(12);
        assert.notEqual(head.rotation.y,before);
        observer([{isIntersecting:false}]); advance(); assert.equal(frames.size,0);
        observer([{isIntersecting:true}]); advance(); assert.equal(frames.size,1);
        document.dispatchEvent(Object.assign(new Event('pointermove'),
            {clientX:100, clientY:100, pointerType:'mouse'}));
        advance();
        bot.pose('idle'); advance(10);
        const blink=eyes[0].scale.y;
        advance();
        assert(head.rotation.y<0 && head.rotation.x<0, 'follow latest pointer after sampling');
        assert(blink<.5 && eyes[0].scale.y===1, 'blink once on entering idle');
        assert.equal(frames.size,0);
        bot.pose('sampling'); advance();
        reduced.matches=true; reduced.dispatchEvent(new Event('change')); advance();
        assert.equal(frames.size,0);
        bot.pose('idle'); advance(1);
        const open = eyes[0].scale.y;
        bot.pose('blocked'); advance(1); assert(eyes[0].scale.y>open);
        bot.pose('unsure'); advance(1); assert(eyes[0].position.y!==eyes[2].position.y);
        bot.pose('unlisted'); advance(1); assert(question.visible); assert.equal(frames.size,0);
        bot.pose('real'); advance(); assert.equal(frames.size,0);
    """], cwd=dashboard, check=True)
