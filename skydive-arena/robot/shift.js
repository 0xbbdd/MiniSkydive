// The ten-task suite shares the MJCF, inverse kinematics and contact solver with the reference game.
window.robotShift = function robotShift(Game,mj,scene){
  const L=scene.layout, step=Math.PI/4, colors=['red','green','blue','yellow'];
  const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
  const angleDiff=(a,b)=>a-b-Math.PI*Math.round((a-b)/Math.PI);
  const near=(a,b,r)=>Math.hypot(a[0]-b[0],a[1]-b[1])<r;
  const grid=Array.from({length:9},(_,i)=>[(i%3-1)*.16,-.214-Math.floor(i/3)*.104]);
  const park=[-.275,-.315], dock=[0,-.315], temp=[.372,-.253];

  function slotWalls(slots){
    let xml='';
    for(const {x,y,a} of slots){
      const c=Math.cos(a),s=Math.sin(a);
      for(const side of [-1,1]){
        for(const [u,v,w,h] of [[side*.044,0,.005,.08],[0,side*.075,.039,.005]]){
          xml+='<geom type="box" pos="'+[x+c*u-s*v,y+s*u+c*v,.014].join(' ')+
            '" size="'+w+' '+h+' .014" euler="0 0 '+a+'" contype="1" conaffinity="6"/>';
        }
      }
    }
    return xml;
  }
  function plan(level,seed){
    let s=seed||1;
    const pick=n=>{s=(Math.imul(1664525,s)+1013904223)>>>0;return Math.floor(s/4294967296*n)};
    function shuffle(a){
      for(let i=a.length-1;i;i--){const j=pick(i+1);[a[i],a[j]]=[a[j],a[i]]}
      return a;
    }
    const n=[0,1,3,4,3,3,4,3,4,2,3][level];
    const bars=level===7||level===8, bins=[1,2,3,6].includes(level);
    const palette=level===5?['red','yellow','blue']:level===9?['red','blue']:colors.slice(0,n);
    if(level===6)palette[3]=palette[0];
    const items=palette.map((color,i)=>({color,shape:bars?'bar':(level===3||level===6)&&i%2?'cyl':'box'}));
    const slots=level===7?[-.26,0,.26].map((x,i)=>({x,y:-.33,a:[2,0,1][i]*step,color:palette[i]})):[];
    const rules={},ids=shuffle(['A','B','C']);
    if(bins)[...new Set(palette)].forEach((c,i)=>rules[c]=level===1?'B':ids[i%3]);
    const order=shuffle(items.map((_,i)=>i));
    const sources=shuffle(items.map((_,i)=>[(i-(n-1)/2)*(n===4?.236:.30),L.belt_y]));
    if(level===3)for(const xy of sources){xy[0]+=(pick(41)-20)/1000;xy[1]+=(pick(31)-15)/1000}
    const targets=shuffle(level===8?[0,2,6,8]:grid.map((_,i)=>i));
    let demo=[];
    if([4,8,10].includes(level)){
      demo=order.map((item,j)=>({item,cell:targets[j],a:level===8?(j%2?0:2):0}));
      if(level===8)demo=[{item:order[0],cell:9,a:0},demo[1],demo[0],...demo.slice(2)];
    }
    const limit=[0,65,105,135,135,270,160,155,220,260,360][level];
    const red=level===5?2+pick(4):4+pick(2);
    const interrupt=1+pick(red-2);
    return {level,seed,items,rules,slots,sources,demo,order,red,interrupt,yellow:3+pick(4),
      template:bins?scene.xml:scene.flat.replace('@items@',slotWalls(slots)+'@items@'),
      cfg:{n,limit,speed:0,reroute:[],flash:null,show:null},changes:[]};
  }

  class Shift extends Game {
    constructor({level,seed,control,voice}){
      super(plan(level,seed),voice);
      this.mode=control;
      this.home=this.data.qpos.slice();this.homeCtrl=this.data.ctrl.slice();
      this.active=new Set();this.history=[];this.batches=[];this.shipments=[];this.misses=0;
      this.parked=false;this.recovered=false;this.grasps=0;this.attempts=0;this.travel=0;
      this.spawned=this.items.length;
      this.user={};this.wrist=0;
      this.demoIndex=0;
      this.info={...this.info,control,slots:this.slots,grid,temp,park,dock,sources:this.sources,
        suite:'shift-1',demoSteps:this.demo.length};
      this.log('shift-plan',{control,sources:this.sources,demo:this.demo,red:this.red,yellow:this.yellow,interrupt:this.interrupt});
      this.begin(this.demo.length?'demo':level===5?'red':level===9?'order':level===6?'line':level===7?'fit':'sort');
    }
    get elapsed(){return Math.max(0,this.t-(this.started??this.t))}
    get batch(){return ['red','yellow','repeat','order','rush','resume'].includes(this.phase)}
    get moving(){return this.phase==='line'||(this.level===10 && this.batch)}
    phaseTo(name,clip){
      this.phase=name;this.phaseTime=this.t;
      this.log('phase',{phase:name});
      if(clip)this.say(clip);
    }
    begin(name){
      const d=this.data;
      d.qpos.set(this.home);d.qvel.fill(0);d.ctrl.set(this.homeCtrl);d.qacc_warmstart.fill(0);
      this.target=[-.15,L.belt_y-.02,.30];this.psi=this.wrist=0;
      this.user={};this.active.clear();this.held=this.job=this.lost=null;this.closed=false;
      this.where=[];this.since=[];this.settled=[];this.picked=new Set();this.restock=[];
      this.phaseTo(name,({demo:this.level===8?'shift_copy':'shift_watch',red:'shift_red'+this.red,
        order:'shift_red'+this.red,replay:this.level===10?'shift_recall':'shift_go'})[name]);
      if(name!=='demo' && this.started==null)this.started=this.t;
      this.cfg.speed=this.moving ? .02 : 0;
      this.nextJob=this.t+1.5;this.nextPart=0;this.nextFeed=this.t+1;
      if(!this.moving){
        for(let i=0;i<this.items.length;i++){
          // The demonstration and the attempt start with different supply positions.
          const j=name==='demo'?(i+1)%this.items.length:i;
          this.feed(i,this.sources[j]);
        }
      }
      mj.mj_forward(this.model,d);
    }
    feed(i,[x,y]){
      const {q,v}=this.parts[i];
      this.data.qpos.set([x,y,L.belt_top+L.item+.002,1,0,0,0],q);
      this.data.qvel.set([this.cfg.speed,0,0,0,0,0],v);
      this.active.add(i);this.where[i]='belt';this.since[i]=this.t;this.settled[i]=null;
      this.log('spawn',{item:i,x,y});
    }
    retire(i){
      const {q,v}=this.parts[i];
      this.active.delete(i);this.picked.delete(i);
      this.data.qpos.set(this.home.subarray(q,q+7),q);this.data.qvel.fill(0,v,v+6);
      this.where[i]='out';this.settled[i]=null;
    }
    supply(){
      if(this.phase==='line'){
        this.cfg.speed=this.elapsed>=14 && this.elapsed<17?0:.02;
        if(this.nextPart<this.items.length && this.t>=this.nextFeed && ![...this.active].some(i=>this.where[i]==='belt' && this.position(i)[0]<-.29)){
          this.feed(this.nextPart++,[L.spawn_x,L.belt_y]);this.nextFeed=this.t+9;
        }
      }else if(this.batch){
        if(this.moving){
          const color=this.phase==='rush'?'blue':'red';
          const i=this.items.findIndex(x=>x.color===color);
          if(!this.active.has(i) && this.t>=this.nextFeed)this.feed(i,[-.41,L.belt_y]);
        }else{
          for(let i=0;i<this.items.length;i++)if(!this.active.has(i) && this.t>=this.restock[i])this.feed(i,this.sources[i]);
        }
      }
    }
    input(msg){
      if(this.report || this.phase==='demo')return;
      if(msg.submit){this.submit();return}
      if(msg.turn && !this.job){
        this.wrist+=Math.sign(msg.turn)*step;
        this.log('turn',{radians:this.wrist});
      }
      if(msg.action && !this.job){
        if(this.mode==='assist'){
          const {item,point}=msg.action;
          if(this.held==null && this.active.has(item))this.auto(item,null);
          else if(this.held!=null && point)this.auto(null,point);
        }else if(this.mode==='semi'){
          this.auto(null,this.target.slice(0,2));
        }
      }
      this.user=msg;this.received=this.t;
    }
    auto(item,point){
      this.job={item,point,drop:this.held!=null,phase:'move',since:this.t};
      this.log('cycle',{item,point,drop:this.job.drop});
    }
    // Only command the motors. The approach, lift and release use ordinary MuJoCo contacts.
    drive(){
      let cmd=this.t-this.received<.6?this.user:{};
      const raw=this.mode==='manual' && this.phase!=='demo';
      let [vx,vy,vz]=cmd.v||[0,0,0],drag=cmd.drag,grip=raw?cmd.grip:this.held!=null;
      if(!raw)vz=0;
      if(this.mode==='assist'){vx=vy=0;drag=null}
      let slow=cmd.slow;
      const job=this.job;
      if(job){
        const {item,point,drop,phase}=job;
        slow=false;vx=vy=0;
        if(item!=null && !this.active.has(item)){this.job=null;return}
        const goal=item!=null?this.position(item):point;
        if(phase!=='up' && phase!=='contact')job.xy=[goal[0],goal[1]];
        drag=job.xy;
        const overBelt=Math.abs(drag[1]-L.belt_y)<.10;
        const low=drop?(overBelt ? .18 : (this.phase==='sort'||this.phase==='line' ? .093 : .066)):
          item!=null?clamp(goal[2]-.003,.022,.18):overBelt ? .122 : .022;
        const z=phase==='move'||phase==='up' ? .253 : low;
        vz=clamp((z-this.target[2])/.0022,-1,1);
        grip=phase==='contact'||phase==='up'?!drop:drop;
        const advance=p=>{job.phase=p;job.since=this.t};
        if(phase==='move' && near(this.target,drag,.003) && Math.abs(this.target[2]-z)<.005 && this.t-job.since>.13)advance('down');
        if(phase==='down' && Math.abs(this.target[2]-low)<.004 && this.t-job.since>.35)advance('contact');
        if(phase==='contact' && this.t-job.since>.32)advance('up');
        if(phase==='up' && this.target[2]>.25 && this.t-job.since>.25){
          this.job=null;
          if(!drop && this.held==null)this.log('empty');
          if(this.phase==='demo')this.demoComplete(drop);
        }
        if(this.t-job.since>3.5){this.job=null;this.log('blocked')}
      }
      const yaw=clamp(angleDiff(this.wrist,this.psi)/.016,-1,1);
      this.commands={drag,v:[vx,vy,vz],grip,yaw,slow};
      this.lastInput=this.t;
      if(grip && !this.closed && this.phase!=='demo')this.attempts++;
      super.control();
    }
    grasp(){
      if(!this.closed && this.held==null)return;
      const contact=this.contacts();
      if(this.held!=null){
        if(contact[this.held]===3)this.lost=null;
        else if(this.lost==null)this.lost=this.t;
        else if(this.t-this.lost>.1){
          const i=this.held;this.log('release',{item:i});
          this.held=this.lost=null;
        }
      }
      const i=contact.indexOf(3);
      if(this.held==null && i>=0){
        this.held=i;this.liftZ=this.position(i)[2];this.lifted=false;
        this.log('grasp',{item:i});
      }
      if(this.held!=null && !this.lifted && this.position(this.held)[2]>this.liftZ+.018){
        const id=this.held;
        this.lifted=true;this.picked.add(id);
        if(this.phase!=='demo')this.grasps++;
        this.log('lift',{item:id});
        if(this.phase==='order' && this.items[id].color==='red' && this.shipments.filter(x=>x.color==='red').length>=this.interrupt){
          this.interrupted=id;this.interruptTime=this.t;
          this.phaseTo('rush','shift_rush');
        }
      }
    }
    orientation(i){
      const a=this.parts[i].q+3,q=this.data.qpos;
      return Math.atan2(2*(q[a]*q[a+3]+q[a+1]*q[a+2]),1-2*(q[a+2]**2+q[a+3]**2));
    }
    destination(cell){return cell===9?temp:grid[cell]}
    demoComplete(drop){
      if(drop){
        this.demoIndex++;
        this.nextJob=this.t+.42;
        if(this.demoIndex===this.demo.length)this.nextJob=this.t+2;
      }else this.nextJob=this.t+.18;
    }
    demoTick(){
      if(this.job||this.t<this.nextJob)return;
      const move=this.demo[this.demoIndex];
      if(!move){
        this.log('demo-end',{moves:this.demoIndex});
        this.begin(this.level===10?'order':'replay');
        return;
      }
      if(this.held==null){
        this.wrist=0;
        this.auto(move.item,null);
      }else{
        this.wrist=move.a*step;
        this.auto(null,this.destination(move.cell));
      }
    }
    classify(i){
      if(this.held===i)return 'held';
      const p=this.position(i);
      if(p[2]<.09){
        if(this.phase==='demo'||this.phase==='replay'){
          if(this.level===8 && near(p,temp,.07))return 9;
          const j=grid.findIndex(([x,y])=>Math.abs(x-p[0])<.076 && Math.abs(y-p[1])<.052);
          if(j>=0)return j;
        }else if(this.phase==='fit'){
          const j=this.slots.findIndex(s=>near(p,[s.x,s.y],.035));
          if(j>=0 && p[2]<.038)return j;
        }else if(this.batch){
          if(near(p,dock,.101))return 'ship';
          if(this.level!==5 && near(p,park,.091))return 'park';
        }
      }
      const w=super.classify(i);
      return !['sort','line'].includes(this.phase) && ['A','B','C'].includes(w)?'dropped':w;
    }
    settle(i,w){
      const color=this.items[i].color;
      if(w==='missed'){
        this.misses++;
        if(this.batch){
          this.retire(i);
          this.nextFeed=this.t+.7;
          this.restock[i]=this.nextFeed;
        }
        this.log('missed',{item:i});
      }
      if(this.phase==='demo'){
        if(typeof w==='number')this.log('shown',{item:i,cell:w,a:this.orientation(i)});
        return;
      }
      if(this.batch && this.picked.has(i)){
        if(w==='park' && this.phase==='rush' && i===this.interrupted && !this.parked){
          this.parked=true;this.parkTime=this.t;
          this.log('park',{item:i,delay:this.t-this.interruptTime});
        }
        if(w==='ship'){
          const ev={item:i,color,phase:this.phase,parked:this.parked};
          if(this.phase==='resume' && !this.shipments.some(x=>x.phase==='resume'))
            this.recovered=this.resumeFromPark && i===this.interrupted;
          this.shipments.push(ev);this.log('ship',ev);
          this.retire(i);this.restock[i]=this.nextFeed=this.t+.52;
        }
      }else if(this.picked.has(i) && w!=='belt'){
        const ev={item:i,where:w,a:this.orientation(i)};
        this.history.push(ev);this.log('place',ev);
      }
    }
    observe(){
      for(const i of this.active){
        const w=this.classify(i);
        if(w!==this.where[i]){
          this.where[i]=w;this.since[i]=this.t;this.settled[i]=null;
        }else if(this.t-this.since[i]>.33 && this.settled[i]!==w && w!=='air' && w!=='held'){
          this.settled[i]=w;
          this.settle(i,w);
        }
      }
    }
    get canSubmit(){
      if(!this.batch && this.phase!=='replay' && !this.history.length)return false;
      if(this.phase==='demo'||this.phase==='order'||this.held!=null||this.job||this.t-this.phaseTime<.65)return false;
      return ![...this.active].some(i=>this.picked.has(i) && this.settled[i]==null);
    }
    submit(){
      if(!this.canSubmit)return;
      this.log('submit',{phase:this.phase});
      if(this.batch)this.batches.push(this.phase);
      if(this.phase==='red')this.phaseTo('yellow','shift_yellow'+this.yellow);
      else if(this.phase==='yellow')this.phaseTo('repeat','shift_repeat');
      else if(this.phase==='rush'){
        this.resumeFromPark=this.parked && this.settled[this.interrupted]==='park';
        if(this.level===10)for(const i of this.active)if(this.items[i].color==='blue')this.retire(i);
        this.phaseTo('resume','shift_back');
      }else if(this.phase==='resume' && this.level===10)this.begin('replay');
      else this.finish('done');
    }
    tick(){
      if(this.report)return;
      if(this.phase==='demo')this.demoTick();
      this.supply();this.travel+=this.cfg.speed*.01;
      this.drive();
      for(let k=0;k<scene.steps;k++)mj.mj_step(this.model,this.data);
      this.grasp();
      this.observe();
      while(this.pending.length && this.pending[0].at<=this.t+1e-9){
        const {at,...ev}=this.pending.shift();this.log('voice',ev);
      }
      if(this.phase==='demo'){
        if(this.t>65)throw Error('Demonstration timed out');
        return;
      }
      if(['sort','line','fit'].includes(this.phase)){
        const resolved=this.items.every((_,i)=>this.phase==='fit'?typeof this.settled[i]==='number':
          ['A','B','C','missed'].includes(this.settled[i]));
        if(resolved && !this.job && this.held==null){
          this.endAt??=this.t+.6;
          if(this.t>=this.endAt)this.finish('done');
        }else this.endAt=null;
      }
      if(this.elapsed>=this.cfg.limit && !this.report)this.finish('time');
    }
    finish(reason){
      const {level,seed,items,mode}=this,checks=[],rows=[];
      const check=(kind,ok,fields={})=>checks.push({kind,ok:!!ok,...fields});
      const aligned=(i,a)=>Math.abs(angleDiff(this.orientation(i),a))<=.285;
      if(this.demo.length){
        for(let i=0;i<items.length;i++){
          const target=this.demo.find(m=>m.item===i && m.cell!==9);
          const placed=this.phase==='replay' && this.settled[i]===target.cell && this.picked.has(i);
          rows.push({item:i,expected:target.cell,where:this.settled[i],ok:placed && (level!==8||aligned(i,target.a*step))});
        }
        if(level===8){
          this.demo.forEach(({item,cell,a},j)=>{
            const ev=this.history[j];
            check('move',ev && ev.item===item && ev.where===cell && Math.abs(angleDiff(ev.a,a*step))<=.285,{step:j+1,item,cell,a});
          });
          if(this.history.length>this.demo.length)check('extra',false);
        }
      }else if([1,2,3,6,7].includes(level)){
        items.forEach(({color},i)=>{
          const expected=level===7?i:this.rules[color];
          const where=this.settled[i];
          rows.push({item:i,expected,where,ok:where===expected && this.picked.has(i) && (level!==7||aligned(i,this.slots[i].a))});
        });
      }
      const batch=(kind,phases,color,n)=>{
        const moves=this.shipments.filter(x=>phases.includes(x.phase));
        check(kind,this.batches.includes(phases.at(-1)) && moves.length===n && moves.every(x=>x.color===color),
          {expected:n,actual:moves.length,color,wrong:moves.filter(x=>x.color!==color).length});
      };
      if(level===5){
        batch('first',['red'],'red',this.red);batch('second',['yellow'],'yellow',this.yellow);
        batch('repeat',['repeat'],'red',this.red);
      }
      if(level>=9){
        check('park',this.parked && this.shipments.filter(x=>x.phase==='rush').every(x=>x.parked));
        batch('rush',['rush'],'blue',2);
        check('recover',this.recovered);
        batch('original',['order','resume'],'red',this.red);
      }
      const correct=rows.filter(r=>r.ok).length;
      const acc=rows.length?correct/rows.length:0;
      const memory=checks.length?checks.filter(c=>c.ok).length/checks.length:0;
      const quality=level===8 ? .4*acc+.6*memory : level===10 ? .5*(memory+acc) : checks.length?memory:acc;
      const limit=this.cfg.limit,seconds=Math.min(limit,this.elapsed);
      const score=Math.round((900+100*clamp(2*(1-seconds/limit),0,1))*quality);
      const passed=score>=700 && checks.every(c=>c.ok) && (rows.length===0||acc>=(level===6 ? .75 : 1)) &&
        (!this.demo.length||reason==='done');
      this.report={level,seed,control:mode,reason,score,pass_:passed,seconds:+seconds.toFixed(2),limit,
        correct,n:rows.length,items:rows,checks,history:this.history,shipments:this.shipments,
        attempts:this.attempts,lifts:this.grasps,missed:this.misses,
        parkDelay:this.parked?+(this.parkTime-this.interruptTime).toFixed(2):null};
      this.log('end',{score,passed,reason});
    }
    state(){
      const s=super.state();
      s.items=s.items.filter(([i])=>this.active.has(i));
      return {...s,phase:this.phase,time:this.elapsed,phaseTime:this.t-this.phaseTime,busy:this.job?.phase||null,
        speed:this.cfg.speed,travel:this.travel||0,canSubmit:this.canSubmit,
        demoIndex:this.demoIndex,angle:Math.round(this.psi*180/Math.PI),
        parked:this.parked,red:this.phase==='red'||this.phase==='order'?this.red:null,
        yellow:this.phase==='yellow'?this.yellow:null};
    }
  }
  return async m=>new Shift(m);
};
