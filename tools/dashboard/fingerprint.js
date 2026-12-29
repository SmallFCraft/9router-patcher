import * as T from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';

// A single portrait survives dashboard refreshes and tab changes.
window.createFingerprintBot = function () {
  const renderer = new T.WebGLRenderer({alpha:true, antialias:true});
  renderer.setSize(460,460,false);
  const canvas = renderer.domElement;
  const scene = new T.Scene(), head = new T.Group();
  const camera = new T.OrthographicCamera(-2.3,2.3,2.3,-2.3,.1,30);
  camera.position.set(0,1.65,10);
  camera.lookAt(0,0,0);
  const light = new T.DirectionalLight(0xfff6ee,2.55);
  light.position.set(-4,6,4);
  const rim = new T.DirectionalLight(0xd3eaff,2.2);
  rim.position.set(4,3,-4);
  scene.add(head,light,rim,new T.HemisphereLight(0xffffff,0x939eb5,1.65));
  const shell = color => new T.MeshStandardMaterial({color,roughness:.38,metalness:.12});
  const white = shell(0xeff1f4), orange = shell(0xff540e), graphite = shell(0x222632);
  const led = new T.MeshBasicMaterial({color:0x77ebff});
  const colors = {real:0x63ffba, fake:0xff6963, blocked:0xff904d, failed:0xb1bacc, cancelled:0xb1bacc,
                  unsure:0xffcb64, unlisted:0xd1abff, unscorable:0xffcb64, not_model:0xffcb64};
  function part(parent, material, x,y,z, w,h,d, r) {
    const m = new T.Mesh(new RoundedBoxGeometry(w,h,d,4,r),material);
    m.position.set(x,y,z);
    parent.add(m);
    return m;
  }
  head.position.y=.45;
  part(head,white,0,0,0, 2.91,1.98,1.87,.62);
  part(head,graphite,0,0,.67, 2.67,1.58,.84,.42);
  part(head,graphite,.76,1.12,-.17, .095,.59,.095,.04);
  part(head,orange,.76,1.43,-.17, .31,.31,.31,.15);
  const eyes = [], arms = [], lights = [];
  for (const side of [-1,1]) {
    part(head,graphite,1.42*side,0,0, .26,.95,.95,.12);
    part(head,orange,1.55*side,0,0, .29,.82,.85,.14);
    eyes.push([part(head,led,.55*side,.04,1.09, .17,.49,.11,.055),
               part(head,led,.55*side,.04,1.09, .17,.42,.11,.055)]);
    part(scene,white,.52*side,-1.57,0, .68,.54,1.03,.23);
    part(scene,graphite,.52*side,-1.79,0, .64,.15,.98,.07);
    arms.push(part(scene,white,1.07*side,-.99,.04, .44,.89,.72,.21));
  }
  part(scene,graphite,0,-.54,0, 1.23,.53,.95,.2);
  part(scene,orange,0,-1.02,0, 1.72,.99,1.32,.36);
  part(scene,graphite,0,-1.04,.63, .88,.34,.14,.07);
  for (const x of [-.24,0,.24]) lights.push(part(scene,led,x,-1.04,.71, .13,.09,.04,.02));
  const violet = shell(0x9053d7);
  const hook = new T.CatmullRomCurve3([[-.21,.14],[-.13,.29],[.08,.31],[.21,.17],[.17,.02],[0,-.12],[0,-.21]]
    .map(([x,y])=>new T.Vector3(x,y,0)));
  const question = new T.Mesh(new T.TubeGeometry(hook,32,.075,10,false),violet);
  part(question,violet,0,-.44,0, .17,.17,.17,.085);
  scene.add(question);
  const elbow = part(scene,white,-1.24,-.78,.29, .72,.39,.55,.19);
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let frame, state, start, previous, busy, visible = false;
  let x=0, y=0, targetX=0, targetY=0;
  function request() {
    if (!frame && visible && !document.hidden && canvas.isConnected) frame=requestAnimationFrame(draw);
  }
  new IntersectionObserver(entries => {
    visible = entries.at(-1).isIntersecting;
    request();
  }).observe(canvas);
  document.addEventListener('visibilitychange',request);
  reduced.addEventListener('change',request);
  document.addEventListener('pointermove', event => {
    if (!visible || reduced.matches || event.pointerType === 'touch') return;
    const box = canvas.getBoundingClientRect();
    if (!box.width) return;
    targetX = Math.atan((event.clientX-box.left-box.width*.5)/box.width)*.46;
    targetY = Math.atan((event.clientY-box.top-box.height*.4)/box.height)*.29;
    if (!busy) request();
  });
  document.addEventListener('pointerleave', () => {
    targetX=targetY=0;
    if (!busy) request();
  });
  function pose(next) {
    if (next === state) return;
    state=next;
    busy=['starting','package','sampling','scoring'].includes(state);
    start=performance.now();
    previous=0;
    request();
  }
  function draw(now) {
    frame=0;
    if (!visible || document.hidden || !canvas.isConnected) return;
    // Limit GPU work on high-refresh displays. Idle poses settle without a loop.
    if (now-previous < 32 && previous) return request();
    const dt = previous ? Math.min(50, now-previous) : 32;
    previous=now;
    const thinking=state==='sampling' || state==='scoring';
    const missing=state==='unlisted', unsure=state==='unsure', blocked=state==='blocked';
    const failed=state==='failed', idle=state==='idle';
    const elapsed=Math.max(0,now-start), t=reduced.matches ? 1 : Math.min(1,elapsed/(missing ? 1320 : 760));
    const gesture=t<1 && !idle;
    const wave=t<1 ? Math.sin(t*Math.PI) : 0, tilt=Math.sin(t*4*Math.PI)*wave;
    const phase=reduced.matches ? 0 : elapsed*.002;
    const lift=thinking ? 1-(1-Math.min(t*2.4,1))**3 : 0;
    const scan=Math.sin(phase)*lift, nod=Math.sin(phase*2)*lift;
    const ease=1-Math.exp(-dt/82);
    if (!busy && !gesture && !reduced.matches) {
      x+=(targetX-x)*ease;
      y+=(targetY-y)*ease;
    } else x=y=0;
    const match = state === 'real', mismatch = state === 'fake';
    const ponder=missing ? Math.min(1,t*3) : 0;
    const shrug=unsure ? .6+.4*wave : 0;
    led.color.set(colors[state] ?? (busy ? 0xff984d : 0x77ebff));
    head.rotation.x = y + (thinking ? -.14*lift+.08*nod : match ? wave*.36 : failed ? .15+.15*wave : blocked ? -.08-.14*wave : 0);
    head.rotation.y = x + (thinking ? -.16+.26*scan : mismatch ? tilt*.45 : idle ? 0 : wave*.28);
    head.rotation.z = thinking ? -.14*lift+.06*scan : missing ? .21*ponder+.17*tilt : unsure ? -.12 : match ? -.09 : -.1*x;
    question.visible=elbow.visible=missing;
    question.position.set(-1.26,1.66+.1*wave,1);
    question.rotation.z=.15+.14*tilt;
    question.scale.setScalar(ponder);
    elbow.scale.setScalar(ponder);
    arms[0].rotation.z = -.33+.14*x+.08*scan+.52*ponder-.86*shrug;
    arms[0].position.set(-1.07-.52*ponder-.1*shrug,-.99+.64*ponder+.1*tilt*ponder+.37*shrug,.04+.69*ponder);
    arms[1].rotation.z = .33+.14*x-1.2*lift+.86*shrug;
    arms[1].position.set(1.07-.34*lift+.1*shrug,-.99+.33*lift+.055*nod+.37*shrug,.04+.98*lift);
    lights.forEach((light,i) => {
      light.scale.y=thinking ? 1+.7*Math.sin(phase*3-i*1.7) : failed ? .35+.65*wave : 1;
    });
    eyes.forEach(([eye,second],i) => {
      eye.position.x = (i ? .55 : -.55) - (match ? .105 : 0) + .26*x+.13*scan+.19*shrug*tilt-.12*ponder;
      eye.position.y = .04-.28*y+.13*lift+(i ? .15*shrug : .12*ponder);
      second.position.x = eye.position.x + .21;
      second.position.y = eye.position.y;
      second.visible = match;
      second.rotation.z = .72;
      eye.rotation.z = match ? -.72 : mismatch ? (i ? -.64 : .64) : 0;
      eye.scale.y = failed ? .21 : blocked ? 1.22+.2*wave : match ? .86 : missing && i ? .57 :
        thinking ? .82-.7*Math.max(0,Math.cos(phase-2))**80 : idle ? 1-.87*wave**24 : 1;
    });
    renderer.render(scene,camera);
    const tracking=!busy && Math.abs(targetX-x)+Math.abs(targetY-y)>.001;
    if (!reduced.matches && (thinking || t<1 || tracking)) request();
  }
  return {canvas,pose};
};
