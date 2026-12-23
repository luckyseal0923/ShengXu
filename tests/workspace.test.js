"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"), path=require("node:path"), vm=require("node:vm");
const read=name=>fs.readFileSync(path.join(__dirname,"../web/"+name+".js"),"utf8");
const search=vm.runInNewContext(read("library").split("const library=")[0]+"\nrecordingPage");
test("library filters source, title, date, and issues before paging",()=>{
  const list=Array.from({length:16},(_,i)=>({id:String(i),created_at:new Date(2026,11,17).getTime()/1000,
    source:"upload",state:"complete",filename:"第"+i+"次.mp3",speech:{topic:"教學會議"}}));
  list[2].practice=true;
  list[3].source="simulation";
  list[4].drive={status:"interrupted"};
  list[15].speech.minutes={status:"complete"};
  assert.equal(search(list,"","all",2).items[0].id,"6");
  assert.equal(search(list,"","all",99).items.length,4);
  assert.equal(search(list,"教學 2026-12-17 第１次","upload",2).items[0].id,"1");
  assert.equal(search(list,"","simulation",1).total,2);
  assert.equal(search(list,"","summary",1).items[0].id,"15");
  assert.equal(search(list,"","attention",1).items[0].id,"4");
  assert.equal(search(list,"無符合","all",1).total,0);
});
function uploader(options={}) {
  const log=[], messages=[], removed=[];
  const queue={};
  const retry={hidden:true};
  const c={$:id=>{assert.equal(id,"retry");return retry},epoch:1, signedIn:true, speechId:"",savingMeeting:"",dbPromise:queue, draining:false, drainTask:null,
    async all(store,q){assert.equal(q,queue);return store==="parts"?
      [{id:"A",key:"A1",index:1},{id:"B",key:"B0",index:0},{id:"A",key:"A0",index:0}].filter(p=>!removed.includes(p.key)):
      [{id:"A",finished:true},{id:"B",finished:true}]},
    async api(url){log.push(url);if(options.switch)c.epoch++; if(url.includes("/A/"))throw Error("待補傳")},
    async del(store,key,q){assert.equal(q,queue);removed.push(key)},
    message(t){messages.push(t)},async refresh(){}};
  const src=read("app");
  vm.runInNewContext(src.slice(src.indexOf("async function drain()"),src.indexOf("function warnWhileRecording")),c);
  return {c,log,messages,removed,retry};
}
test("a blocked meeting retains its pending chunks while another finishes",async()=>{
  const {c,log,messages,removed,retry}=uploader();
  await c.drain();
  assert.equal(retry.hidden,false);
  assert.deepEqual(removed,["B0","B"]);
  assert.ok(log.at(-1).endsWith("/B/finish"));
  assert.equal(log.filter(s=>s.includes("/A/")).length,1);
  assert.match(messages.at(-1),/待補傳/);
});
test("a session change stops a drain before processing further recordings",async()=>{
  const {c,log,messages}=uploader({switch:true});
  await c.drain();
  assert.equal(log.length,1);
  assert.equal(messages.length,0);
});
