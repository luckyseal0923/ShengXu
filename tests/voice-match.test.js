// Run with node --test tests/voice-match.test.js. No microphone or cloud APIs.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const script = fs.readFileSync(path.join(__dirname,"../web/voice-match.js"),"utf8");

function setup() {
  const fields = {
    livePanel:{hidden:false}, simPanel:{hidden:true}, filePanel:{hidden:true},
    soundBadge:{}, soundInfo:{},
    soundSetup:{}, soundStop:{}, soundAuto:{checked:true}
  };
  const state = vm.createContext({
    $:id=>fields[id], busy:()=>false, signingIn:false, signedIn:true,
    speechReady:true, minutesReady:true, window:{addEventListener(){}}
  });
  vm.runInContext(script+"\nsoundReady=true; updateSoundOption();",state);
  return {state,fields};
}

test("smart recording enables matching without extra choices and requires both services",()=>{
  const {state,fields}=setup();
  assert.equal(fields.soundBadge.textContent,"自動啟用");
  assert.equal(state.soundRequested(),true);
  state.minutesReady=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
  assert.equal(fields.soundBadge.textContent,"暫不可用");
});

test("matching follows eligible modes without a second checkbox",()=>{
  const {state,fields}=setup();
  fields.livePanel.hidden=true;
  fields.simPanel.hidden=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),true);
  assert.equal(fields.soundBadge.textContent,"自動啟用");
  state.signedIn=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
  assert.equal(fields.soundSetup.hidden,true);
  const home=fs.readFileSync(path.join(__dirname,"../web/index.html"),"utf8");
  assert.doesNotMatch(home,/id="(soundOpt|autoSpeech|autoMinutes)"/);
  assert.match(home,/id="soundStop"/);
  assert.match(home,/<summary>會前資料與文件上傳.*選填[\s\S]*?AI 在轉錄後整理會議摘要[\s\S]*?PDF、Word 和 PowerPoint[\s\S]*?<\/summary>/);
});

test("local live and local simulation offer per-meeting matching through the Mac without cloud keys",()=>{
  const {state,fields}=setup();
  state.speechReady=state.minutesReady=false;
  vm.runInContext("soundReady=false",state);
  state.localRecording=()=>true;
  state.localAsrState=field=>({configured:true,realtime:field==="liveAsr"});
  state.updateSoundOption();
  assert.equal(state.soundRequested(),true);
  assert.equal(fields.soundSetup.hidden,false);
  assert.match(fields.soundInfo.textContent,/Mac.*3 段/);
  fields.livePanel.hidden=true;
  fields.simPanel.hidden=false;
  state.localSimulation=()=>true;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
  assert.equal(fields.soundSetup.hidden,false);
  assert.equal(fields.soundBadge.textContent,"暫不可用");
  state.localAsrState=field=>({configured:true,realtime:field==="simAsr"});
  state.updateSoundOption();
  assert.equal(state.soundRequested(),true);
  assert.equal(fields.soundBadge.textContent,"自動啟用");
});

test("replay works without Deepgram, uploads and unavailable models stay off",()=>{
  const {state,fields}=setup();
  state.speechReady=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
  fields.livePanel.hidden=true;
  fields.filePanel.hidden=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
  fields.filePanel.hidden=true;
  fields.simPanel.hidden=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),true);
  vm.runInContext("soundReady=false; updateSoundOption()",state);
  assert.match(fields.soundBadge.textContent,/暫不可用/);
  assert.equal(state.soundRequested(),false);
});
