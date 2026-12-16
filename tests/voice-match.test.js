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
    soundOpt:{checked:false}, autoSpeech:{checked:false}, soundInfo:{},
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
  assert.equal(fields.soundOpt.checked,true);
  assert.equal(fields.autoSpeech.checked,false);
  assert.equal(state.soundRequested(),false);
  fields.autoSpeech.checked=true;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),true);
  fields.autoSpeech.checked=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
});

test("a meeting opt-out survives mode changes and repeated control updates",()=>{
  const {state,fields}=setup();
  fields.soundOpt.checked=false;
  fields.soundOpt.onchange();
  fields.livePanel.hidden=true;
  fields.simPanel.hidden=false;
  state.updateSoundOption();
  state.updateSoundOption();
  assert.equal(fields.soundOpt.checked,false);
  assert.equal(state.soundRequested(),false);
  fields.soundOpt.checked=true;
  fields.soundOpt.onchange();
  assert.equal(state.soundRequested(),true);
  assert.equal(fields.autoSpeech.checked,false);
});

test("replay works without Deepgram, uploads and unavailable models stay off",()=>{
  const {state,fields}=setup();
  state.speechReady=false;
  state.updateSoundOption();
  assert.equal(fields.soundOpt.disabled,true);
  fields.livePanel.hidden=true;
  fields.filePanel.hidden=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),false);
  fields.filePanel.hidden=true;
  fields.simPanel.hidden=false;
  state.updateSoundOption();
  assert.equal(state.soundRequested(),true);
  vm.runInContext("soundReady=false; updateSoundOption()",state);
  assert.equal(fields.soundOpt.checked,false);
  assert.equal(state.soundRequested(),false);
});
