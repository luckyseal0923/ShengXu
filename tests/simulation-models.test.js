const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"), path=require("node:path"), vm=require("node:vm");
const src=fs.readFileSync(path.join(__dirname,"../web/simulation.js"),"utf8");
function setup() {
  const fields={};
  const $=id=>fields[id]??={};
  const ctx={$,signedIn:true,signingIn:false,busy:()=>false,speechReady:false,minutesReady:false,
    localModelSettings:{configured:true,summary:true,summary_model:"qwen3:14b",message:"已就緒"},
    updateSoundOption(){},localWarmState(){},isLocalWarming(){return false}};
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../web/local-models.js"),"utf8"),ctx);
  vm.runInContext(src.slice(0,src.indexOf("function resetSimClock")),ctx);
  vm.runInContext('simSources=[{id:"one",state:"complete",filename:"demo.wav",speech:{status:"complete",has_text:true}}]',ctx);
  $("simSource").value="one";
  $("simLocal").checked=false;
  $("simReplay").checked=true;
  return {ctx,$};
}
test("local streaming works without cloud settings and uses its own summary readiness",()=>{
  const {ctx,$}=setup();
  $("simLocal").checked=true;
  ctx.updateSimControls();
  assert.equal($("simBegin").disabled,false);
  assert.equal($("simGemini").disabled,false);
  assert.equal($("simWays").hidden,true);
  assert.match($("simSummaryLabel").textContent,/qwen3:14b/);
  assert.match($("simName").textContent,/邊播放邊以地端模型辨識/);
  assert.match($("simModelStatus").textContent,/結束後校正全稿/);
  ctx.localModelSettings.configured=false;
  ctx.updateSimControls();
  assert.equal($("simBegin").disabled,true);
});
test("changing providers clears summary consent and preserves cloud replay",()=>{
  const {ctx,$}=setup();
  $("simGemini").checked=true;
  ctx.modelChoiceChanged();
  assert.equal($("simGemini").checked,false);
  assert.equal($("simBegin").disabled,false);
  assert.equal($("simWays").hidden,false);
  assert.equal($("simGemini").disabled,true);
  assert.match($("simSummaryLabel").textContent,/Gemini/);
  $("simLocal").checked=true;
  ctx.localModelSettings.summary=false;
  ctx.minutesReady=true;
  ctx.modelChoiceChanged();
  assert.equal($("simGemini").disabled,true);
  ctx.busy=()=>true;
  ctx.updateSimControls();
  assert.equal($("simLocal").disabled,true);
  assert.equal($("simBegin").disabled,true);
});

test("remote local mode explains the Mac audio transfer and SSD temporary copy",()=>{
  const {ctx,$}=setup();
  $("simLocal").checked=true;
  ctx.localModelSettings.transport="worker";
  ctx.updateSimControls();
  assert.match($("simGemHint").textContent,/Mac mini/);
  assert.match($("simGemHint").textContent,/HTTPS/);
  assert.match($("simGemHint").textContent,/移除/);
  assert.equal($("simBegin").disabled,false);
});
