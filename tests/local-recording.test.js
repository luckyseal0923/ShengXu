const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"), path=require("node:path"), vm=require("node:vm");
const source=fs.readFileSync(path.join(__dirname,"../web/app.js"),"utf8");
function setup() {
  const fields={};
  const $=id=>fields[id]??={};
  const ctx={$,signedIn:true,signingIn:false,speechReady:false,minutesReady:false,
    localModelSettings:{configured:true,summary:true,realtime:true,message:"Mac 已連線"},api:()=>Promise.resolve({}),controls(){}};
  $("liveLocal").checked=true;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../web/local-models.js"),"utf8"),ctx);
  vm.runInContext(source.slice(source.indexOf("function localRecording()"),source.indexOf("function resetSpeech()")),ctx);
  return {ctx,$};
}
test("local recording automatically offers a summary when available and allows transcription without it",()=>{
  const {ctx,$}=setup();
  assert.equal(ctx.recordingReady(),true);
  ctx.updateLiveControls(false);
  assert.match($("smartSummary").textContent,/會後自動.*摘要/);
  assert.equal($("liveAsrStatus").textContent,"已就緒");
  assert.equal($("smartStatus").textContent,"");
  assert.match($("liveModelDescription").textContent,/Qwen3-ASR.*Pyannote.*CAM\+\+.*Ollama/);
  ctx.localModelSettings.summary=false;
  assert.equal(ctx.recordingReady(),true);
  ctx.updateLiveControls(false);
  assert.match($("smartSummary").textContent,/尚未就緒.*手動/);
  assert.equal($("retrySettings").hidden,false);
  const home=fs.readFileSync(path.join(__dirname,"../web/index.html"),"utf8");
  assert.doesNotMatch(home,/id="(liveSummary|liveSummaryOption|driveNaming|driveLabel|useTopic|backupExample)"/);
  assert.doesNotMatch(source,/liveSummary|X-ShengXu-Drive-Label|driveLabel|driveNaming/);
  assert.match(home,/id="simGemini"/);
});
test("local subtitle follows the selected speech and summary models",()=>{
  const {ctx,$}=setup();
  Object.assign(ctx.localModelSettings,{summary_model:"qwen3:14b",diarization_ready:true,streaming_ready:true,
    asr_models:[{id:"model-a",label:"Taiwan Tongues ASR CE"},{id:"model-b",label:"Qwen3-ASR"}]});
  $("liveAsr").value="model-a";
  ctx.updateLiveControls(false);
  assert.match($("liveModelDescription").textContent,/Taiwan Tongues ASR CE.*qwen3:14b/);
  $("liveAsr").value="model-b";
  ctx.updateLiveControls(false);
  assert.match($("liveModelDescription").textContent,/Qwen3-ASR/);
  assert.doesNotMatch($("liveModelDescription").textContent,/Taiwan Tongues/);
});
test("an outdated worker cannot start local live; cloud still requires both services",()=>{
  const {ctx,$}=setup();
  ctx.localModelSettings.realtime=false;
  ctx.localModelSettings.message="請先更新 Mac 工作站以啟用即時講者辨識。";
  assert.equal(ctx.recordingReady(),false);
  ctx.updateLiveControls(false);
  assert.match($("liveAsrStatus").textContent,/更新 Mac 工作站/);
  $("liveLocal").checked=false;
  assert.equal(ctx.recordingReady(),false);
  ctx.speechReady=ctx.minutesReady=true;
  assert.equal(ctx.recordingReady(),true);
});
test('local mode waits for deduplicated warmup, then allows recording',async()=>{
  const {ctx,$}=setup();
  let release, calls=0;
  ctx.api=()=>{calls++;return new Promise(resolve=>release=resolve)};
  const first=ctx.ensureLocalWarm();
  const second=ctx.ensureLocalWarm();
  assert.equal(calls,1);
  assert.equal(ctx.recordingReady(),false);
  ctx.updateLiveControls(false);
  assert.match($('liveAsrStatus').textContent,/暖機/);
  release({});
  assert.equal(await first,true);
  await second;
  assert.equal(ctx.recordingReady(),true);
  await ctx.ensureLocalWarm();
  assert.equal(calls,1);
});
test('failed warmup remains retryable and does not enable recording',async()=>{
  const {ctx}=setup();
  ctx.api=()=>Promise.reject(Error('offline'));
  assert.equal(await ctx.ensureLocalWarm(),false);
  assert.equal(ctx.recordingReady(),false);
  ctx.api=()=>Promise.resolve({});
  assert.equal(await ctx.ensureLocalWarm(),true);
  assert.equal(ctx.recordingReady(),true);
});
test('switching ASR models warms the selected model and preserves separate readiness',async()=>{
  const {ctx,$}=setup(), calls=[];
  ctx.api=url=>{calls.push(url);return Promise.resolve({})};
  $('liveAsr').value='model/one';
  await ctx.ensureLocalWarm();
  $('simAsr').value='model/two';
  await ctx.ensureLocalWarm('simAsr');
  await ctx.ensureLocalWarm();
  assert.deepEqual(calls.map(url=>new URL(url,'https://test').searchParams.get('asr_model')),
    ['model/one','model/two']);
  assert.equal(ctx.localWarmState('liveAsr').ready,true);
  assert.equal(ctx.localWarmState('simAsr').ready,true);
});

function stopSetup() {
  const fields={},calls=[];
  const $=id=>fields[id]??={disabled:false,open:false,events:{},addEventListener(kind,fn){this.events[kind]=fn},
    hasAttribute(){return this.open},setAttribute(){this.open=true},removeAttribute(){this.open=false},focus(){},
    showModal(){this.open=true},close(){this.open=false;this.events.close?.()}};
  const recorder={state:'recording',stop(){calls.push('stop');this.state='inactive'}};
  const ctx={$,recorder,withRecordingProtection(){calls.push('release')},message(){calls.push('saving')}};
  vm.createContext(ctx);
  vm.runInContext(source.slice(source.indexOf('let stopRequest='),source.indexOf('$("retry").onclick=')),ctx);
  return {$,recorder,calls,ctx};
}
test('the end confirmation and cancel leave recording and wake protection active',()=>{
  const {$,recorder,calls}=stopSetup();
  $('stop').onclick({preventDefault(){}});
  assert.equal($('stopRecordingDialog').open,true);assert.equal(recorder.state,'recording');
  assert.deepEqual(calls,[]);
  $('keepRecording').onclick();
  assert.equal($('stopRecordingDialog').open,false);assert.equal(recorder.state,'recording');
  assert.equal($('stop').disabled,false);assert.deepEqual(calls,[]);
});
test('only explicitly confirming recording end stops and releases protection once',()=>{
  const {$,recorder,calls}=stopSetup();
  $('stop').onclick({preventDefault(){}});
  $('confirmStopRecording').onclick({preventDefault(){}});
  $('confirmStopRecording').onclick({preventDefault(){}});
  assert.equal(recorder.state,'inactive');assert.equal($('stop').disabled,true);
  assert.equal($('stopRecordingDialog').open,false);
  assert.deepEqual(calls,['release','stop','saving']);
});
test('an OS stop or a different recording invalidates an open end confirmation',()=>{
  for (const change of ['inactive','replaced']) {
    const {$,recorder,calls,ctx}=stopSetup();
    $('stop').onclick({preventDefault(){}});
    if (change==='inactive') recorder.state='inactive';else ctx.recorder={state:'recording',stop(){throw Error('new recording')}};
    $('confirmStopRecording').onclick({preventDefault(){}});
    assert.deepEqual(calls,[]);assert.equal($('stopRecordingDialog').open,false);
  }
});
test('Escape or cancel cannot leave an actionable recording end request',()=>{
  const {$,recorder,calls}=stopSetup();
  $('stop').onclick({preventDefault(){}});
  $('stopRecordingDialog').events.cancel();$('stopRecordingDialog').close();
  $('confirmStopRecording').onclick({preventDefault(){}});
  assert.equal(recorder.state,'recording');assert.deepEqual(calls,[]);
});
test('a browser without native dialog methods can cancel without ending recording',()=>{
  const {$,recorder,calls}=stopSetup();
  delete $('stopRecordingDialog').showModal;delete $('stopRecordingDialog').close;
  $('stop').onclick({preventDefault(){}});
  assert.equal($('stopRecordingDialog').open,true);
  $('keepRecording').onclick();
  assert.equal($('stopRecordingDialog').open,false);assert.equal(recorder.state,'recording');assert.deepEqual(calls,[]);
});
