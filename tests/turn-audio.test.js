const {test} = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const script = fs.readFileSync(path.join(__dirname,"../web/turn-audio.js"),"utf8");

test("microphone buffer returns exactly the selected interval even over wraparound",()=>{
  const audio=vm.runInNewContext(script+"\nnew RecentAudio(1)",{window:{addEventListener(){}}});
  const frame=Int16Array.from({length:15000},(_,i)=>i);
  audio.add(frame.buffer);
  audio.add(Int16Array.from({length:3200},(_,i)=>15000+i).buffer);
  assert.equal(audio.read(0,100),null);
  assert.equal(audio.read(18000,19000),null);
  const pcm=audio.read(15998,16002);
  assert.deepEqual(Array.from(pcm),[15998,15999,16000,16001]);
  assert.equal(audio.read(2200,18200).length,16000);
});

test("replay pauses, plays only one clip, and resumes only if it was playing",async()=>{
  const t={at:3,end:5},run={meeting:{id:"one"},seed:{}},fields={simToggle:{}};
  let source, played=0, checkpoints=0;
  const state=vm.createContext({
    $:id=>fields[id],window:{addEventListener(){}},AbortController,
    rowAt:()=>null,speechId:"one",capture:null,simulationRun:run,currentSpeech:{turns:[t]},
    simAudio:{currentTime:45,paused:false,pause(){this.paused=true;}},
    playSim(){played++;},savePlayback(){checkpoints++;},simMessage(){},resumeFollow(){},
    api:async path=>{
      assert.equal(path,"/api/meetings/one/turn-audio/1?start=48000&end=80000");
      return {arrayBuffer:async()=>new ArrayBuffer(64000)};
    },
    AudioContext:class {
      state="running";
      createBuffer(n,len,rate){return {len,rate,getChannelData:()=>new Float32Array(len)};}
      createBufferSource(){return source={connect(){},stop(){},start(){},disconnect(){}};}
      async close(){}
    }
  });
  vm.runInContext(script,state);
  await state.playTurnAudio(t,0);
  assert.equal(state.simAudio.paused,true);
  assert.equal(source.buffer.len/source.buffer.rate,2);
  source.onended();
  assert.equal(played,1);
  assert.equal(state.simAudio.currentTime,45);
  await state.playTurnAudio(t,0);
  await state.playTurnAudio(t,0);
  assert.equal(played,1);
  assert.equal(checkpoints,2);
  assert.equal(source.onended,null);
});
