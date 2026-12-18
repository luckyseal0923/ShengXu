const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../web/recording-protection.js'),'utf8');
async function flush(){for(let i=0;i<12;i++)await Promise.resolve();}
function timers(){
  let now=100000,id=0;
  const tasks=new Map();
  return {tasks,now:()=>now,setTimeout(fn,delay){tasks.set(++id,{at:now+delay,fn});return id},clearTimeout(id){tasks.delete(id)},
    async advance(ms){const end=now+ms;await flush();for(let n=0;n<1000;n++){
      const next=[...tasks].sort((a,b)=>a[1].at-b[1].at).find(([,t])=>t.at<=end);
      if(!next)break;now=next[1].at;tasks.delete(next[0]);next[1].fn();await flush();
    }now=end;await flush();}};
}
function sentinel(){return {released:false,count:0,events:{},addEventListener(k,fn){this.events[k]=fn},
  release(){this.count++;this.released=true;this.events.release?.();return Promise.resolve()},
  expire(){this.released=true;this.events.release?.()}};}
function setup(request){
  const fields={},events={},clock=timers(),locks=[],calls=[];
  const field=id=>fields[id]??={hidden:true,disabled:false,textContent:'',dataset:{},addEventListener(k,fn){this[k]=fn}};
  const recorder={state:'recording'},track={readyState:'live',enabled:true,muted:false,events:{},stops:0,
    addEventListener(k,fn){this.events[k]=fn},removeEventListener(k){delete this.events[k]},stop(){this.stops++}};
  const stream={getAudioTracks:()=>[track]};
  const context=vm.createContext({document:{visibilityState:'visible',getElementById:field,addEventListener(k,fn){events[k]=fn}},
    window:{addEventListener(k,fn){events[k]=fn}},navigator:{wakeLock:{request:kind=>{calls.push(kind);const lock=sentinel();locks.push(lock);return request ? request(lock) : Promise.resolve(lock)}}},
    setTimeout:clock.setTimeout,clearTimeout:clock.clearTimeout});
  const protection=vm.runInContext(source+'\nrecordingProtection;',context);
  const probe=async()=>({input:{text:'音訊持續傳送',kind:'good'},connection:{text:'伺服器已回應',kind:'good'}});
  return {protection,context,field,events,clock,locks,calls,recorder,track,stream,probe,
    async visibility(value){context.document.visibilityState=value;events.visibilitychange();await flush()}};
}
test('recording acquires screen lock and ending releases it without stopping the mic',async()=>{
  const x=setup();x.protection.start(x.recorder,x.stream,x.probe);await flush();
  assert.deepEqual(x.calls,['screen']);assert.match(x.field('screenWakeStatus').textContent,/已保持/);
  x.recorder.state='inactive';x.protection.stop();await flush();
  assert.equal(x.locks[0].count,1);assert.equal(x.track.stops,0);
  assert.equal(x.field('recordingProtection').hidden,true);assert.deepEqual(Object.keys(x.track.events),[]);
});
test('missing or denied wake lock remains advisory and a retry can succeed',async()=>{
  const x=setup();delete x.context.navigator.wakeLock;
  assert.doesNotThrow(()=>x.protection.start(x.recorder,x.stream,x.probe));await flush();
  assert.match(x.field('screenWakeStatus').textContent,/不支援/);assert.equal(x.recorder.state,'recording');
  x.context.navigator.wakeLock={request:()=>Promise.reject(Error('not allowed'))};
  await x.protection.check();assert.match(x.field('screenWakeStatus').textContent,/未允許/);
  const lock=sentinel();x.context.navigator.wakeLock.request=()=>Promise.resolve(lock);
  await x.protection.check();assert.match(x.field('screenWakeStatus').textContent,/已保持/);
  x.protection.stop();assert.equal(lock.count,1);
});
test('returning to foreground reacquires and rechecks once',async()=>{
  const x=setup();let checked=0;x.protection.start(x.recorder,x.stream,async()=>{checked++;return x.probe()});await flush();
  await x.visibility('hidden');assert.equal(x.locks[0].count,1);
  x.context.document.visibilityState='visible';x.events.visibilitychange();await x.protection.check();
  assert.equal(x.calls.length,2);assert.equal(checked,1);
  assert.match(x.field('recordingInputStatus').textContent,/音訊持續/);
  assert.match(x.field('recordingConnectionStatus').textContent,/伺服器已回應/);
  x.protection.stop();
});
test('a late wake-lock grant after stop is released and cannot update the next meeting',async()=>{
  const pending=[],x=setup(lock=>new Promise(resolve=>pending.push(()=>resolve(lock))));
  x.protection.start(x.recorder,x.stream,x.probe);x.protection.stop();
  x.protection.start(x.recorder,x.stream,x.probe);pending[1]();await flush();
  pending[0]();await flush();
  assert.equal(x.locks[0].count,1);assert.equal(x.locks[1].count,0);
  assert.match(x.field('screenWakeStatus').textContent,/已保持/);
  x.protection.stop();assert.equal(x.locks[1].count,1);
});
test('system release reports accurately without looping requests',async()=>{
  const x=setup();x.protection.start(x.recorder,x.stream,x.probe);await flush();
  x.locks[0].expire();await flush();
  assert.match(x.field('screenWakeStatus').textContent,/系統解除/);assert.equal(x.calls.length,1);
  await x.protection.check();assert.equal(x.calls.length,2);x.protection.stop();
});
test('ended or muted microphone overrides a stale positive probe',async()=>{
  const x=setup();x.protection.start(x.recorder,x.stream,x.probe);
  x.track.muted=true;await x.protection.check();
  assert.match(x.field('recordingInputStatus').textContent,/暫停/);
  x.track.readyState='ended';await x.protection.check();
  assert.match(x.field('recordingInputStatus').textContent,/已中斷/);assert.equal(x.track.stops,0);
  x.protection.stop();
});
test('a slow probe times out without interrupting recording; a stopped probe cannot update UI',async()=>{
  const x=setup();let resolve;
  x.protection.start(x.recorder,x.stream,()=>new Promise(r=>resolve=r));
  const pending=x.protection.check();await x.clock.advance(4000);await pending;
  assert.match(x.field('recordingConnectionStatus').textContent,/無法確認/);
  assert.equal(x.recorder.state,'recording');
  const next=x.protection.check();x.protection.stop();await next;
  resolve({connection:{text:'late result',kind:'good'}});await flush();
  assert.notEqual(x.field('recordingConnectionStatus').textContent,'late result');
  assert.equal(x.clock.tasks.size,0);
});
test('back-forward cache return replaces a stale in-flight check and reacquires lock',async()=>{
  const x=setup();let checks=0;
  x.protection.start(x.recorder,x.stream,()=>++checks===1 ? new Promise(()=>{}) : x.probe());await flush();
  const old=x.protection.check();x.events.pagehide({persisted:true});await old;
  x.events.pageshow();await flush();
  assert.equal(checks,2);assert.equal(x.calls.length,2);
  assert.match(x.field('recordingConnectionStatus').textContent,/伺服器已回應/);
  x.protection.stop();
});

const live=fs.readFileSync(path.join(__dirname,'../web/live.js'),'utf8');
const probeSource=live.slice(live.indexOf('function checkLiveConnection('),live.indexOf('$("backLive").onclick'));
function liveSetup(options={}){
  const clock=timers(),track={readyState:'live',enabled:true,muted:false},recorder={state:'recording'};
  const socket={readyState:1,sent:[],send(value){this.sent.push(value)}},audio={state:'running',resumed:0,resume(){this.resumed++;this.state='running';return Promise.resolve()}};
  const c={meeting:{id:'one'},running:true,ready:true,canCheck:true,ws:socket,audio,lastPCM:clock.now()-10000,...options};
  class ClockDate extends Date {static now(){return clock.now()}}
  const ctx=vm.createContext({capture:c,Date:ClockDate,WebSocket:{OPEN:1},setTimeout:clock.setTimeout,clearTimeout:clock.clearTimeout});
  vm.runInContext(probeSource,ctx);
  return {clock,track,recorder,socket,audio,c,ctx,stream:{getAudioTracks:()=>[track]},
    ack(){c.lastHealthy=clock.now();c.health.finish(true)}};
}
test('a half-open socket is not declared healthy without a server acknowledgement',async()=>{
  const x=liveSetup();const pending=x.ctx.checkLiveConnection(x.c);
  assert.deepEqual(x.socket.sent,['check']);await x.clock.advance(1800);
  assert.equal(await pending,false);assert.equal(x.recorder.state,'recording');
});
test('health checks deduplicate and reuse only a recent acknowledged connection',async()=>{
  const x=liveSetup();const a=x.ctx.checkLiveConnection(x.c),b=x.ctx.checkLiveConnection(x.c);
  assert.equal(a,b);x.ack();assert.equal(await a,true);
  assert.equal(await x.ctx.checkLiveConnection(x.c),true);assert.equal(x.socket.sent.length,1);
  x.socket.readyState=3;assert.equal(await x.ctx.checkLiveConnection(x.c),false);
});
test('an older server receives no unsupported health message',async()=>{
  const x=liveSetup({canCheck:false});assert.equal(await x.ctx.checkLiveConnection(x.c),null);
  assert.equal(x.socket.sent.length,0);
});
test('foreground check resumes audio and verifies a fresh PCM frame plus server response',async()=>{
  const x=liveSetup();x.audio.state='interrupted';
  const pending=x.ctx.checkLiveRecording('one',x.stream,x.recorder);await flush();
  x.c.lastPCM=x.clock.now();x.ack();const result=await pending;
  assert.equal(x.audio.resumed,1);assert.equal(result.input.kind,'good');assert.equal(result.connection.kind,'good');
});
test('a live track with stalled PCM is reported as unconfirmed even if the socket responds',async()=>{
  const x=liveSetup();const pending=x.ctx.checkLiveRecording('one',x.stream,x.recorder);await flush();
  x.ack();await x.clock.advance(2300);const result=await pending;
  assert.equal(result.input.kind,'warn');assert.equal(result.connection.kind,'good');
});
test('a lost relay is reported without starting a replacement timeline',async()=>{
  const x=liveSetup({running:false});const result=await x.ctx.checkLiveRecording('one',x.stream,x.recorder);
  assert.equal(result.connection.kind,'warn');assert.equal(x.recorder.state,'recording');assert.equal(x.socket.sent.length,0);
});
