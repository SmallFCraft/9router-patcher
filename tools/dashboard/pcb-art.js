import * as T from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';

export function addBoard(scene) {
  const finish=(color,metalness=.24,roughness=.48)=>new T.MeshStandardMaterial({color,metalness,roughness});
  const resin=finish(0x20242b), socket=finish(0x10141b), tin=finish(0xc4ccd1,.53,.32);
  const brass=finish(0xf3bd64,.48,.34), green=finish(0x12483e), ceramic=finish(0xae8353);
  const shapes=new Map();
  function part(shape,material,x,y,z) {
    const mesh=new T.Mesh(shape,material);
    mesh.position.set(x,y,z);
    scene.add(mesh);
    return mesh;
  }
  function block(x,y,z,w,h,d,r,material) {
    const key=[w,h,d,r].join('/');
    if(!shapes.has(key)) shapes.set(key,new RoundedBoxGeometry(w,h,d,3,r));
    return part(shapes.get(key),material,x,y,z);
  }
  // Artwork uses the same X/Z coordinates as the components above it.
  function print(x,y,z,w,d,paint) {
    const canvas=document.createElement('canvas');
    canvas.width=Math.ceil(w*440); canvas.height=Math.ceil(d*440);
    const c=canvas.getContext('2d');
    c.scale(canvas.width/w,canvas.height/d); c.translate(w/2,d/2);
    paint(c,w,d);
    const map=new T.CanvasTexture(canvas);
    map.colorSpace=T.SRGBColorSpace; map.anisotropy=8;
    const ink=new T.MeshStandardMaterial({map,metalness:.16,roughness:.52,transparent:true,depthWrite:false});
    part(new T.PlaneGeometry(w,d),ink,x,y,z).rotation.x=-Math.PI/2;
  }
  function pad(c,x,z,w,d,color,r=.005) {
    c.fillStyle=color; c.beginPath(); c.roundRect(x-w/2,z-d/2,w,d,r); c.fill();
  }
  function mark(c,x,z,text,size,color='#c7dad0') {
    c.fillStyle=color; c.font='bold '+size*1000+'px monospace';
    c.textAlign='center'; c.textBaseline='middle';
    c.save(); c.scale(.001,.001); c.fillText(text,x*1000,z*1000); c.restore();
  }
  function via(c,x,z,r=.019) {
    pad(c,x,z,2*r,2*r,'#cea661',r); pad(c,x,z,r,r,'#0a2b28',r/2);
  }
  const chips=[
    [-1.24,.2,1.19,1.19,.32,'9','ROUTER  /  SOC'],
    [.30,-1.105,1.10,.42,.23,'HEADROOM','DDR   /   A'],
    [.30,-.455,1.10,.42,.23,'HEADROOM','DDR   /   B'],
    [1.65,.45,1.01,.84,.25,'PATCH','FLASH  /  01']
  ];
  const cans=[[-2.49,-.72],[-2.49,-.28],[-2.49,.16],[2.52,-.93],[2.52,-.49]];
  const banks=[[-1.93,-1.33,6],[-1.93,-1.08,6],[-2.59,.67,3],[-2.59,.91,3],
    [1.34,-1.28,5],[1.34,-1.03,5],[1.34,-.78,5],[2.55,.15,2],[2.55,.4,2],[2.55,.65,2],
    [-.27,.91,6],[-.27,1.15,6]];
  block(0,-.06,0,5.99,.12,3.30,.052,green);
  print(0,.002,0,5.89,3.2,(c,w,d)=>{
    const field=c.createLinearGradient(-2,-1,2,1);
    field.addColorStop(0,'#10483f'); field.addColorStop(.5,'#155948'); field.addColorStop(1,'#0b403a');
    pad(c,0,0,w,d,field,.065);
    c.lineJoin='round'; c.lineCap='round';
    function bus(n,x,z,points,angle=0) {
      c.save(); c.translate(x,z); c.rotate(angle);
      for(let i=0;i<n;i++) {
        const off=(i-(n-1)/2)*.044;
        const path=points.map(([a,b,k=0])=>[a+off*k,b+off]);
        c.beginPath(); c.moveTo(0,off);
        for(const p of path) c.lineTo(...p);
        c.lineWidth=.026; c.strokeStyle='#082d2d99'; c.stroke();
        c.lineWidth=.013; c.strokeStyle=i%5===1?'#76a67c':'#358771'; c.stroke();
        via(c,...path[path.length-1],.017);
      }
      c.restore();
    }
    bus(10,-1.18,.09,[[.66,0,.42],[1.17,-.51,.42],[1.48,-.51]]);
    bus(11,-1.11,.51,[[.84,0,-.42],[1.07,.23,-.42],[1.84,.23,.42],[2.14,-.07,.42],[2.55,-.07]]);
    bus(8,-1.55,-.04,[[.58,0,-.42],[.99,.41,-.42],[1.27,.41]],-Math.PI/2);
    bus(8,-1.65,.42,[[.59,0,.42],[.93,-.34,.42],[1.14,-.34]],Math.PI/2);
    bus(7,-.95,.41,[[.4,0,.42],[.85,-.45,.42],[1.1,-.45]],Math.PI/2);
    bus(7,.46,-1.12,[[.74,0,-.42],[1.21,.47,-.42],[1.89,.47]]);
    bus(5,.51,-.49,[[.57,0,-.42],[.84,.27,-.42],[1.92,.27]]);
    bus(10,1.57,.64,[[.38,0,.42],[.76,-.38,.42],[.89,-.38]],Math.PI/2);
    bus(6,-1.7,.11,[[.46,0,-.42],[.9,.44,-.42],[1.11,.44]],Math.PI);
    bus(5,1.73,.28,[[.47,0,-.42],[.88,.41,-.42],[1.08,.41]]);
    for(const side of [-1,1]) {
      for(let i=0;i<47;i++) via(c,-2.30+.1*i,side*1.543,.015);
      for(let i=0;i<21;i++) via(c,side*2.88,-1+.1*i,.015);
    }
    for(let i=0;i<10;i++) for(let j=0;j<2;j++) via(c,-2.07+.104*i,-.8+j*.104,.033);
    mark(c,-1.59,-.905,'J3   UART',.063);
    mark(c,.33,1.38,'9ROUTER    REV A',.089);
    mark(c,1.67,-.48,'JTAG     TP04',.065);
    for(let i=0;i<6;i++) pad(c,1.39+i*.113,-.35,.068,.099,'#deb16b');
    function shadow(x,z,a,b) {
      for(let j=1;j<=9;j++) pad(c,x+.019,z+.018,a+j*.019,b+j*.019,'#02101a20',.018+j*.009);
    }
    for(const [x,z] of cans) shadow(x,z,.34,.34);
    for(const [x,z,w,d,,label] of chips) {
      shadow(x,z,w+.09,d+.09);
      c.strokeStyle='#b5cec2'; c.lineWidth=.009;
      c.strokeRect(x-w/2-.113,z-d/2-.108,w+.226,d+.216);
      for(const side of [-1,1]) {
        for(let i=0;i<18;i++) pad(c,x+(i-8.5)*w/20,z+side*(d/2+.058),.031,.102,'#deb26b');
        if(label!=='HEADROOM') for(let i=0;i<14;i++) pad(c,x+side*(w/2+.058),z+(i-6.5)*d/16,.102,.035,'#deb26b');
      }
    }
    banks.forEach(([x,z,n],j)=>{
      for(let i=0;i<n;i++) {
        const px=x+.16*i;
        pad(c,px,z,.123,.193,'#0b2e2a');
        for(const side of [-1,1]) pad(c,px,z+side*.062,.094,.052,'#d4be96');
      }
      mark(c,x-.105,z,'C'+(j+1),.043);
    });
    for(const x of [-2.69,2.69]) for(const z of [-1.34,1.34]) {
      pad(c,x,z,.398,.398,'#081f21',.199);
      pad(c,x,z,.369,.369,'#d6ac60',.185);
      for(let i=0;i<10;i++) via(c,x+.161*Math.cos(i*.6283),z+.161*Math.sin(i*.6283),.013);
    }
  });
  for(const [x,z,w,d,h,title,note] of chips) {
    const ram=title==='HEADROOM';
    block(x,.046,z,w+.061,.082,d+.061,.026,socket);
    block(x,(h+.072)/2,z,w,h-.072,d,.041,resin);
    for(const side of [-1,1]) {
      const pz=z+side*(d/2+.043);
      block(x,.051,pz,w*.905,.08,.079,.012,tin);
      print(x,.094,pz,w*.905,.079,(c,a,b)=>{
        for(let i=0;i<17;i++) pad(c,(i-8)*w/20,0,w/48,b,'#132328');
      });
      if(!ram) {
        const px=x+side*(w/2+.043);
        block(px,.051,z,.079,.08,d*.879,.012,tin);
        print(px,.094,z,.079,d*.879,(c,a,b)=>{
          for(let i=0;i<13;i++) pad(c,0,(i-6)*d/16,a,d/39,'#132328');
        });
      }
    }
    print(x,h+.002,z,w-.08,d-.08,(c,a,b)=>{
      pad(c,-a/2+.053,-b/2+.049,.049,.049,'#090d13',.025);
      pad(c,-a/2+.053,-b/2+.045,.034,.034,'#72767a',.017);
      if(title==='9') {
        c.font='900 780px Arial'; c.textAlign='center';
        c.save(); c.scale(.001,.001);
        c.fillStyle='#090c11'; c.fillText('9',0,173);
        c.fillStyle='#ff6116'; c.fillText('9',0,189); c.restore();
      } else mark(c,0,-.052,title,ram?.135:.19,'#eaede9');
      mark(c,0,b*.32,note,ram?.066:.087,'#b7c0c3');
    });
  }
  for(const [x,z] of cans) {
    block(x,.04,z,.346,.07,.346,.028,socket);
    block(x,.19,z,.312,.30,.312,.145,resin);
    block(x,.308,z,.276,.073,.276,.036,tin);
    print(x,.347,z,.218,.218,c=>{
      mark(c,0,0,'47',.082,'#3a4346');
      pad(c,0,-.072,.13,.02,'#41494c');
    });
  }
  for(const x of [-2.69,2.69]) for(const z of [-1.34,1.34]) {
    block(x,.054,z,.247,.104,.247,.052,tin);
    print(x,.108,z,.152,.152,c=>{
      c.rotate(x*z*.23);
      pad(c,0,0,.139,.035,'#303638'); pad(c,0,0,.035,.139,'#303638');
    });
  }
  banks.forEach(([x,z,n],j)=>{
    for(let i=0;i<n;i++) if(i%2===0 || j%3===0) block(x+i*.16,.044,z,.088,.078,.102,.013,(i+j)%4===0?socket:ceramic);
  });
  for(let i=0;i<6;i++) block(1.39+i*.113,.032,-.35,.065,.052,.089,.01,brass);
}
