const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {RecordingQualityEstimate}=require('../web/quality-worker.js');

const rate=16000,size=4096;
function random(index,seed=1) {
  let n=Math.imul(index+seed*773,0x45d9f3b);n=Math.imul(n^(n>>>16),0x45d9f3b);
  return ((n^(n>>>16))>>>0)/2147483648-1;
}
function wave(at,fn) {
  const end=Math.round(at*rate);
  return Float32Array.from({length:size},(_,i)=>fn(end-size+i));
}
function spectrum(flat=false) {
  const result=new Float32Array(size/2).fill(flat ? -48 : -120);
  if(!flat) for(let hz=200;hz<2000;hz+=200) result[Math.round(hz*size/rate)]=-25;
  return result;
}
function feed(estimate,start,end,fn,flat=false,reference=null) {
  let result;
  for(let at=start;at<=end;at+=.125) result=estimate.update({samples:wave(at,fn),rate,at,
    frequencies:Math.round(at*8)%4===0 ? spectrum(flat) : null,
    reference:reference ? wave(at,reference) : null,referenceRate:rate});
  return result;
}

test('silence remains quiet; unknown echo is never presented as a clean room',()=>{
  const estimate=new RecordingQualityEstimate();
  const result=feed(estimate,0,4,()=>0);
  assert.equal(result.level,'quiet');assert.equal(result.noise,'low');assert.equal(result.echo,'unknown');
});
test('persistent broadband noise is flagged and a later quiet environment recovers',()=>{
  const estimate=new RecordingQualityEstimate();
  assert.equal(feed(estimate,0,4,i=>random(i)*.12,true).noise,'high');
  assert.equal(feed(estimate,4.125,10,i=>random(i)*.0001,true).noise,'low');
});
test('continuous voiced audio without a quiet sample does not become a noise warning',()=>{
  const estimate=new RecordingQualityEstimate();
  const result=feed(estimate,0,10,i=>.1*Math.sin(2*Math.PI*i*200/rate));
  assert.equal(result.level,'normal');assert.equal(result.noise,'observing');
});
test('persistent clipping warns, and a brief isolated peak does not leave a warning',()=>{
  const estimate=new RecordingQualityEstimate();
  feed(estimate,0,2,()=>0);
  assert.equal(feed(estimate,2.125,3,()=>1).level,'clipping');
  assert.equal(feed(estimate,3.125,6,()=>0).level,'quiet');
  const clean=new RecordingQualityEstimate();
  clean.update({samples:wave(.125,i=>i%size===1 ? 1 : 0),rate,at:.125});
  assert.notEqual(clean.update({samples:new Float32Array(size),rate,at:.25}).level,'clipping');
});
test('known delayed playback produces a sustained suspected echo; unrelated playback does not',()=>{
  const reference=i=>random(i,7)*.2;
  const estimate=new RecordingQualityEstimate();
  const result=feed(estimate,1,5,i=>reference(i-2480)*.5+random(i,9)*.003,true,reference);
  assert.equal(result.echo,'suspected');
  assert.equal(feed(new RecordingQualityEstimate(),1,5,i=>random(i,31)*.1,true,reference).echo,'not-observed');
  estimate.clearReference();
  assert.equal(feed(estimate,5.125,6,()=>0).echo,'unknown');
});
test('a periodic reference has ambiguous delays and is not called echo',()=>{
  const tone=i=>.2*Math.sin(2*Math.PI*200*i/rate);
  const result=feed(new RecordingQualityEstimate(),1,4,i=>tone(i-2480),false,tone);
  assert.notEqual(result.echo,'suspected');
});
test('echo mixed with unrelated sound still needs repeated consistent reference matches',()=>{
  const reference=i=>random(i,7)*.2;
  const result=feed(new RecordingQualityEstimate(),1,6,
    i=>reference(i-2480)*.5+random(i,37)*.14,true,reference);
  assert.equal(result.echo,'suspected');
});
test('history and raw reference memory remain bounded; invalid frames fail without results',()=>{
  const estimate=new RecordingQualityEstimate();
  feed(estimate,0,200,()=>0);
  assert.ok(estimate.history.length<=100);assert.equal(estimate.reference.length,4096);
  const samples=new Float32Array(size);samples[5]=NaN;
  assert.throws(()=>estimate.update({samples,rate,at:201}));
});

const controller=fs.readFileSync(path.join(__dirname,'../web/recording-quality.js'),'utf8');
function setup() {
  const fields={},timers=new Map(),events={},workers=[],contexts=[];
  let now=0,intervalId=0;
  const field=id=>fields[id]??={hidden:true,textContent:'',dataset:{},style:{},attributes:{},setAttribute(k,v){this.attributes[k]=v}};
  class Node {
    connections=new Set();
    connect(other){this.connections.add(other);return other;}
    disconnect(other){if(other)this.connections.delete(other);else this.connections.clear();}
  }
  class Audio extends Node {
    state='running';sampleRate=48000;events={};closed=0;
    constructor(){super();contexts.push(this);}
    createMediaStreamSource(){return this.source=new Node();}
    createAnalyser(){return {fftSize:8192,smoothingTimeConstant:0,frequencyBinCount:4096,
      getFloatTimeDomainData(data){data.fill(.02)},getFloatFrequencyData(data){data.fill(-80)},disconnect(){}};}
    addEventListener(kind,fn){this.events[kind]=fn;}
    removeEventListener(kind){delete this.events[kind];}
    close(){this.closed++;this.state='closed';return Promise.resolve();}
    resume(){return Promise.resolve();}
  }
  class Worker {
    messages=[];terminated=false;
    constructor(){workers.push(this);}
    postMessage(packet){this.messages.push(packet);}
    terminate(){this.terminated=true;}
    reply(values={}) {this.onmessage({data:{id:this.messages.at(-1).id,db:-25,level:'normal',noise:'low',echo:'unknown',workerMs:.1,...values}});}
  }
  const track={readyState:'live',enabled:true,muted:false,stops:0,events:{},
    addEventListener(kind,fn){this.events[kind]=fn},removeEventListener(kind){delete this.events[kind]},stop(){this.stops++}};
  const stream={getAudioTracks:()=>[track]},audio=new Audio();
  const context=vm.createContext({document:{visibilityState:'visible',getElementById:field,addEventListener(kind,fn){events[kind]=fn}},
    window:{addEventListener(kind,fn){events[kind]=fn}},AudioContext:Audio,Worker,performance:{now:()=>now},Float32Array,
    setInterval(fn){timers.set(++intervalId,fn);return intervalId},clearInterval(id){timers.delete(id)}});
  const quality=vm.runInContext(controller+'\nrecordingQuality;',context);
  const tick=(ms=125)=>{now+=ms;for(const fn of [...timers.values()])fn();};
  return {quality,field,workers,contexts,timers,track,stream,audio,tick,context,events,Node};
}
test('an unanswered quality job never blocks recording or queues more quality frames',()=>{
  const x=setup();x.quality.start(x.stream,x.audio);
  x.tick();x.tick();x.tick();
  assert.equal(x.workers[0].messages.length,1);
  assert.equal(x.quality.stats().skipped,2);
  x.tick(1600);
  assert.equal(x.workers[0].terminated,true);
  assert.equal(x.audio.closed,0);assert.equal(x.track.stops,0);
  assert.match(x.field('qualityHint').textContent,/逐字稿照常/);
});
test('stop terminates analysis and listeners without closing the shared audio context or microphone',()=>{
  const x=setup();x.quality.start(x.stream,x.audio);x.tick();x.workers[0].reply();
  assert.equal(x.field('qualityLevel').textContent,'音量適中');
  x.quality.stop();
  assert.equal(x.workers[0].terminated,true);assert.equal(x.timers.size,0);
  assert.equal(x.audio.closed,0);assert.equal(x.track.stops,0);
  assert.deepEqual(Object.keys(x.track.events),[]);
  assert.equal(x.field('recordingQuality').hidden,true);
  x.workers[0].reply({level:'clipping'});
  assert.notEqual(x.field('qualityLevel').textContent,'可能爆音');
});
test('reference cleanup preserves audible playback connections',()=>{
  const x=setup();x.quality.start(x.stream,x.audio);
  const source=new x.Node(),destination={};source.connect(destination);
  const dispose=x.quality.reference(source,x.audio);
  assert.equal(source.connections.size,2);
  dispose();assert.deepEqual([...source.connections],[destination]);
  x.quality.stop();assert.deepEqual([...source.connections],[destination]);
});
test('worker failure leaves microphone and transcription context running',()=>{
  const x=setup();x.quality.start(x.stream,x.audio);x.tick();
  x.workers[0].onerror({preventDefault(){}});
  assert.equal(x.audio.state,'running');assert.equal(x.track.stops,0);
  assert.match(x.field('qualityHint').textContent,/逐字稿照常/);
});
test('an unavailable AudioContext cannot stop the recording during quality startup',()=>{
  const x=setup();x.context.AudioContext=class {constructor(){throw Error('unsupported')}};
  assert.doesNotThrow(()=>x.quality.start(x.stream,null));
  assert.equal(x.workers[0].terminated,true);assert.equal(x.track.stops,0);
  assert.match(x.field('qualityHint').textContent,/逐字稿照常/);
});
test('a disconnected microphone is explicit and is not described as recording normally',()=>{
  const x=setup();x.quality.start(x.stream,x.audio);x.track.readyState='ended';x.tick();
  assert.equal(x.field('qualityLevel').textContent,'麥克風已中斷');
  assert.doesNotMatch(x.field('qualityHint').textContent,/照常/);
});
test('quality survives a failed relay closing its context, with its own observer',()=>{
  const x=setup();x.quality.start(x.stream,x.audio);
  x.audio.state='closed';x.audio.events.statechange();
  assert.equal(x.contexts.length,2);assert.equal(x.track.stops,0);
  x.quality.stop();assert.equal(x.contexts[1].closed,1);
});
test('a hidden page skips analysis and a stale reply after resume does not update the panel',()=>{
  const x=setup();x.quality.start(x.stream,x.audio);x.tick();
  const id=x.workers[0].messages.at(-1).id;
  x.context.document.visibilityState='hidden';x.events.visibilitychange();x.tick(3000);
  assert.equal(x.workers[0].terminated,false);
  x.context.document.visibilityState='visible';x.events.visibilitychange();
  x.workers[0].onmessage({data:{id,level:'clipping',db:0}});
  assert.notEqual(x.field('qualityLevel').textContent,'可能爆音');
  x.tick();x.workers[0].reply();assert.equal(x.field('qualityLevel').textContent,'音量適中');
  x.quality.stop();
});

test('a quality component exception cannot interrupt real recording start or stop handlers',async()=>{
  const app=fs.readFileSync(path.join(__dirname,'../web/app.js'),'utf8');
  const source=app.slice(app.indexOf('function withRecordingQuality('),app.indexOf('$("stop").onclick='));
  const fields={},calls=[],$=id=>fields[id]??={hidden:false,checked:false,scrollIntoView(){},hasAttribute:()=>false};
  const track={stop(){calls.push('microphone stopped')}},stream={getTracks:()=>[track]};
  let current;
  class Recorder {
    state='inactive';mimeType='audio/webm';
    constructor(){current=this;}
    start(){this.state='recording';calls.push('recording started');}
  }
  const audio={close(){calls.push('context closed')}};
  const ctx=vm.createContext({$,signedIn:true,signingIn:false,starting:false,epoch:1,recorder:null,started:0,timer:null,
    busy:()=>false,recordingReady:()=>true,preflightPlan:()=>({}),localRecording:()=>true,soundRequested:()=>false,
    confirm:()=>true,controls(){},openAudio:()=>audio,ensureLocalWarm:async()=>true,
    window:{isSecureContext:true,MediaRecorder:Recorder,addEventListener(){},removeEventListener(){}},
    navigator:{mediaDevices:{getUserMedia:async()=>stream}},MediaRecorder:Recorder,
    meetingNote:{dirty:()=>false},localModelSettings:{summary:true},selectedLocalAsr:()=> 'asr',
    api:async(url,options)=>{
      assert.match(url,/summarize=true.*provider=local/);
      assert.equal(options.headers["X-ShengXu-Drive-Label"],undefined);
      return {json:async()=>({id:'one'})};
    },
    resetPrePlan(){},dbPromise:Promise.resolve(),put:async()=>{},drain:async()=>{},refresh:async()=>{},
    speechId:'one',queueMicrotask,currentSpeech:null,savingMeeting:'',renderMinutes(){},stopStreaming(){calls.push('stream stopped')},clock(){},setInterval:()=>1,clearInterval(){},message(){},
    warnWhileRecording(){},watchSpeech:async()=>{},startStreaming:async()=>{calls.push('stream started')},
    recordingQuality:{start(){calls.push('quality start');throw Error('quality failed')},stop(){throw Error('quality failed')}}});
  vm.runInContext(source,ctx);
  await $('start').onclick();
  assert.equal(current.state,'recording');
  assert.deepEqual(calls,['recording started','stream started','quality start']);
  current.ondataavailable({data:{size:1}});
  current.state='inactive';await current.onstop();
  assert.deepEqual(calls,['recording started','stream started','quality start','stream stopped','microphone stopped']);
});
