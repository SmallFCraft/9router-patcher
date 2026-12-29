/*!
The MIT License

Copyright © 2010-2026 three.js authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
*/
import {addBoard} from './pcb-art.js';
import './fingerprint.js';
import * as T from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';

window.mountDevice = function mountDevice(host) {
  let renderer;
  try {
    renderer = new T.WebGLRenderer({alpha:true, antialias:true});
  } catch {
    return null;
  }
  const canvas = renderer.domElement;
  canvas.tabIndex = 0;
  canvas.setAttribute('role', 'img');
  canvas.setAttribute('aria-label', '9router 3D. Kéo hoặc dùng phím mũi tên để xoay. Nhấp đúp hoặc nhấn Home để đặt lại.');
  canvas.style.touchAction = 'pan-y';
  canvas.style.cursor = 'grab';
  host.append(canvas);
  const scene = new T.Scene();
  const parts = {lid:[], board:[], base:[]};
  let layer = 'base';
  const camera = new T.OrthographicCamera(-5,5,3,-3,.1,50);
  const light = (color, intensity, x,y,z) => {
    const lamp = new T.DirectionalLight(color, intensity);
    lamp.position.set(x,y,z);
    scene.add(lamp);
  };
  scene.add(new T.HemisphereLight(0xfff9f5,0xaab5cb,1.45));
  light(0xfff6ed,2.25,-5,8,4);
  light(0xeaf3ff,1.5,2,3,-7);
  light(0xffffff,.64,4,1,6);
  const graphite = new T.MeshStandardMaterial({color:0x252831,metalness:.32,roughness:.42});
  const orange = new T.MeshStandardMaterial({color:0xff500e,metalness:.14,roughness:.44});
  const black = new T.MeshStandardMaterial({color:0x101116,roughness:.62});
  const mesh = (geo,material,x,y,z) => {
    const m = new T.Mesh(geo,material);
    m.position.set(x,y,z);
    scene.add(m); parts[layer].push(m);
    return m;
  };
  const box = (x,y,z,w,h,d,r,material) => mesh(new RoundedBoxGeometry(w,h,d,5,r),material,x,y,z);
  const face = (x,y,z,w,h,paint,axis='front') => {
    const surface = document.createElement('canvas');
    surface.width = Math.round(w*200);
    surface.height = Math.round(h*200);
    paint(surface.getContext('2d'),surface.width,surface.height);
    const map = new T.CanvasTexture(surface);
    map.colorSpace = T.SRGBColorSpace;
    map.anisotropy = 8;
    const m = mesh(new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({map,transparent:true,depthWrite:false}),x,y,z);
    if (axis==='top') m.rotation.x = -Math.PI/2;
    if (axis==='right') m.rotation.y = Math.PI/2;
    if (axis==='left') m.rotation.y = -Math.PI/2;
    if (axis==='back') m.rotation.y = Math.PI;
    return m;
  };
  function rect(c,x,y,w,h,r,color) {
    c.fillStyle=color;
    c.beginPath(); c.roundRect(x,y,w,h,r); c.fill();
  }
  function grad(c,y,h,...colors) {
    const g=c.createLinearGradient(0,y,0,y+h);
    colors.forEach((color,i)=>g.addColorStop(i/(colors.length-1),color));
    return g;
  }
  face(0,-.83,0,9.4,6.8,(c,w,h)=>{
    for(const [blur,offset,alpha] of [[90,45,.25],[37,13,.36],[11,2,.45]]) {
      c.filter='blur('+blur+'px)';
      rect(c,w/2-605,h/2-345+offset,1210,690,62,'rgba(18,16,20,'+alpha+')');
    }
  },'top');
  for(const x of [-2.63,2.63]) for(const z of [-1.42,1.42]) box(x,-.74,z,.64,.18,.48,.085,black);
  box(0,-.48,0,6.32,.43,3.61,.19,graphite);
  box(0,-.276,0,6.27,.225,3.58,.1,black);
  box(0,-.177,0,6.3,.097,3.56,.046,graphite);
  const bronze = new T.MeshStandardMaterial({color:0xdba060,metalness:.54,roughness:.34});
  for(const x of [-2.80,2.80]) for(const z of [-1.47,1.47]) box(x,-.075,z,.17,.23,.17,.045,bronze);
  const start = scene.children.length;
  addBoard(scene);
  parts.board=scene.children.slice(start);
  layer='lid';
  box(0,.621,0,6.4,.308,3.7,.152,orange);
  for(const side of [-1,1]) box(side*3.105,.158,0,.19,.859,3.57,.084,orange);
  box(0,.15,-1.778,6.25,.825,.144,.065,orange);
  box(0,.50,1.698,6.283,.267,.28,.112,orange);
  layer='base';
  box(0,-.019,1.77,6.19,1.12,.257,.125,graphite);
  box(0,-.016,1.856,6.02,.971,.12,.059,black);
  const vent = (c,x,y,w,h) => {
    rect(c,x,y+3,w,h,8,'#ff994e');
    rect(c,x,y,w,h,8,grad(c,y,h,'#4b1d0d','#1e1511','#401708'));
  };
  layer="lid";
  face(0,.778,0,5.94,3.24,(c,w,h)=>{
    for(let i=0;i<25;i++) vent(c,80+i*25,49,12,103);
    c.font='bold 172px Arial'; c.textAlign='center'; c.letterSpacing='-9px';
    c.fillStyle='#fff9ef'; c.fillText('9router',w/2,h*.65);
    for(let i=0;i<3;i++) rect(c,w-133+i*29,h-68,16,16,8,'#98310e');
  },'top');
  for(const side of [-1,1]) {
    face(side*3.203,.25,0,3.2,.625,(c,w,h)=>{
      for(let i=0;i<20;i++) vent(c,48+i*28,10,14,105);
    },side===1?'right':'left');
  }
  face(0,.25,-1.853,5.8,.6,(c)=>{for(let i=0;i<38;i++) vent(c,51+i*28,10,14,100)},'back');
  layer="base";
  const jack = (c,x,y) => {
    rect(c,x-5,y-4,169,137,9,'#050608');
    rect(c,x,y,159,125,6,grad(c,y,125,'#e8e8e7','#747576','#484a4d','#9d9d9b'));
    rect(c,x+4,y+4,151,118,4,'#34373b');
    rect(c,x+8,y+7,143,110,3,grad(c,y,110,'#1b1d23','#050506','#16161b'));
    rect(c,x+19,y+12,121,84,1,'#050506');
    for(let i=0;i<8;i++) rect(c,x+32+i*13,y+21,6,26,1,grad(c,y+21,26,'#594125','#e6bd72','#714931'));
    for(const a of [8,101]) {
      rect(c,x+a,y+93,50,24,1,'#494b50');
      rect(c,x+a,y+93,50,4,1,'#797b80');
      rect(c,x+a+10,y+102,28,11,2,'#111319');
    }
  };
  face(0,-.016,1.919,5.95,.93,(c,w,h)=>{
    rect(c,0,0,w,h,11,grad(c,0,h,'#101115','#26282c','#111215'));
    c.fillStyle='#e7e7e3'; c.font='bold 21px monospace'; c.textAlign='center';
    for(let i=0;i<5;i++) {
      const x = 272 + i*178 + (i?28:0);
      c.fillStyle='#dfdfdf'; c.fillText(i||'WAN',x+80,29);
      jack(c,x,43);
    }
    for(let i=0;i<3;i++) {
      c.fillStyle='#c7c9cc'; c.fillText(['RTR','HRM','PAT'][i],60+i*74,140);
      rect(c,39+i*74,60,42,42,21,'#06070a');
    }
  });
  const lights=[];
  for(let i=0;i<3;i++) {
    const led=new T.MeshBasicMaterial({color:0x68ffbe});
    const x=-2.675+i*.37;
    box(x,.044,1.932,.131,.131,.075,.037,led);
    const halo=face(x,.044,1.976,.52,.52,(c,w,h)=>{
      const g=c.createRadialGradient(w/2,h/2,0,w/2,h/2,w/2);
      g.addColorStop(0,'#ffffff');g.addColorStop(.19,'#ffffffbc');g.addColorStop(1,'#ffffff00');c.fillStyle=g;c.fillRect(0,0,w,h);
    });
    lights.push({led,halo});
  }
  for (const panel of [...parts.lid,...parts.board]) panel.initialY=panel.position.y;
  const initial=.47;
  const preset={case:[0,0,.55,2.98,initial,0],layers:[4.04,.64,.63,4.60,initial,1.88],board:[9,.69,1.94,3.03,.16,.55]};
  let pose='case',cur=[...preset.case],drag,frame,flight,scale=1;
  let paused=false;
  const reduced=matchMedia('(prefers-reduced-motion: reduce)');
  const request=()=>{if(!paused&&!frame)frame=requestAnimationFrame(draw)};
  function draw(t){
    frame=0;
    if(paused)return;
    const w=host.clientWidth,h=host.clientHeight;
    if(!w||!h)return;
    if(flight){
      const f=Math.min(1,Math.max(0,(t-flight.start)/570));
      const ease=f*f*(3-2*f);
      cur=flight.prev.map((p,i)=>p+(flight.target[i]-p)*ease);
      if (f<1)request();else flight=null;
    }
    const [lift,rise,slope,fit,yaw,center]=cur;
    const density=Math.min(2.2,Math.max(1.5,window.devicePixelRatio*1.5));
    if(canvas.width!==Math.floor(w*density)||canvas.height!==Math.floor(h*density)){
      renderer.setPixelRatio(density);renderer.setSize(w,h);
    }
    const half=Math.max(fit,4.25*h/w)/scale;
    camera.top=half; camera.bottom=-half;
    camera.left=-half*w/h; camera.right=half*w/h;
    camera.updateProjectionMatrix();
    const sn=Math.sin(yaw),cs=Math.cos(yaw),ca=1/Math.hypot(slope,1),sa=slope*ca;
    camera.position.set(sn*10,center+slope*10,cs*10);camera.lookAt(0,center,0);
    for(const m of parts.lid){m.position.y=m.initialY+lift;m.visible=lift<7.5}
    for(const m of parts.board){m.position.y=m.initialY+rise;m.visible=lift>.01}
    renderer.render(scene,camera);
    const map=(x,y,z)=>[w/2+(x*cs-z*sn)*h/(2*half),h/2+((x*sn+z*cs)*sa-(y-center)*ca)*h/(2*half)];
    const coords=[[-1.73,.32,.47],[.75,.23,-1.11],[2.07,.25,.66]].map(([x,y,z])=>map(x,y+rise,z));
    const guides=[-1,1].map(side=>[map(2.69*side,lift-.20,1.34),map(2.69*side,.12+rise,1.34)]);
    host.dispatchEvent(new CustomEvent('9r:project',{bubbles:true,detail:{coords,guides,pose,scale,animating:!!flight,w,h}}));
  }
  function change(to,reset=false){
    pose=to;scale=1;
    const dest=[...preset[to]];
    if(!reset && to!=='board' && Math.abs(cur[4]-initial)<1.2)dest[4]=cur[4];
    dest[4]+=Math.round((cur[4]-dest[4])/(Math.PI*2))*Math.PI*2;
    if(reduced.matches){cur=dest;flight=null}
    else flight={start:performance.now(),prev:cur.slice(),target:dest};
    request();
  }
  const observer=new ResizeObserver(request);observer.observe(host);
  canvas.addEventListener('pointerdown',e=>{
    if(e.button!==0||!e.isPrimary||flight)return;
    drag={x:e.clientX,y:e.clientY,yaw:cur[4],pitch:cur[2],id:e.pointerId};canvas.setPointerCapture(e.pointerId);canvas.style.cursor='grabbing';
  });
  canvas.addEventListener('pointermove',e=>{
    if(drag?.id!==e.pointerId||flight)return;
    cur[4]=drag.yaw-(e.clientX-drag.x)*.011;
    if(e.pointerType==='mouse')cur[2]=Math.max(.32,Math.min(pose==='layers'?.82:3,drag.pitch+(e.clientY-drag.y)*.006));
    request();
  });
  canvas.addEventListener('lostpointercapture',()=>{drag=null;canvas.style.cursor='grab'});
  canvas.addEventListener('dblclick',()=>change(pose,true));
  canvas.addEventListener('keydown',e=>{
    if(e.key==='Home') change(pose,true);
    else if(e.key==='ArrowLeft'||e.key==='ArrowRight')cur[4]+=e.key==='ArrowLeft'?.18:-.18;
    else if(e.key==='ArrowUp'||e.key==='ArrowDown')cur[2]=Math.min(pose==='layers'?.82:3,Math.max(.32,cur[2]+(e.key==='ArrowUp'?.1:-.1)));
    else return;
    e.preventDefault();request();
  });
  function update(colors){
    lights.forEach(({led,halo},i)=>{led.color.set(colors[i]);halo.material.color.set(colors[i]);halo.visible=colors[i]!==0x484d58});request();
  }
  function pause(){paused=true;if(frame){cancelAnimationFrame(frame);frame=0}}
  function resume(){if(!paused)return;paused=false;request()}
  canvas.addEventListener('webglcontextlost',e=>{
    e.preventDefault();
    host.dispatchEvent(new CustomEvent('9r:device-unavailable',{bubbles:true}));
  },{once:true});
  function destroy(){
    pause();
    observer.disconnect();
    scene.traverse(item=>{
      item.geometry?.dispose();
      for(const value of [].concat(item.material||[])){
        value.map?.dispose();value.dispose();
      }
    });
    renderer.dispose();
  }
  return {update,change,zoom(factor){scale=Math.min(1.65,Math.max(.75,scale*factor));request()},pause,resume,destroy};
};
