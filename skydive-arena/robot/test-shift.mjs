// Drive each task with player inputs. The test driver reads state but never writes object poses.
import assert from 'node:assert/strict';
globalThis.window=globalThis;
for(const file of ['mujoco-bundle','scene','simulation','shift'])await import('./'+file+'.js');
const {default:load}=await import('data:text/javascript;base64,'+Buffer.from(robotEngine.js.replaceAll('import.meta.url',JSON.stringify(import.meta.url))).toString('base64'));
const mj=await load({wasmBinary:Buffer.from(robotEngine.wasm,'base64')});
const create=robotSimulation(mj,robotScene,robotShift);
const modes=['assist','semi','manual'];
const seed=Number(process.argv[2]||7);
async function play(level,control,error=false){
 const g=await create({level,control,seed});
 let grip=0,angle=0;
 const send=o=>g.input({t:'in',grip,...o});
 const run=(ticks,o={})=>{
   for(let k=0;k<ticks && !g.report;k++){
     if(k%5===0)send(typeof o==='function'?o():o);
     g.tick();
   }
 };
 const until=(fn,n=900)=>{
   while(!fn() && n-->0 && !g.report)run(1);
   assert.ok(fn()||g.report,'timeout '+g.phase);
 };
 function turn(a){
   while(angle!==a){const d=Math.sign(a-angle);send({turn:d});angle+=d}
   run(120);
 }
 function action(i,point){
   const drop=i==null;
   const aim=()=>drop?point:[g.position(i)[0]+g.cfg.speed*(control==='semi'?.67:.12),g.position(i)[1]];
   if(control!=='assist')run(160,()=>({drag:aim()}));
   if(control==='manual'){
     const low=drop?(level<=3||level===6?.095:.068):g.position(i)[2]-.003;
     run(130,()=>({drag:aim(),v:[0,0,Math.max(-1,Math.min(1,(low-g.target[2])/.011))]}));
     grip=drop?0:1;
     run(34,{drag:aim()});run(85,{v:[0,0,1]});
   }else{
     send({action:{item:i,point}});
     until(()=>!g.job);
   }
   run(20);
   assert.equal(g.held,i,'failed '+(drop?'release':'pickup '+i));
 }
 function submit(){
   until(()=>g.canSubmit);send({submit:true});run(60);
 }
 function batch(color,n){
   const i=g.items.findIndex(it=>it.color===color);
   for(let j=0;j<n;j++){
     until(()=>g.active.has(i));run(25);
     action(i);
     action(null,g.info.dock);
   }
 }
 try{
   until(()=>g.phase!=='demo',7000);
   const shown=g.events.filter(e=>e.type==='shown');
   assert.equal(shown.length,g.demo.length);
   shown.forEach((e,i)=>{
     const m=g.demo[i];
     assert.equal(e.cell,m.cell);assert.equal(e.item,m.item);
     assert.ok(Math.abs(Math.sin(e.a-m.a*Math.PI/4))<.15);
   });
   run(60);
   if(level===5){
     batch('red',g.red);submit();batch('yellow',g.yellow);submit();batch('red',g.red+(error?1:0));submit();
   }else if(level>=9){
     batch('red',g.interrupt);
     const i=g.items.findIndex(it=>it.color==='red');
     until(()=>g.active.has(i));run(20);action(i);
     assert.equal(g.phase,'rush');action(null,g.info.park);
     batch('blue',error?1:2);submit();batch('red',g.red-g.interrupt);submit();
   }
   if(g.demo.length){
     for(const m of error?g.demo.slice(1):g.demo){
       if(angle)turn(0);
       action(m.item);
       if(m.a)turn(m.a);
       action(null,g.destination(m.cell));
     }
     submit();
   }else if(!g.report){
     for(let i=0;i<g.items.length;i++){
       until(()=>g.active.has(i),1600);run(25);
       if(angle)turn(0);
       action(i);
       const slot=g.slots[i];
       if(slot)turn(Math.round(slot.a/(Math.PI/4)));
       action(null,slot?[slot.x,slot.y]:[g.info.layout.bin_x['ABC'.indexOf(g.rules[g.items[i].color])],-.36]);
     }
     until(()=>g.report,150);
   }
   console.log(level,control,error?'negative':'normal',g.report.score,g.report.seconds);
   if(error){
     assert.ok(!g.report.pass_);
     assert.ok(g.report.checks.some(c=>!c.ok));
     if(level===8)assert.equal(g.report.correct,g.report.n);
   }else assert.ok(g.report.pass_ && g.report.score>=900);
 }catch(e){
   process.exitCode=1;
   console.log('FAIL',level,control,e.message,JSON.stringify(g.report||[g.t,g.state().grip,g.state().items,g.events.slice(-4)]));
 }finally{g.dispose()}
}
for(const c of modes)for(const l of [1,2,3,4,5,6,7,8,9,10])if(!process.argv[3]||process.argv.slice(3).includes(String(l)))await play(l,c);

if(!process.argv[3])for(const l of [5,8,9])await play(l,'assist',true);
