// Use the real queue and renderer helpers with a fake socket, no external APIs.
const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const vm=require("node:vm");
function setup(roles=["發言者 B"]) {
  const fields={};
  const el=()=>({children:[],append(){},addEventListener(){},setAttribute(){}});
  const speech={turns:[],voices:{},names:{},final:false};
  const sent=[];
  const state=vm.createContext({
    $:key=>fields[key]??=el(), element:el, document:{createElement:el}, window:el(),
    speechId:"one",currentSpeech:speech,markData:{version:1,plan:{roles}},
    picks:new Set(),editTag:null,simulationRun:null,displayClock:()=>"00",
    setTimeout(){},send:x=>sent.push(JSON.parse(x))
  });
  const run=src=>vm.runInContext(src,state);
  for (const file of ["speakers","inline","voice-match"]) {
    run(fs.readFileSync(path.join(__dirname,"../web/"+file+".js"),"utf8"));
  }
  run(`
    function renderTurns(){ queueSoundComparisons(); buildDirectory(); refreshSoundMatch(); }
    soundSession={id:speechId,ready:true,queue:[],tips:new Map(),pending:new Set(),dismissed:new Set(),
      refs:[],seen:0,version:1,ws:{send}};
    $("soundAuto").checked=true;
    function reply(msg){
      receiveSound(soundSession,{...msg,version:1,refs:soundSession.refs});
      soundSession.inflight=null;
      pumpSound(soundSession);
    }
  `);
  function append(id,duration=3) {
    const at=speech.turns.length*4;
    speech.turns.push({speaker:id,at,end:at+duration,text:"測試"});
    state.renderTurns();
  }
  const labels=()=>Array.from(state.inlineOptions().options,x=>x.short);
  const line=i=>state.voiceLines(speech.turns[i],i)[0].label;
  return {run,state,speech,sent,append,labels,line};
}
test("manual roles follow their first speech, sparse model IDs are compact and silent roles do not count",()=>{
  const {append,labels,run,line,speech,state}=setup(["手動 B","主席"]);
  append(9);
  speech.voices[1]=[{who:"r0",text:"確認"}];
  append(9);
  append(1);
  assert.deepEqual(labels(),["A","B","C","主席"]);
  assert.equal(run("directory.used.size"),3);
  assert.match(line(1),/發言者 B/);
  assert.match(line(2),/發言者 C/);
  speech.final=true;
  state.renderTurns();
  assert.match(line(2),/發言者 C/);
  assert.equal(state.displayRole("手動 B"),"發言者 B");
});
test("uncommitted speaker guesses cannot reserve A, even when the committed ID changes",()=>{
  const {speech,state,labels,append,run,line}=setup([]);
  speech.model_provider="local";
  state.renderTurns();
  assert.equal(state.partialSpeakerLabel(null),"講者辨識中");
  assert.equal(state.partialSpeakerLabel(9),"講者辨識中");
  assert.deepEqual(labels(),[]);
  append(1);
  assert.match(line(0),/發言者 A/);
  assert.match(state.partialSpeakerLabel(1),/發言者 A/);
  assert.equal(state.partialSpeakerLabel(9),"講者辨識中");
  assert.equal(run("directory.used.size"),1);
  append(9);
  assert.deepEqual(labels(),["A","B"]);
});
test("all modes follow corrected speaking order, keeping split keys and names",()=>{
  for (const provider of ["cloud","local"]) for (const source of ["recording","simulation"]) {
    const {speech,state,append,line,run}=setup(["手動 A","發言者 F","主席"]);
    Object.assign(speech,{model_provider:provider,source});
    append(55);
    append(9);
    append(13);
    speech.voices[0]=[{who:"r1",text:"先"},{who:"r2",text:"後"}];
    speech.aliases={r1:"王主任"};
    state.renderTurns();
    assert.match(line(0),/王主任/);
    assert.equal(run("directory.codes.get('r1')"),"A");
    assert.equal(run("directory.codes.get('r2')"),"B");
    assert.equal(state.voiceName("r2"),"主席");
    assert.match(line(1),/發言者 B/);
    assert.match(line(2),/發言者 D/);
    speech.final=true;
    speech.turns[2].at=-1;
    state.renderTurns();
    assert.match(line(2),/發言者 A/);
    assert.match(line(0),/王主任/);
    assert.equal(run("directory.codes.get('r1')"),"B");
    assert.equal(run("directory.used.size"),4);
  }
});
test("wait before numbering, high similarity reuses B, different speaker gets C, undo restores spoken order",()=>{
  const {run,state,speech,sent,append,labels,line}=setup();
  append(0);
  run("soundSession.refs=[1]");
  append(1);
  assert.deepEqual(sent,[{action:"compare",ref:2,quiet:true}]);
  assert.match(line(1),/比對中/);
  assert.deepEqual(labels(),["A","B"]);
  state.reply({action:"compare",ref:2,suggestion:"r0",eligible:true});
  assert.deepEqual(sent[1],{action:"apply",ref:2});
  assert.deepEqual(labels(),["A","B"]);
  speech.voices[1]=[{who:"r0",text:"確認",autoId:"id"}];
  state.reply({action:"apply",ref:2,applied:"r0"});
  assert.match(line(1),/發言者 B · 自動校正/);
  append(2);
  assert.match(line(2),/比對中/);
  state.reply({action:"compare",ref:3});
  assert.deepEqual(labels(),["A","B","C"]);
  assert.match(line(2),/發言者 C/);
  delete speech.voices[1];
  state.renderTurns();
  assert.match(line(1),/發言者 B/);
  assert.match(line(2),/發言者 C/);
});
test("a suggestion is provisional, accepting it releases the unused number",()=>{
  const {run,state,speech,append,labels,line}=setup();
  append(0);
  run("soundSession.refs=[1]");
  append(1);
  state.reply({action:"compare",ref:2,suggestion:"r0",reviewReason:"examples"});
  assert.match(run("soundSession.tips.get(2).reason"),/未滿 3 段/);
  assert.match(line(1),/講者辨識中 · 待確認/);
  speech.voices[1]=[{who:"r0",text:"確認",acceptedMatch:true}];
  state.renderTurns();
  assert.deepEqual(labels(),["A","B"]);
  append(8,1);
  assert.match(line(2),/發言者 C/);
});
test("failed comparison, disabled matching and final projection do not leave waiting labels",()=>{
  const {run,state,speech,append,labels,line}=setup();
  append(8);
  run("soundSession.refs=[1]");
  append(0);
  state.reply({action:"compare",reason:"pending"});
  assert.match(line(1),/發言者 B/);
  append(4);
  run("soundSession=null;renderTurns()");
  assert.match(line(2),/發言者 C/);
  speech.final=true;
  speech.voices[1]=[{who:"r0",autoId:"x",text:"測試"}];
  state.renderTurns();
  assert.deepEqual(labels(),["A","B","C"]);
  assert.match(line(2),/發言者 C/);
});

test("after three confirmations only the review queue gets uncertain results",()=>{
  const {run,state,speech,append,line}=setup();
  append(0);
  run("soundSession.refs=[1]");
  append(1);
  const check={id:"q",ref:2,who:"r0",reason:"similarity",at:4};
  state.reply({action:"compare",ref:2,suggestion:"r0",check});
  assert.equal(run("soundSession.tips.size"),0);
  assert.match(line(1),/待核對/);
  assert.equal(speech.checks[0].who,"r0");
  assert.equal(run("directory.checks.size"),1);
  assert.equal(run("directory.codes.has('v1')"),false);
  speech.final=true;
  state.renderTurns();
  assert.match(line(1),/待核對/);
  speech.voices[1]=[{who:"r0",text:"確認",acceptedMatch:true}];
  state.renderTurns();
  assert.equal(run("directory.checks.size"),0);
  assert.doesNotMatch(line(1),/待核對/);
});

test("saved names replace codes on old and new rows without changing speaker keys",()=>{
  const {run,speech,append,labels,line}=setup();
  append(7);
  speech.aliases={v7:"林老師",r0:"主持人"};
  append(7);
  append(4);
  assert.deepEqual(labels(),["林老師","B","主持人"]);
  assert.equal(line(0),"00  林老師");
  assert.equal(line(1),"00  林老師");
  assert.equal(run("voiceLines(currentSpeech.turns[0],0)[0].key"),"v7");
  speech.names={7:"原姓名"};
  speech.aliases.v7="";
  assert.deepEqual(labels(),["A","B","主持人"]);
  delete speech.aliases.v7;
  assert.deepEqual(labels(),["原姓名","B","主持人"]);
});
