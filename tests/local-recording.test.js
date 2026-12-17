const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"), path=require("node:path"), vm=require("node:vm");
const source=fs.readFileSync(path.join(__dirname,"../web/app.js"),"utf8");
function setup() {
  const fields={};
  const $=id=>fields[id]??={};
  const ctx={$,signedIn:true,signingIn:false,speechReady:false,minutesReady:false,
    localModelSettings:{configured:true,summary:true,realtime:true,message:"Mac 已連線"},controls(){}};
  $("liveLocal").checked=true;
  vm.createContext(ctx);
  vm.runInContext(source.slice(source.indexOf("function localRecording()"),source.indexOf("function resetSpeech()")),ctx);
  return {ctx,$};
}
test("local recording works without cloud keys and checks its own optional summary",()=>{
  const {ctx,$}=setup();
  assert.equal(ctx.recordingReady(),true);
  ctx.updateLiveControls(false);
  assert.equal($("liveSummaryOption").hidden,false);
  assert.match($("smartSummary").textContent,/先分段出字/);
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
  assert.equal(ctx.recordingReady(),false);
  ctx.updateLiveControls(false);
  assert.match($("smartStatus").textContent,/更新 Mac 工作站/);
  $("liveLocal").checked=false;
  assert.equal(ctx.recordingReady(),false);
  ctx.speechReady=ctx.minutesReady=true;
  assert.equal(ctx.recordingReady(),true);
});
