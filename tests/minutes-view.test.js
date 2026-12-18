"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"), path=require("node:path"), vm=require("node:vm");
const src=fs.readFileSync(path.join(__dirname,"../web/app.js"),"utf8");

function minutesView() {
  const ids={}, jumps=[], files=[], requests=[];
  function el(tag) {
    return {tag, dataset:{},value:"",close(){},focus(){},children:[], append(...items){this.children.push(...items)},
      setAttribute(k,v){this[k]=v}, replaceChildren(){this.children=[]},
      scrollIntoView(){}, click(){if(tag==="a") files.push(this.download); else return this.onclick()}};
  }
  const $=id=>ids[id]??=el("button");
  const notes={overview:"討論場地", discussion:[{text:"場地選項與取捨",refs:[1]}],
    decisions:[{text:"採用三樓",refs:[1]}], actions:[{text:"借場地",owner:"教學組",due:"待確認",refs:[1]}],
    followups:[{text:"追蹤人數",refs:[1]}],questions:[{text:"講師未定",refs:[1]}]};
  const revision={checkedVersion:0,checkedAlias:0,checkedAttendees:null,token:"test"};
  const speech={final:true,turns:[{at:7,text:"<原始發言>"}],minutes:{...revision,status:"complete",notes,history:[{number:1}]}};
  const ctx={$,currentSpeech:speech,markData:{version:0},minutesReady:true,signedIn:true,
    planOf:()=>({topic:"測試"}),document:{createElement:el},speechId:"m",epoch:1,meetingNote:{dirty:()=>false},
    element:(tag,text)=>Object.assign(el(tag),{textContent:text}),smallButton:()=>el("button"),
    inlinePending:new Set(),inlineDraft:null,editTag:"",voiceMode:"",voiceBusy:false,pendingMarks:new Map(),people:new Map(),clearTimeout,
    displayClock:()=>"00:00:07",library:{jump:id=>jumps.push(id)},confirm:()=>false,
    api:async url=>{requests.push(url);return {json:async()=>({...revision,status:"working"})}},refresh:async()=>{},
    URL:{createObjectURL:()=>"blob:demo"},setTimeout(){},Blob};
  vm.runInNewContext(src.slice(src.indexOf('let notesDownload =')),ctx);
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../web/minutes-history.js"),"utf8"),ctx);
  const draw=()=>ctx.renderMinutes(speech.minutes);
  draw();
  return {ctx,$,jumps,files,requests,speech,draw,txt:()=>vm.runInNewContext("notesDownload",ctx)};
}

test("both editions preserve decisions, actions, unresolved items and timestamps without another request",()=>{
  const {ctx,$,jumps,files,requests,draw,txt}=minutesView();
  assert.equal($("minutesStage").textContent,"待確認");
  assert.match(txt(),/會議紀錄 · 摘要版/);
  assert.doesNotMatch(txt(),/場地選項/);
  $("downloadNotes").click();
  for(const mode of ["minutesFull","minutesBrief"]) {
    $(mode).click();
    draw();
    assert.equal($(mode)["aria-pressed"],"true");
    for(const s of ["採用三樓","借場地","教學組","待確認","追蹤人數","講師未定","00:00:07"]) assert.ok(txt().includes(s));
    assert.doesNotMatch(txt(),/原始發言/);
    if(mode==="minutesFull") {
      assert.match(txt(),/場地選項/);
      assert.match(JSON.stringify($("notesBody").children),/<原始發言>/);
      $("downloadNotes").click();
    } else assert.doesNotMatch(JSON.stringify($("notesBody").children),/<原始發言>|場地選項/);
  }
  assert.equal($("approveMinutes").hidden,false);
  assert.deepEqual(requests,[]);
  assert.deepEqual(files,["會議紀錄-第1版-未定稿-摘要版-m.txt","會議紀錄-第1版-未定稿-詳細版-m.txt"]);
  $("minutesFull").click();
  ctx.clearMinutes();
  assert.equal(txt(),"");
  draw();
  assert.equal($("minutesBrief")["aria-pressed"],"true");
});

test("preview keeps discussion and cannot select a final edition",()=>{
  const {$,speech,draw,txt}=minutesView();
  speech.final=false;
  draw();
  assert.equal($("minutesFormat").hidden,true);
  assert.equal($("makeNotes").hidden,true);
  $("minutesFull").click();
  assert.match(txt(),/會中暫定重點/);
  assert.match(txt(),/場地選項/);
  assert.doesNotMatch(txt(),/詳細版/);
});

test("stale, failed and new minutes only submit with consent",async()=>{
  const {ctx,$,speech,draw,requests}=minutesView();
  speech.minutes.stale=true;
  draw();
  assert.equal($("minutesStage").textContent,"待更新");
  await $("makeNotes").click();
  assert.deepEqual(requests,[]);
  speech.minutes={...speech.minutes,stale:false,status:"failed",message:"請重試"};
  draw();
  assert.equal($("makeNotes").hidden,false);
  assert.equal($("makeNotes").textContent,"重新產生會議紀錄");
  speech.minutes={status:"idle",checkedVersion:0,checkedAlias:0,checkedAttendees:null,token:"test"};
  draw();
  assert.equal($("minutesFormat").hidden,true);
  await $("makeNotes").click();
  assert.deepEqual(requests,[]);
  ctx.confirm=()=>true;
  await $("makeNotes").click();
  assert.deepEqual(requests,["/api/meetings/m/minutes"]);
  assert.equal($("minutesStage").textContent,"處理中");
});

test("local minutes stay on local readiness and disclose Ollama in the consent",async()=>{
  const {ctx,$,speech,draw,requests}=minutesView();
  speech.model_provider="local";
  speech.minutes={status:"idle",checkedVersion:0,checkedAlias:0,checkedAttendees:null,token:"test"};
  ctx.minutesReady=false;
  ctx.localModelSettings={summary:true};
  draw();
  assert.equal($("makeNotes").hidden,false);
  assert.equal($("notesProvider").textContent,"地端 Ollama");
  let notice="";
  ctx.confirm=text=>{notice=text;return true};
  await $("makeNotes").click();
  assert.match(notice,/地端 Ollama/);
  assert.doesNotMatch(notice,/Google Gemini/);
  assert.deepEqual(requests,["/api/meetings/m/minutes"]);
  ctx.localModelSettings.summary=false;
  ctx.minutesReady=true;
  speech.minutes={status:"idle",checkedVersion:0,checkedAlias:0,checkedAttendees:null,token:"test"};
  draw();
  assert.equal($("makeNotes").hidden,true);
});
