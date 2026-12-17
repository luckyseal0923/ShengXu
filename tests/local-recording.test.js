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
test("local recording works without cloud keys and checks its own optional summary",()=>{
  const {ctx,$}=setup();
  assert.equal(ctx.recordingReady(),true);
  ctx.updateLiveControls(false);
  assert.equal($("liveSummaryOption").hidden,false);
  assert.match($("smartSummary").textContent,/文字與暫定講者/);
  ctx.localModelSettings.summary=false;
  assert.equal(ctx.recordingReady(),true);
  $("liveSummary").checked=true;
  assert.equal(ctx.recordingReady(),false);
  $("liveLocal").onchange();
  assert.equal($("liveSummary").checked,false);
});
test("an outdated worker cannot start local live; cloud still requires both services",()=>{
  const {ctx,$}=setup();
  ctx.localModelSettings.realtime=false;
  ctx.localModelSettings.message="請先更新 Mac 工作站以啟用即時講者辨識。";
  assert.equal(ctx.recordingReady(),false);
  ctx.updateLiveControls(false);
  assert.match($("smartStatus").textContent,/更新 Mac 工作站/);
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
  assert.match($('smartStatus').textContent,/暖機/);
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
