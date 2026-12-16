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
    soundBadge:{}, autoSpeech:{checked:false}, soundInfo:{},
    soundSetup:{}, soundStop:{}, soundAuto:{checked:true}
  };
  const state = vm.createContext({
    $:id=>fields[id], busy:()=>false, signingIn:false, signedIn:true,
    speechReady:true, window:{addEventListener(){}}
  });
  vm.runInContext(script+"\nsoundReady=true; updateSoundOption();",state);
  return {state,fields};
}

test("matching defaults on without opting a recording into paid transcription",()=>{
  const {state,fields}=setup();
  assert.match(fields.soundBadge.textContent,/隨即時轉錄啟用/);
  assert.equal(fields.autoSpeech.checked,false);
  assert.equal(state.soundRequested(),false);
  fields.autoSpeech.checked=true;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),true);
  fields.autoSpeech.checked=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
});

test("matching follows eligible modes without a second checkbox",()=>{
  const {state,fields}=setup();
  fields.livePanel.hidden=true;
  fields.simPanel.hidden=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),true);
  assert.equal(fields.autoSpeech.checked,false);
  assert.equal(fields.soundBadge.textContent,"自動啟用");
  state.signedIn=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
  assert.equal(fields.soundSetup.hidden,true);
  const home=fs.readFileSync(path.join(__dirname,"../web/index.html"),"utf8");
  assert.doesNotMatch(home,/id="soundOpt"/);
  assert.match(home,/id="soundStop"/);
  assert.match(home,/<summary>會議前資料設定.*非必填.*完整性/);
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
