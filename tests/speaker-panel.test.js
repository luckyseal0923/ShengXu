const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const vm=require("node:vm");

function setup() {
  const el=()=>({append(){},setAttribute(){},focus(){},addEventListener(){},classList:{add(){},toggle(){}}});
  class Observer { observe(){} }
  const fields={}, requests=[], timers=new Set();
  const speech={turns:[],voices:{},final:false,aliasRevision:0};
  const ctx=vm.createContext({
    $:key=>fields[key]??=el(), element:el, smallButton:el, document:{createElement:el},
    window:el(), matchMedia:el, ResizeObserver:Observer, IntersectionObserver:Observer,
    speechId:"one", currentSpeech:speech, epoch:1, simulationRun:null,
    personName:()=>"",directory:{available:new Set(["v0"])},
    pieces:(t,i)=>speech.voices[i] || [{who:"v0"}],
    setTimeout(fn){timers.add(fn);return fn;}, clearTimeout(fn){timers.delete(fn);},
    async api(url,options){
      const data=JSON.parse(options.body);
      requests.push({url,...data});
      return {json:async()=>({final:false,aliases:{v0:data.name},aliasRevision:requests.length})};
    }
  });
  const run=src=>vm.runInContext(src,ctx);
  run(fs.readFileSync(path.join(__dirname,"../web/speaker-panel.js"),"utf8"));
  run("refreshPersonLabels=()=>{}");
  return {run,speech,requests,timers,fields};
}

test("representative clip prioritizes samples and skips split or pending turns",()=>{
  const {run,speech}=setup();
  speech.turns=[2,5,6,7].map(end=>({at:0,end}));
  speech.voices={0:[{who:"v0"}],2:[{who:"v0"},{who:"r1"}]};
  assert.equal(run("representativeTurns(currentSpeech,[1,3,4],new Set([4])).get('v0').index"),0);
  assert.equal(run("representativeTurns(currentSpeech,[],new Set([1,4])).get('v0').index"),1);
});

test("Chinese composition and a second name during a save keep the latest value",async()=>{
  const {run,speech,requests,timers}=setup();
  const input=run('const p=createPerson("v0");people.set("v0",p);p.input');
  input.oncompositionstart();
  input.value="ㄌ";
  input.oninput();
  assert.equal(timers.size,0);
  input.value="林";
  input.oncompositionend();
  assert.equal(timers.size,1);
  const first=run("savePerson(p)");
  input.value="林老師";
  input.oninput();
  input.onblur();
  await first;
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(requests.map(r=>r.name),["林","林老師"]);
  assert.equal(speech.aliases.v0,"林老師");
  assert.ok(requests.every(r=>r.url==="/api/meetings/one/speaker-name" && r.key==="v0"));
  assert.equal(run("p.dirty || p.writing"),false);
});

test("Save waits for blur and the last edit before closing the panel",async()=>{
  const {run,speech,requests}=setup();
  const input=run('const p=createPerson("v0");people.set("v0",p);p.input');
  input.value="王";
  input.oninput();
  input.onblur();
  input.value="王老師";
  input.oninput();
  const saving=run("savePeopleButton.onclick()");
  assert.equal(run("peopleOpen && savePeopleButton.disabled"),true);
  await saving;
  assert.equal(speech.aliases.v0,"王老師");
  assert.equal(requests.length,2);
  assert.equal(run("peopleOpen || savePeopleButton.disabled"),false);
});

test("failed Save stays open and allows retry",async()=>{
  const {run,speech}=setup();
  const input=run('const original=api;api=async()=>{throw Error("offline")};const p=createPerson("v0");people.set("v0",p);p.input');
  input.value="主持人";
  input.oninput();
  await run("savePeopleButton.onclick()");
  assert.equal(run("peopleOpen && p.dirty && !savePeopleButton.disabled"),true);
  assert.match(run('$("namesStatus").textContent'),/未儲存/);
  await run("api=original;savePeopleButton.onclick()");
  assert.equal(speech.aliases.v0,"主持人");
  assert.equal(run("peopleOpen"),false);
});


test("name keyboard Done consumes Enter and saves without activating other controls",async()=>{
  const {run,requests}=setup();
  const input=run('const p=createPerson("v0");people.set("v0",p);p.input');
  assert.equal(input.enterKeyHint,"done");
  let prevented=false,stopped=false;
  input.blur=()=>input.onblur();
  input.value="陳老師";input.oninput();
  input.onkeydown({key:"Enter",preventDefault(){prevented=true},stopPropagation(){stopped=true}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(prevented,true);assert.equal(stopped,true);
  assert.equal(requests.length,1);assert.equal(requests[0].name,"陳老師");
});

test("IME confirmation Enter does not blur or save an unfinished Chinese name",()=>{
  const {run,requests}=setup();
  const input=run('const p=createPerson("v0");people.set("v0",p);p.input');
  let blurred=0,prevented=0;
  input.blur=()=>blurred++;
  const enter={key:"Enter",preventDefault(){prevented++},stopPropagation(){}};
  input.oncompositionstart();input.value="ㄔ";input.oninput();
  input.onkeydown({...enter,isComposing:true});
  input.onkeydown(enter);
  input.oncompositionend();
  input.onkeydown({...enter,keyCode:229});
  assert.equal(blurred,0);assert.equal(prevented,0);assert.equal(requests.length,0);
});

test("native name form submission is contained and only saves speaker names",async()=>{
  const {run,requests,fields}=setup();
  const input=run('const p=createPerson("v0");people.set("v0",p);p.input');
  input.value="李主任";input.oninput();
  let prevented=false,stopped=false;
  fields.speakerNameForm.onsubmit({preventDefault(){prevented=true},stopPropagation(){stopped=true}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(prevented,true);assert.equal(stopped,true);
  assert.equal(requests.length,1);assert.equal(requests[0].url,"/api/meetings/one/speaker-name");
});
