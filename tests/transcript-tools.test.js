const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const vm=require("node:vm");

function setup() {
  const fields={};
  const el=()=>({
    dataset:{},children:[],addEventListener(){},focus(){},setAttribute(){},
    insertBefore(button){this.children.push(button);},querySelectorAll(){return [];}
  });
  const $=id=>fields[id]??=el();
  const saved=[];
  const ctx=vm.createContext({
    $,window:el(),document:{createElement:el},voiceMode:"",speechId:"sample",
    currentSpeech:{turns:[0,1,2].map(i=>({at:i*10,end:i*10+5}))},
    updateVoiceButtons(){},closeVoiceEditor(){},saved
  });
  const run=src=>vm.runInContext(src,ctx);
  run(fs.readFileSync(path.join(__dirname,"../web/live.js"),"utf8"));
  run("saveChange=(id,mark)=>saved.push(mark); newMark=(tag,spans,note)=>({tag,spans,note})");
  return {run,$,saved};
}

test("batch tools appear at two turns and hide on deselect or clear",()=>{
  const {run,$}=setup();
  for (const count of [0,1,2,3,2,1,0,2]) {
    run(`picks.clear(); for(let i=0;i<${count};i++) picks.add(i); updatePick()`);
    assert.equal($("batchTools").hidden,count<2);
    if(count>=2) assert.equal($("picked").textContent,"已選 "+count+" 段");
  }
  $("clearPick").onclick();
  assert.equal($("batchTools").hidden,true);
  assert.equal(run("picks.size"),0);
});

test("batch note saves the selected spans only and single-turn correction stays inline",()=>{
  const {run,$,saved}=setup();
  const buttons=$("tagOptions").children;
  assert.equal(buttons.some(b=>b.dataset.tag==="校正"),false);
  assert.equal(run('markTags.includes("校正")'),true);
  run('picks.add(2); applyMark("待辦")');
  assert.equal(saved.length,0);
  run("picks.add(0); updatePick()");
  buttons.find(b=>b.dataset.tag==="備註").onclick();
  $("markText").value="試辦四週";
  $("saveMark").onclick();
  assert.deepEqual(JSON.parse(JSON.stringify(saved)),[
    {tag:"備註",note:"試辦四週",spans:[{start:0,end:5},{start:20,end:25}]}
  ]);
  assert.equal($("batchTools").hidden,true);
  assert.equal($("markEdit").hidden,true);
});
