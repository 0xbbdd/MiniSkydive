// E5 uses an embedded MuJoCo worker by default. A local Python reference is optional.
Arena.register('robot',({root,level,lang,t,robotControl,rand,say,log,on,frame,after,every,finish,invalidate,cleanup})=>{
 const shift=Arena.robotBackend==='wasm',assist=shift&&robotControl==='assist',semi=shift&&robotControl==='semi';
 let lastPhase;
 const W=1000,H=560,MW=720,SW=280,WRIST_H=200,TOP_H=200;
 const colorName={red:t('红','Red'),blue:t('蓝','Blue'),green:t('绿','Green'),yellow:t('黄','Yellow')};
 const css={red:'#e33836',blue:'#296bea',green:'#2fae55',yellow:'#f9c71f'};
 root.innerHTML='<div class="rb"><canvas class="rb-gl" width="1000" height="560"></canvas>'+
  '<div class="rb-cap rb-cap-main">'+t('全景','Overview')+'</div><div class="rb-cap rb-cap-wrist">'+t('腕部相机','Wrist camera')+'</div><div class="rb-cap rb-cap-top">'+(assist?t('俯视 · 点击','Top view · click'):t('俯视 · 可拖动','Top view · drag'))+'</div>'+
  '<div class="rb-hud"><b class="rb-lv">L'+level+'</b><span class="rb-clock">--:--</span><span class="rb-count"></span><span class="rb-voice" hidden><svg width="18" height="16" viewBox="0 0 24 22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M2 9v4m5-8v12m5-15v18m5-15v12m5-8v4"/></svg></span></div>'+
  '<div class="rb-toast" hidden></div><div class="rb-card" hidden></div>'+
  '<div class="rb-side"><div class="rb-rules"></div><div class="rb-grip"></div></div>'+
  '<div class="rb-keys">'+t('拖动：移动夹爪　W/S：升降　空格：夹爪开合　方向键：平移　Q/E：旋转　Shift：慢速','Drag: move gripper　W/S: up/down　Space: open/close　Arrows: move　Q/E: rotate　Shift: slow')+'</div>'+
  '<div class="rb-guide" hidden></div></div>';
 const $=s=>root.querySelector(s),canvas=$('.rb-gl');
 let closed=false,ended=false,info=null,state=null,worker=null,url=null,ws=null,ready=false;
 if(shift){
  const keys=assist?t('点击物品抓起　点击目标放下','Click a part to pick　Click a destination to place'):
    semi?t('拖动或方向键平移　空格自动抓 / 放','Drag or arrows to move　Space to pick / place'):
    t('拖动平移　W/S 升降　空格开合','Drag to move　W/S up/down　Space to grip');
  $('.rb-keys').textContent=keys+t('　Q / E 每次转 45°','　Q / E rotate 45°');
  $('.rb-side').insertAdjacentHTML('beforeend','<button class="rb-submit" hidden></button>');
  on($('.rb-submit'),'click',e=>{e.currentTarget.blur();perform({submit:true})});
 }
 const THREE=window.THREE;
 const input={keys:new Set(),drag:null,grip:0,wheel:0,wheelUntil:0};
 const guide=$('.rb-guide');
 guide.hidden=false;
 guide.textContent=t('正在加载机械臂…','Loading the robot…');
 function shutdown(){
  worker?.terminate();worker=null;
  if(url)URL.revokeObjectURL(url);
  url=null;
  ws?.close();ws=null;
 }
 cleanup(()=>{closed=true;shutdown()});
 function problem(error){
  if(closed||ended)return;
  ended=true;
  shutdown();
  log('robot-error',{message:String(error)});
  if(ready){
   invalidate();
   finish(0,{[t('仿真','Physics')]:t('仿真中断，本局无效','Interrupted · invalid round')},false);
   return;
  }
  guide.hidden=false;
  guide.textContent=t('机械臂加载失败。请用支持 WebGL 2 和 WebAssembly 的浏览器打开完整 HTML，点右上角退出后重试。','Could not load the robot. Use a browser with WebGL 2 and WebAssembly, open the full HTML, then exit and retry.');
  console.error('E5',error);
 }
 function receive(m){
  if(closed||ended)return;
  try{
   if(m.t==='s')state=m;
   else if(m.t==='ev')onEvent(m.ev);
   else if(m.t==='init')start(m);
   else if(m.t==='end')end(m);
   else if(m.t==='error')problem(m.message);
  }catch(error){problem(error)}
 }
 function connect(){
  const init={t:'start',level,control:robotControl,seed:Math.floor(rand()*2147483647),voice:voiceMs()};
  if(Arena.robotBackend==='python'){
   ws=new WebSocket(new URL('robot/ws',location.href.replace(/^http:/,'ws:')));
   ws.onopen=()=>ws.send(JSON.stringify(init));
   ws.onmessage=e=>receive(JSON.parse(e.data));
   ws.onclose=()=>problem('Python service disconnected');
   return;
  }
  // file:// has an opaque origin in Chromium. Use the classic worker loader
  // and provide WASM bytes explicitly, so no module or asset URL is fetched.
  const loader=window.robotEngine.js.replaceAll('import.meta.url','self.location.href').replace('export default loadMujoco;','');
  const source=[loader,'\n(',window.robotThread.toString(),')(loadMujoco,',window.robotSimulation.toString(),',',window.robotShift.toString(),');'];
  url=URL.createObjectURL(new Blob(source,{type:'text/javascript'}));
  worker=new Worker(url,{name:'E5 MuJoCo'});
  worker.onerror=e=>problem(e.message);
  worker.onmessageerror=()=>problem('Invalid worker message');
  worker.onmessage=e=>receive(e.data);
  worker.postMessage({...init,wasm:window.robotEngine.wasm,scene:window.robotScene});
 }
 try{connect()}catch(error){problem(error)}
 after(()=>{if(!ready)problem('Startup timeout')},30000);

 // Clip lengths are read from the embedded PCM so the simulator can space cues without overlap.
 function voiceMs(){
  const out={};
  for(const c of Object.keys(window.ArenaClips?.[lang]||{}).filter(c=>/^(shift|robot)_/.test(c))){
   const b64=window.ArenaClips?.[lang]?.[c];
   if(b64)out[c]=Math.round((b64.length*3/4-(b64.endsWith('==')?2:b64.endsWith('=')?1:0))/2/24);
  }
  return out;
 }
 function send(){
  if(!ready||closed||ended)return;
  const k=input.keys,slow=k.has('Shift');
  const vx=(k.has('ArrowRight')?1:0)-(k.has('ArrowLeft')?1:0);
  const vy=(k.has('ArrowUp')?1:0)-(k.has('ArrowDown')?1:0);
  let vz=(k.has('KeyW')?1:0)-(k.has('KeyS')?1:0);
  if(!vz&&performance.now()<input.wheelUntil)vz=input.wheel;
  const yaw=(k.has('KeyE')?1:0)-(k.has('KeyQ')?1:0);
  const msg={t:'in',v:[vx,vy,vz],yaw,slow,drag:input.drag,grip:input.grip};
  if(worker)worker.postMessage(msg);
  else if(ws?.readyState===1)ws.send(JSON.stringify(msg));
 }

 // ---------------------------------------------------------------- voice
 let voiceUntil=0;
 function speak(clip){
  const now=performance.now(),wait=Math.max(0,voiceUntil-now);
  const go=()=>{const ms=say(clip);voiceUntil=performance.now()+ms+150;$('.rb-voice').hidden=false;after(()=>{if(performance.now()>=voiceUntil-200)$('.rb-voice').hidden=true},ms+100)};
  voiceUntil=now+wait+2600;
  if(wait>0)after(go,wait);else go();
 }
 let toastTimer=null;
 function toast(text,kind=''){
  const el=$('.rb-toast');el.textContent=text;el.className='rb-toast '+kind;el.hidden=false;
  clearTimeout(toastTimer);toastTimer=setTimeout(()=>{if(!closed)el.hidden=true},1800);
 }
 cleanup(()=>clearTimeout(toastTimer));
 const settled={};
 function onEvent(ev){
  log('robot-ev',ev);
  if(shift)return shiftEvent(ev);
  if(ev.type==='voice')speak(ev.clip);
  else if(ev.type==='settle'){
   settled[ev.item]=ev.where;
   if('ABC'.includes(ev.where)&&ev.where.length===1){
    if(level<=2){
     const want=info.rules[info.items[ev.item].color];
     toast(want===ev.where?t('✓ 放入 ','✓ Into ')+ev.where:t('✗ 应放 ','✗ Belongs in ')+want,want===ev.where?'ok':'bad');
    }else toast(t('已放入 ','Placed in ')+ev.where);
   }else if(ev.where==='missed')toast(t('漏件：掉进回收槽','Missed: fell into the reject chute'),'bad');
   else if(ev.where==='dropped')toast(t('掉在桌上，可以再夹起','Dropped on the table. You can pick it up again'),'bad');
  }
 }

 // ---------------------------------------------------------------- scene
 let renderer,scene,camMain,camWrist,camTop,arm=[],itemMesh={},beltTex,binPlates=[],marker,laser,footprint,ghost,pickables=[];
 const ray=()=>new THREE.Raycaster();
 function canvasTexture(w,h,draw){
  const c=document.createElement('canvas');c.width=w;c.height=h;draw(c.getContext('2d'),w,h);
  const tex=new THREE.CanvasTexture(c);tex.colorSpace=THREE.SRGBColorSpace;tex.anisotropy=4;return tex;
 }
 function mat(color,o={}){return new THREE.MeshStandardMaterial({color,roughness:o.r??.45,metalness:o.m??.05,...o.extra})}
 function mesh(geo,material,parent,pos,shadow=true){
  const m=new THREE.Mesh(geo,material);if(pos)m.position.set(...pos);
  m.castShadow=shadow;m.receiveShadow=true;parent.add(m);return m;
 }
 const zCyl=(r,h,seg=32)=>new THREE.CylinderGeometry(r,r,h,seg).rotateX(Math.PI/2);
 const yCyl=(r,h,seg=32)=>new THREE.CylinderGeometry(r,r,h,seg);
 const zCapsule=(r,len)=>new THREE.CapsuleGeometry(r,len,8,24).rotateX(Math.PI/2).translate(0,0,len/2);
 function buildScene(){
  const L=info.layout;
  renderer=new THREE.WebGLRenderer({canvas,antialias:true});
  const gl=renderer.getContext(),ext=gl.getExtension('WEBGL_debug_renderer_info');
  const software=ext&&/swiftshader|llvmpipe|software/i.test(gl.getParameter(ext.UNMASKED_RENDERER_WEBGL));
  renderer.setPixelRatio(software ? .8 : Math.min(1.5,window.devicePixelRatio||1));renderer.setSize(W,H,false);
  renderer.outputColorSpace=THREE.SRGBColorSpace;renderer.toneMapping=THREE.ACESFilmicToneMapping;renderer.toneMappingExposure=1.05;
  renderer.shadowMap.enabled=!software;renderer.shadowMap.autoUpdate=false;renderer.shadowMap.type=THREE.PCFSoftShadowMap;renderer.setScissorTest(true);
  cleanup(()=>{renderer.dispose();scene?.traverse(o=>{o.geometry?.dispose();if(o.material){o.material.map?.dispose();o.material.dispose()}})});
  scene=new THREE.Scene();scene.background=new THREE.Color('#dfe6ee');
  scene.add(new THREE.HemisphereLight('#ffffff','#8090a0',1.25));
  const sun=new THREE.DirectionalLight('#ffffff',2.2);sun.position.set(-0.6,-0.9,1.8);sun.castShadow=true;
  sun.shadow.mapSize.set(1024,1024);Object.assign(sun.shadow.camera,{left:-1.1,right:1.1,top:1.1,bottom:-1.1,near:.1,far:4});sun.shadow.bias=-0.0004;
  scene.add(sun);const fill=new THREE.DirectionalLight('#dbe8ff',.6);fill.position.set(1,.6,1);scene.add(fill);
  // floor and table
  mesh(new THREE.PlaneGeometry(8,8),mat('#aab4bf',{r:.9}),scene,[0,0,-.75],false);
  const tableTex=canvasTexture(512,512,(c,w,h)=>{c.fillStyle='#eef1f4';c.fillRect(0,0,w,h);c.strokeStyle='#d6dde5';c.lineWidth=2;for(let i=0;i<=w;i+=64){c.beginPath();c.moveTo(i,0);c.lineTo(i,h);c.stroke();c.beginPath();c.moveTo(0,i);c.lineTo(w,i);c.stroke()}});
  tableTex.wrapS=tableTex.wrapT=THREE.RepeatWrapping;tableTex.repeat.set(4,3);
  const table=mesh(new THREE.BoxGeometry(2,1.5,.04),mat('#ffffff',{r:.8,extra:{map:tableTex}}),scene,[0,0,-.02],false);pickables.push(table);
  for(const [x,y] of [[-.95,-.7],[.95,-.7],[-.95,.7],[.95,.7]])mesh(new THREE.BoxGeometry(.06,.06,.71),mat('#5d6875',{m:.4}),scene,[x,y,-.395]);
  // conveyor
  const by=L.belt_y,bt=L.belt_top,bh=L.belt_half;
  mesh(new THREE.BoxGeometry(1.2,.2,.09),mat('#3f4955',{r:.5,m:.3}),scene,[0,by,.045]);
  for(const s of [1,-1])mesh(new THREE.BoxGeometry(1.2,.012,.018),mat('#c9d1da',{r:.3,m:.6}),scene,[0,by+s*.092,.109]);
  for(const x of [-.6,.6])mesh(yCyl(.05,.19),mat('#8d96a0',{m:.7,r:.3}),scene,[x,by,.05]);
  beltTex=canvasTexture(256,64,(c,w,h)=>{c.fillStyle='#262c33';c.fillRect(0,0,w,h);c.fillStyle='#343c45';for(let i=0;i<w;i+=32)c.fillRect(i,0,14,h);c.fillStyle='#4b5560';for(let i=0;i<w;i+=32)c.fillRect(i+14,h/2-2,4,4)});
  beltTex.wrapS=beltTex.wrapT=THREE.RepeatWrapping;beltTex.repeat.set(bh*2/.1,1);
  const belt=mesh(new THREE.BoxGeometry(bh*2,.172,.01),mat('#ffffff',{r:.85,extra:{map:beltTex}}),scene,[0,by,bt-.005],false);pickables.push(belt);
  // feeder arch and reject chute
  const feed=mat('#f2a33a',{r:.5,m:.2});
  for(const s of [1,-1])mesh(new THREE.BoxGeometry(.03,.02,.16),feed,scene,[L.spawn_x-.02,by+s*.105,bt+.08]);
  mesh(new THREE.BoxGeometry(.03,.23,.03),feed,scene,[L.spawn_x-.02,by,bt+.16]);
  const [r0,r1]=L.reject_x,rc=(r0+r1)/2,rh=(r1-r0)/2;
  const hazard=canvasTexture(128,32,(c,w,h)=>{c.fillStyle='#ffcc33';c.fillRect(0,0,w,h);c.fillStyle='#222';for(let i=-h;i<w;i+=24){c.beginPath();c.moveTo(i,h);c.lineTo(i+12,h);c.lineTo(i+12+h,0);c.lineTo(i+h,0);c.fill()}});
  const rej=mat('#ffffff',{r:.6,extra:{map:hazard}});
  mesh(new THREE.BoxGeometry(.016,.26,.07),rej,scene,[r1,by,.035]);
  for(const s of [1,-1])mesh(new THREE.BoxGeometry(rh*2,.016,.07),rej,scene,[rc,by+s*.13,.035]);
  mesh(new THREE.BoxGeometry(rh*2,.26,.004),mat('#6a3a3a',{r:.9}),scene,[rc,by,.002],false);
  // bins
  if(!shift||[1,2,3,6].includes(level))info.layout.bin_x.forEach((bx,i)=>{
   const g=new THREE.Group();g.position.set(bx,L.bin_y,0);scene.add(g);
   const h=L.bin_half,tw=.008,wh=L.bin_wall,m=mat('#f5f7fa',{r:.4});
   mesh(new THREE.BoxGeometry(2*h+4*tw,tw*2,wh),m,g,[0,h+tw,wh/2]);mesh(new THREE.BoxGeometry(2*h+4*tw,tw*2,wh),m,g,[0,-h-tw,wh/2]);
   mesh(new THREE.BoxGeometry(tw*2,2*h,wh),m,g,[-h-tw,0,wh/2]);mesh(new THREE.BoxGeometry(tw*2,2*h,wh),m,g,[h+tw,0,wh/2]);
   const floor=mesh(new THREE.BoxGeometry(2*h,2*h,.002),mat(['#dbe9ff','#e5f6e6','#fff0d6'][i],{r:.8}),g,[0,0,.001],false);pickables.push(floor);
   const plate=new THREE.Mesh(new THREE.PlaneGeometry(.17,.07),new THREE.MeshBasicMaterial({map:plateTexture('ABC'[i],null),toneMapped:false}));
   plate.position.set(0,-h-2*tw-.001,wh*.5);plate.rotation.x=Math.PI/2;g.add(plate);binPlates.push(plate);
   const big=new THREE.Mesh(new THREE.PlaneGeometry(.09,.09),new THREE.MeshBasicMaterial({map:canvasTexture(128,128,(c,w)=>{c.fillStyle='#8592a3';c.font='800 96px system-ui,sans-serif';c.textAlign='center';c.textBaseline='middle';c.fillText('ABC'[i],w/2,w/2+6)}),transparent:true,opacity:.5,toneMapped:false}));
   big.position.set(0,0,.003);g.add(big);
  });
  // robot pedestal
  mesh(zCyl(.11,.1),mat('#2f3742',{m:.5,r:.35}),scene,[L.base[0],L.base[1],.05]);
  mesh(zCyl(.125,.012),mat('#3a6df0',{m:.2,r:.4}),scene,[L.base[0],L.base[1],.006]);
  buildArm();
  // projection marker, laser, gripper footprint and target ghost
  marker=new THREE.Group();scene.add(marker);
  const ringMat=new THREE.MeshBasicMaterial({color:'#22d3ee',transparent:true,opacity:.95,depthTest:false,toneMapped:false});
  const ring=new THREE.Mesh(new THREE.RingGeometry(.03,.037,48),ringMat);ring.renderOrder=5;marker.add(ring);
  for(const [w,h] of [[.1,.003],[.003,.1]]){const c=new THREE.Mesh(new THREE.PlaneGeometry(w,h),ringMat);c.renderOrder=5;marker.add(c)}
  footprint=new THREE.Group();marker.add(footprint);
  for(const s of [1,-1]){const b=new THREE.Mesh(new THREE.PlaneGeometry(.012,.032),ringMat);b.renderOrder=5;b.userData.side=s;footprint.add(b)}
  marker.userData.mat=ringMat;
  laser=new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(),new THREE.Vector3()]),new THREE.LineDashedMaterial({color:'#22d3ee',dashSize:.012,gapSize:.008,depthTest:false,toneMapped:false}));
  laser.renderOrder=5;scene.add(laser);
  ghost=new THREE.Mesh(new THREE.SphereGeometry(.012,16,12),new THREE.MeshBasicMaterial({color:'#ffffff',transparent:true,opacity:.55,depthTest:false}));ghost.renderOrder=6;scene.add(ghost);
  // cameras
  camMain=new THREE.PerspectiveCamera(39,MW/H,.02,10);camMain.up.set(0,0,1);camMain.position.set(.08,-1.61,1.14);camMain.lookAt(.035,-.06,.193);
  camWrist=new THREE.PerspectiveCamera(94,SW/WRIST_H,.005,5);
  const cx=.08,cy=-.05,hw=.8,hh=hw*TOP_H/SW;
  camTop=new THREE.OrthographicCamera(-hw,hw,hh,-hh,.1,5);camTop.position.set(cx,cy,2.5);camTop.up.set(0,1,0);camTop.lookAt(cx,cy,0);
  camTop.userData={cx,cy,hw,hh};
 }
 function plateTexture(letter,color){
  return canvasTexture(256,104,(c,w,h)=>{
   c.fillStyle='#1d2633';c.beginPath();c.roundRect(0,0,w,h,18);c.fill();
   c.fillStyle='#fff';c.font='800 74px system-ui,sans-serif';c.textBaseline='middle';c.textAlign='center';
   c.fillText(letter,color?78:w/2,h/2+4);
   if(color){for(let i=0;i<color.length;i++){c.fillStyle=css[color[i]];c.beginPath();c.arc(158+i*58-(color.length-1)*14,h/2,24,0,7);c.fill();c.strokeStyle='#fff';c.lineWidth=4;c.stroke()}}
  });
 }
 function setPlates(visible){
  binPlates.forEach((p,i)=>{
   const letter='ABC'[i],cols=visible?Object.keys(info.rules).filter(k=>info.rules[k]===letter):null;
   p.material.map.dispose();p.material.map=plateTexture(letter,cols&&cols.length?cols:null);p.material.needsUpdate=true;
  });
 }
 function buildArm(){
  const L=info.layout,white=mat('#f4f6f8',{r:.32}),joint=mat('#d9dee4',{r:.3,m:.1}),dark=mat('#2b323b',{r:.4,m:.5}),blue=mat('#3a6df0',{r:.35,m:.1}),alu=mat('#b9c2cc',{r:.25,m:.8});
  const pad=mat('#1b1f24',{r:.8});
  const bodies={};
  for(const name of info.bodies){const g=new THREE.Group();scene.add(g);bodies[name]=g;arm.push(g)}
  const b=bodies;
  // link1: base column with a blue ring
  mesh(zCyl(.075,.2).translate(0,0,.1),white,b.link1);mesh(zCyl(.078,.02).translate(0,0,.02),blue,b.link1);
  mesh(yCyl(.07,.16),joint,b.link1,[0,0,.2]);
  // link2: shoulder housing + upper arm
  mesh(yCyl(.066,.15),white,b.link2);mesh(yCyl(.04,.155),dark,b.link2);
  mesh(zCapsule(.05,L.l1-.05).translate(0,0,.025),white,b.link2);mesh(zCyl(.052,.016).translate(0,0,L.l1*.5),blue,b.link2);
  // link3: elbow + forearm
  mesh(yCyl(.058,.13),joint,b.link3);mesh(yCyl(.034,.135),dark,b.link3);
  mesh(zCapsule(.042,L.l2-.05).translate(0,0,.025),white,b.link3);
  // link4/5: wrist
  mesh(yCyl(.046,.1),white,b.link4);mesh(yCyl(.026,.104),dark,b.link4);
  mesh(zCyl(.036,.05).translate(0,0,.025),joint,b.link5);mesh(zCyl(.038,.01).translate(0,0,.045),blue,b.link5);
  // palm and fingers
  mesh(new THREE.BoxGeometry(.15,.056,.03).translate(0,0,.015),dark,b.palm);
  mesh(zCyl(.012,.012).translate(0,.036,.034),mat('#111',{r:.2,m:.6}),b.palm);
  for(const [name,s] of [['fingerL',1],['fingerR',-1]]){
   mesh(new THREE.BoxGeometry(.012,.032,.08).translate(s*.006,0,.07),alu,b[name]);
   mesh(new THREE.BoxGeometry(.003,.03,.05).translate(s*.0005,0,.08),pad,b[name]);
  }
  arm.byName=b;
 }
 function itemFor(i){
  if(itemMesh[i])return itemMesh[i];
  const it=info.items[i],s=info.layout.item;
  const m=new THREE.MeshStandardMaterial({color:css[it.color],roughness:.38,metalness:.05,emissive:'#ffffff',emissiveIntensity:0});
  const geo=it.shape==='bar'?new THREE.BoxGeometry(.044,.104,.05):it.shape==='cyl'?zCyl(s,2*s,40):new THREE.BoxGeometry(2*s,2*s,2*s);
  const g=mesh(geo,m,scene);
  const edge=new THREE.LineSegments(new THREE.EdgesGeometry(geo,30),new THREE.LineBasicMaterial({color:'#000000',transparent:true,opacity:.35}));g.add(edge);
  pickables.push(g);itemMesh[i]=g;return g;
 }

 // Scoring regions and rendered targets share the same coordinates.
 let deck,deckType;
 function makeDeck(kind){
  if(deckType===kind)return;
  if(deck){
   scene.remove(deck);
   deck.traverse(o=>{o.geometry?.dispose();o.material?.map?.dispose();o.material?.dispose()});
  }
  deckType=kind;deck=new THREE.Group();scene.add(deck);
  function pad(x,y,w,h,text,color,fill='#f9fcff'){
   const map=canvasTexture(256,160,(c,W,H)=>{
    c.fillStyle=fill;c.fillRect(0,0,W,H);
    c.strokeStyle=color;c.lineWidth=10;c.strokeRect(6,6,W-12,H-12);
    c.fillStyle=color;c.textAlign='center';c.textBaseline='middle';
    c.font='bold '+(text.length>3?47:84)+'px system-ui';c.fillText(text,W/2,H/2+3);
   });
   mesh(new THREE.PlaneGeometry(w,h),new THREE.MeshBasicMaterial({map,toneMapped:false}),deck,[x,y,.003],false);
  }
  if(kind==='grid'){
   info.grid.forEach(([x,y],i)=>pad(x,y,.151,.098,''+(i+1),'#58718f',i%2?'#dce8f6':'#eef6ff'));
   if(level===8)pad(...info.temp,.15,.134,t('暂存','Park'),'#a76407','#fff0c6');
  }else if(kind==='orders'){
   if(level!==5)pad(...info.park,.19,.177,t('暂存','Park'),'#935c12','#fff1c6');
   pad(...info.dock,.219,.192,t('发货','Ship'),'#dbfdf4','#146254');
  }else if(kind==='slots'){
   for(const {x,y,a,color} of info.slots){
    const g=new THREE.Group();g.position.set(x,y,0);g.rotation.z=a;deck.add(g);
    const rim=mat(css[color]);
    mesh(new THREE.BoxGeometry(.078,.14,.004),mat('#233447'),g,[0,0,.002],false);
    for(const sign of [-1,1]){
     mesh(new THREE.BoxGeometry(.010,.16,.028),rim,g,[sign*.044,0,.014]);
     mesh(new THREE.BoxGeometry(.078,.010,.028),rim,g,[0,sign*.075,.014]);
    }
   }
  }
 }
 function targets(){
  if(deckType==='grid')return level===8?[...info.grid,info.temp]:info.grid;
  if(deckType==='slots')return info.slots.map(s=>[s.x,s.y]);
  if(deckType==='orders')return level===5?[info.dock]:[info.dock,info.park];
  return info.layout.bin_x.map(x=>[x,info.layout.bin_y]);
 }
 function aim(x,y){
  const p=worldAt(x,y);
  if(!p||!shift||!state)return p;
  const top=x>=MW;
  const screen=([a,b,z])=>{
   const v=new THREE.Vector3(a,b,z).project(top?camTop:camMain);
   return top?[MW+(v.x+1)*SW/2,WRIST_H+(1-v.y)*TOP_H/2]:[(v.x+1)*MW/2,(1-v.y)*H/2];
  };
  const dist=point=>{const [u,v]=screen(point);return Math.hypot(x-u,y-v)};
  if(state.held==null){
   const parts=state.items.map(([id,a,b,c])=>({id,a,b,d:dist([a,b,c])})).sort((a,b)=>a.d-b.d);
   const part=parts[0];
   if(part && part.d<(top?11:level===7||level===8?29:19))return [part.a,part.b,part.id];
  }else{
   const choices=targets().map(([a,b])=>({a,b,d:dist([a,b,.01])})).sort((a,b)=>a.d-b.d);
   const first=choices[0];
   if(first && first.d<(top?16:deckType==='grid'?33:56))return [first.a,first.b];
  }
  return p;
 }
 function perform(action){
  if(!ready||ended||state?.phase==='demo'||state?.busy)return;
  log('robot-input',action);
  worker.postMessage({t:'in',grip:input.grip,...action});
 }
 function shiftEvent(ev){
  if(ev.type==='voice')speak(ev.clip);
  if(ev.type==='place' && ev.where==='dropped')toast(t('未放到目标上，可以重新抓取','Off target. Pick it up again.'),'bad');
  if(ev.type==='ship')toast(t('已发货','Dispatched'),'ok');
  if(ev.type==='park')toast(t('已暂存','Parked'),'ok');
  if(ev.type==='empty')toast(t('没夹到，再对准一点','Missed — realign the fingers'),'bad');
  if(ev.type==='missed')toast(t('物品滑入回收槽','Part missed the belt'),'bad');
  if(ev.type==='blocked')toast(t('超出行程，请靠近一点','Out of reach. Move closer.'),'bad');
  if(ev.type==='phase'){
   input.keys.clear();input.drag=null;input.grip=0;
   if(ev.phase==='rush'||ev.phase==='resume')input.grip=state?.closed?1:0;
  }
 }
 function shiftHud(s){
  const demo=s.phase==='demo',left=Math.max(0,info.limit-s.time);
  const stage=s.phase, count=$('.rb-count');
  const time=demo?t('演示','Demo'):Math.floor(left/60)+':'+String(Math.floor(left%60)).padStart(2,'0');
  const set=(q,v)=>{const el=$(q);if(el.textContent!==v)el.textContent=v};
  set('.rb-clock',time);
  $('.rb-clock').classList.toggle('low',!demo && left<20);
  const tip=s.busy?({move:t('对位','Aiming'),down:t('下降','Lowering'),contact:t('开合','Gripping'),up:t('抬起','Lifting')})[s.busy]:
    s.held!=null?t('夹持中','Holding'):s.closed?t('闭合','Closed'):t('张开','Open');
  set('.rb-grip',tip+'   ·   '+Math.round(s.grip[2]*100)+' cm   ·   '+s.angle+'°');
  $('.rb-grip').classList.toggle('hold',s.held!=null);
  const orders=['red','yellow','repeat','order','rush','resume'].includes(stage);
  const kind=orders?'orders':demo||stage==='replay'?'grid':stage==='fit'?'slots':'bins';
  makeDeck(kind);
  const caption=demo?''+Math.min(info.demoSteps,s.demoIndex+1)+' / '+info.demoSteps:
   ({red:t('第一批','Batch 1'),yellow:t('第二批','Batch 2'),repeat:t('最后一批','Last batch'),
    order:t('原订单','Original'),rush:t('紧急插单','Rush order'),resume:t('继续原单','Resume'),
    replay:t('轮到你了','Your turn'),sort:t('静态分拣','Sorting'),fit:t('旋转入槽','Assembly'),
    line:s.speed?t('流水线','Moving belt'):t('短暂停带','Belt paused')})[stage];
  if(count.textContent!==caption)count.textContent=caption;
  count.classList.toggle('rush',stage==='rush');
  if(stage!==lastPhase){
   lastPhase=stage;
   const question=({
    demo:level===8?t('记住五步的颜色、位置和方向，包括右侧暂存。','Memorize five moves, including staging, order and angles.'):
     t('记住最终布局。演示结束后会打乱来料。','Remember the final layout. The supply row will shuffle.'),
    replay:level===8?t('按演示复现五步，含暂存和方向。','Repeat all five moves, including staging and angles.'):
     t('把方块摆回演示结束时的格子。','Restore the layout shown at the start.'),
    fit:t('0° 抓竖条。抬起后用 Q/E 对齐同色槽。','Pick at 0°. Lift, then use Q/E to match each slot.'),
    line:t('按颜色分箱，瞄准移动方向前方一点。','Sort by color. Aim slightly ahead of moving parts.'),
    sort:level===1?t('把红块放进中间的 B 箱。','Place red in the middle bin B.'):t('按箱子上的色标分拣。','Match the colored bin labels.'),
    red:t('发货 '+s.red+' 个红块。记住数量，装完提交。','Ship '+s.red+' red blocks. Remember the count. Submit when done.'),
    yellow:t('发货 '+s.yellow+' 个黄块，装完提交。','Ship '+s.yellow+' yellow blocks, then submit.'),
    repeat:t('再发一批红块，数量同第一批。','Ship the same number of red blocks as in batch one.'),
    order:t('发货 '+s.red+' 个红块。记住总数，留意插单。','Ship '+s.red+' red blocks. Remember the total. Watch for interruptions.'),
    rush:t('先把手中红块放在左侧暂存区，再发 2 个蓝块并提交。','Park red on the left. Ship 2 blue blocks, then submit.'),
    resume:t('先发暂存的红块，再补足原单并提交。','Ship the parked red first. Complete the original order and submit.')
   })[stage];
   $('.rb-rules').innerHTML='<h4>'+(demo?t('仅观看','Watch only'):caption)+'</h4><p>'+question+'</p>';
   const button=$('.rb-submit');
   button.hidden=demo||stage==='order'||stage==='sort'||stage==='line'||stage==='fit';
   button.textContent=orders?t('本批完成 ↵','Finish batch ↵'):t('提交 ↵','Submit ↵');
  }
  if(['sort','fit','line'].includes(stage))$('.rb-submit').hidden=!s.canSubmit;
  $('.rb-submit').disabled=!s.canSubmit;
 }

 // ---------------------------------------------------------------- input
 function stageXY(e){const r=canvas.getBoundingClientRect();return [(e.clientX-r.left)*W/r.width,(e.clientY-r.top)*H/r.height]}
 const plane=z=>new THREE.Plane(new THREE.Vector3(0,0,1),-z);
 function worldAt(x,y){
  if(x<MW){
   const rc=ray();rc.setFromCamera(new THREE.Vector2(x/MW*2-1,-(y/H)*2+1),camMain);
   // Aim on the work surface. The same pixels must keep targeting the belt as the tool descends.
   const p=new THREE.Vector3(),L=info.layout;
   if(rc.ray.intersectPlane(plane(L.belt_top+L.item),p)&&Math.abs(p.y-L.belt_y)<.095&&Math.abs(p.x)<.61)return [p.x,p.y];
   return rc.ray.intersectPlane(plane(.02),p)?[p.x,p.y]:null;
  }
  if(y>=WRIST_H&&y<WRIST_H+TOP_H){
   const {cx,cy,hw,hh}=camTop.userData;
   return [cx+((x-MW)/SW*2-1)*hw,cy-((y-WRIST_H)/TOP_H*2-1)*hh];
  }
  return null;
 }
 let dragId=null;
 function pointer(e){
  if(!info||ended)return;
  const [x,y]=stageXY(e),p=worldAt(x,y);
  if(p)input.drag=[+p[0].toFixed(4),+p[1].toFixed(4)];
 }
 on(canvas,'pointerdown',e=>{
  if(e.button!==0||dragId!==null||!info)return;
  const [x,y]=stageXY(e);if(!worldAt(x,y))return;
  if(shift&&(!ready||state?.phase==='demo'||state?.busy))return;
  if(assist){
   const p=aim(x,y);
   if(p)perform({action:{item:p[2],point:p.slice(0,2)}});
   return;
  }
  dragId=e.pointerId;canvas.setPointerCapture(e.pointerId);pointer(e);send();
 });
 on(canvas,'pointermove',e=>{if(e.pointerId===dragId)pointer(e)});
 for(const type of ['pointerup','pointercancel','lostpointercapture'])on(canvas,type,e=>{if(e.pointerId===dragId){dragId=null;input.drag=null;send()}});
 on(canvas,'wheel',e=>{e.preventDefault();if(assist||semi)return;input.wheel=e.deltaY>0?-1:1;input.wheelUntil=performance.now()+140},{passive:false});
 const used=new Set(['ArrowUp','ArrowDown','ArrowLeft','ArrowRight','KeyW','KeyS','KeyQ','KeyE','Space','ShiftLeft','ShiftRight']);
 if(shift)used.add('Enter');
 on(document,'keydown',e=>{
  if(!used.has(e.code)||e.target.closest?.('input,textarea,dialog'))return;
  e.preventDefault();
  if(shift){
   if(state?.phase==='demo'||!ready||!state)return;
   if(e.code==='Enter'){if(!e.repeat && state.canSubmit)perform({submit:true});return}
   if(e.code==='KeyQ'||e.code==='KeyE'){if(!e.repeat)perform({turn:e.code==='KeyQ'?1:-1});return}
   if(assist)return;
   if(semi && e.code==='Space'){if(!e.repeat)perform({action:{}});return}
   if(semi && ['KeyW','KeyS'].includes(e.code))return;
  }
  if(e.code==='Space'){if(!e.repeat&&info&&!ended){input.grip^=1;log('robot-grip',{closed:!!input.grip});send()}return}
  if(!e.repeat){
   input.keys.add(e.code.startsWith('Shift')?'Shift':e.code);
   log('robot-key',{code:e.code,down:true});send();
  }
 });
 on(document,'keyup',e=>{
  if(!used.has(e.code))return;
  if(!e.target.closest?.('input,textarea,dialog'))e.preventDefault();
  if(input.keys.delete(e.code.startsWith('Shift')?'Shift':e.code)){
   log('robot-key',{code:e.code,down:false});send();
  }
 });
 on(window,'blur',()=>{input.keys.clear();input.drag=null;dragId=null;send()});

 // ---------------------------------------------------------------- game flow
 let ruleShown=null;
 function start(m){
  info=m;log('robot-init',m);
  buildScene();
  on(canvas,'webglcontextlost',()=>problem('WebGL context lost'));
  setPlates(true);ruleShown=true;
  const chips=Object.entries(m.rules).map(([c,b])=>'<span class="rb-chip"><i style="background:'+css[c]+'"></i>'+colorName[c]+' → <b>'+b+'</b></span>').join('');
  if(!shift && m.show){
   const card=$('.rb-card');card.hidden=false;
   card.innerHTML='<h3>'+t('记住分拣规则','Memorize the sorting rules')+'</h3><div class="rb-chips">'+chips+'</div><p>'+t('开工后规则会隐藏。形状不影响分箱。','The rules will be hidden once work starts. Shape does not matter.')+'</p><div class="rb-bar"><i></i></div>';
  }
  if(!shift)$('.rb-rules').innerHTML='<h4>'+t('分拣规则','Sorting rules')+'</h4><div class="rb-chips">'+chips+'</div>'+(m.show?'':'<p>'+t('形状不影响分箱。','Shape does not matter.')+'</p>');
  every(()=>send(),50);
  frame(now=>{
   if(ended||!state)return;
   try{
    render(now);
    if(!ready){
     ready=true;guide.hidden=true;
     worker?.postMessage({t:'ready'});
     send();
    }
   }catch(e){problem(e)}
  });
 }
 function updateHud(){
  if(shift)return shiftHud(state);
  const s=state,time=s.time,left=Math.max(0,info.limit-time);
  const clock=Math.floor(left/60)+':'+String(Math.floor(left%60)).padStart(2,'0');
  const c=$('.rb-clock');if(c.textContent!==clock)c.textContent=clock;
  c.classList.toggle('low',left<20);
  const done=Object.keys(settled).filter(i=>s.where[i]===settled[i]).length;
  const cnt=t('已处理 ','Handled ')+Math.min(done,info.n)+' / '+info.n;
  if($('.rb-count').textContent!==cnt)$('.rb-count').textContent=cnt;
  if(info.show&&ruleShown&&time>=info.show){
   ruleShown=false;setPlates(false);$('.rb-card').hidden=true;
   $('.rb-rules').innerHTML='<h4>'+t('分拣规则','Sorting rules')+'</h4><p class="rb-hidden">'+t('规则已隐藏 · 凭记忆分拣','Rules hidden · sort from memory')+'</p><p>'+t('听到语音改派时照做，下一件恢复原规则。','Follow spoken reroutes. The next part uses the original rule again.')+'</p>';
  }
  if(info.show&&ruleShown)$('.rb-bar i').style.width=(100*(1-time/info.show)).toFixed(1)+'%';
  const g=s.held!=null?t('夹持中','Holding'):s.closed?t('闭合','Closed'):t('张开','Open');
  const txt=t('夹爪 · ','Gripper · ')+g+'　'+t('高度 ','Height ')+Math.round(s.grip[2]*100)+' cm';
  if($('.rb-grip').textContent!==txt)$('.rb-grip').textContent=txt;
  $('.rb-grip').classList.toggle('hold',s.held!=null);
 }
 function render(now){
  if(!state||!renderer)return;
  const s=state;
  s.bodies.forEach((b,i)=>{const g=arm[i];g.position.set(b[0],b[1],b[2]);g.quaternion.set(b[4],b[5],b[6],b[3])});
  for(const mesh of Object.values(itemMesh))mesh.visible=false;
  for(const it of s.items){
   const m=itemFor(it[0]);m.visible=true;
   m.position.set(it[1],it[2],it[3]);m.quaternion.set(it[5],it[6],it[7],it[4]);
   m.material.emissiveIntensity=s.flash===it[0]?(Math.sin(now/1000*Math.PI*4)>0?.85:.05):0;
  }
  beltTex.offset.x=-((s.travel??s.time*info.speed)/.1%1);
  // projection: cast straight down from the grasp point
  const palm=arm.byName.palm,grip=new THREE.Vector3(...s.grip);
  const rc=ray();rc.set(grip.clone().add(new THREE.Vector3(0,0,-.001)),new THREE.Vector3(0,0,-1));
  const heldMesh=s.held!=null?itemMesh[s.held]:null;
  const hit=rc.intersectObjects(pickables.filter(p=>p.visible&&p!==heldMesh),false)[0];
  const ground=hit?hit.point:new THREE.Vector3(grip.x,grip.y,0);
  // is a part between the open fingers?
  let between=false;
  const inv=palm.quaternion.clone().invert();
  for(const it of s.items){
   const local=new THREE.Vector3(it[1],it[2],it[3]).sub(palm.position).applyQuaternion(inv);
   if(Math.abs(local.x)<s.open/2-.019&&Math.abs(local.y)<.023&&local.z>.06&&local.z<.106)between=true;
  }
  const color=s.held!=null?'#fbbf24':between?'#34d399':'#22d3ee';
  marker.userData.mat.color.set(color);laser.material.color.set(color);
  marker.position.set(ground.x,ground.y,ground.z+.002);
  footprint.rotation.z=s.psi;
  footprint.children.forEach(b=>b.position.set(b.userData.side*(s.open/2+.006),0,0));
  const tip=grip.clone();tip.z-=.02;
  laser.geometry.setFromPoints([tip,ground]);laser.computeLineDistances();
  ghost.position.set(...s.target);ghost.visible=input.drag!==null;
  // wrist camera rides on the palm, looking along the tool axis
  const toWorld=v=>v.applyQuaternion(palm.quaternion).add(palm.position);
  camWrist.position.copy(toWorld(new THREE.Vector3(0,.036,.028)));
  camWrist.up.copy(new THREE.Vector3(0,1,0).applyQuaternion(palm.quaternion));
  camWrist.lookAt(toWorld(new THREE.Vector3(0,0,.17)));
  updateHud();
  // three views in one canvas
  renderer.setScissor(0,0,W,H);renderer.clear();
  renderer.shadowMap.needsUpdate=true;
  renderer.setViewport(0,0,MW,H);renderer.setScissor(0,0,MW,H);renderer.render(scene,camMain);
  laser.visible=false;
  renderer.setViewport(MW,H-WRIST_H,SW,WRIST_H);renderer.setScissor(MW,H-WRIST_H,SW,WRIST_H);renderer.render(scene,camWrist);
  laser.visible=true;
  renderer.setViewport(MW,H-WRIST_H-TOP_H,SW,TOP_H);renderer.setScissor(MW,H-WRIST_H-TOP_H,SW,TOP_H);renderer.render(scene,camTop);
 }
 function end(m){
  if(ended)return;ended=true;
  const r=m.report;
  log('robot-report',{report:r,events:m.events});
  const ok=v=>v?'✓':'×';
  if(shift){
   const metrics={};
   if(r.n)metrics[t('正确放置','Placed correctly')]=r.correct+' / '+r.n;
   const labels={first:t('首批红块','First red'),second:t('黄块','Yellow'),repeat:t('回忆首批','Recall'),
    rush:t('蓝色急单','Rush order'),park:t('先暂存','Park first'),recover:t('先取回暂存件','Resume parked first'),
    original:t('原单红块合计','Red total'),extra:t('多余步骤','Extra moves')};
   if(level===8)metrics[t('复现步骤','Steps matched')]=r.checks.filter(c=>c.ok).length+' / 5';
   else for(const c of r.checks)metrics[labels[c.kind]]=(c.expected!=null?c.actual+' / '+c.expected+'  ':'')+ok(c.ok);
   if(r.parkDelay!=null)metrics[t('打断至暂存','Interrupt to park')]=r.parkDelay.toFixed(1)+' s';
   metrics[t('提起 / 闭爪','Lifts / closes')]=r.lifts+' / '+r.attempts;
   metrics[t('用时','Time')]=r.seconds.toFixed(1)+' / '+r.limit+' s';
   return finish(r.score,metrics,r.pass_);
  }
  const names={reroute:t('改放临时箱','Temp bin'),hold:t('听清箱位再松手','Held until told'),resume:t('下一件恢复原规则','Next uses old rule'),flash:t('先拿闪光件','Flashed part first')};
  const metrics={
   [t('分拣正确','Sorted correctly')]:r.correct+' / '+r.n,
   [t('错箱 · 漏件 · 掉落 · 未处理','Wrong · missed · dropped · left')]:[r.wrong,r.missed,r.dropped,r.pending].join(' · '),
   [t('用时','Time')]:r.seconds.toFixed(1)+' / '+r.limit+' s'
  };
  if(r.cue!=null){
   metrics[t('语音与记忆','Voice & memory')]=Math.round(r.cue*100)+'%';
   r.checks.forEach((c,i)=>{metrics[(i+1)+'. '+names[c.kind]]=ok(c.ok)});
  }
  metrics[t('判分依据','Scored from')]=t('MuJoCo 物体最终位置','Final MuJoCo object poses');
  finish(r.score,metrics,r.pass_);
 }
});
