"use strict";

// Match the 16 kHz stream clock, including the worklet startup silence.
// Older turns fall back to the server's existing recording parts.
const turnRate=16000;
class RecentAudio {
  constructor(seconds=360) {
    this.data=new Int16Array(seconds*turnRate);
    this.total=0;
  }
  add(buffer) {
    const frame=new Int16Array(buffer);
    const offset=this.total%this.data.length;
    const count=Math.min(frame.length,this.data.length-offset);
    this.data.set(frame.subarray(0,count),offset);
    if (count<frame.length) this.data.set(frame.subarray(count));
    this.total+=frame.length;
  }
  read(start,end) {
    if (start<Math.max(0,this.total-this.data.length) || end>this.total || end<=start) return null;
    const offset=start%this.data.length;
    const out=new Int16Array(end-start);
    const count=Math.min(out.length,this.data.length-offset);
    out.set(this.data.subarray(offset,offset+count));
    if (count<out.length) out.set(this.data.subarray(0,out.length-count),count);
    return out;
  }
}

let turnPlayback=null;
function turnAudioLabel(button,t,playing) {
  button.textContent=playing ? "■ 停止" : "▶ 回聽";
  button.setAttribute("aria-label",(playing?"停止回聽 ":"回聽 ")+displayClock(t.at));
  button.setAttribute("aria-pressed",String(playing));
}
function turnAudioButton(t,index) {
  const b=smallButton("",()=>void playTurnAudio(t,index));
  b.classList.add("turn-listen");
  b.dataset.turn=index;
  turnAudioLabel(b,t,turnPlayback?.index===index && turnPlayback.id===speechId);
  b.disabled=!(t.end>t.at && t.end-t.at<=90);
  b.title=b.disabled ? "這段缺少可用的起訖時間或超過 90 秒" : "只播放這段原音，再按一次停止";
  return b;
}
function stopTurnAudio(resume=true) {
  const p=turnPlayback;
  if (!p) return;
  turnPlayback=null;
  p.abort.abort();
  try {p.qualityReference?.();} catch {}
  if (p.source) {
    p.source.onended=null;
    p.source.stop();
    p.source.disconnect();
  }
  if (p.own && p.audio) void p.audio.close().catch(()=>{});
  if (speechId===p.id) {
    const b=rowAt(p.index)?.querySelector(".turn-listen");
    if (b) turnAudioLabel(b,p.t,false);
    for (const el of $("checkRows")?.querySelectorAll?.('[data-turn="'+p.index+'"]') || []) turnAudioLabel(el,p.t,false);
  }
  if (typeof syncPanelPlayback==="function") syncPanelPlayback();
  if (resume && p.resume && p.run===simulationRun && !p.run.lost && !p.run.closing) void playSim(p.run);
  resumeFollow();
}
async function playTurnAudio(t,index) {
  if (turnPlayback?.index===index && turnPlayback.id===speechId) return stopTurnAudio();
  const run=simulationRun?.meeting?.id===speechId ? simulationRun : null;
  if (run?.closing) return;
  const resume=!!run && (!simAudio.paused || !!turnPlayback?.resume);
  stopTurnAudio(false);
  const p=turnPlayback={t,index,id:speechId,run,resume,abort:new AbortController()};
  if (typeof syncPanelPlayback==="function") syncPanelPlayback();
  const b=rowAt(index)?.querySelector(".turn-listen");
  if (b) turnAudioLabel(b,t,true);
  for (const el of $("checkRows")?.querySelectorAll?.('[data-turn="'+index+'"]') || []) turnAudioLabel(el,t,true);
  if (resume) {
    simAudio.pause();
    $("simToggle").textContent="繼續播放";
    simMessage("正在回聽單段，結束後從原進度繼續。");
  }
  try {
    const live=capture?.meeting.id===p.id && capture.running ? capture : null;
    p.own=!live?.audio;
    p.audio=live?.audio || new AudioContext();
    if (p.audio.state!=="running") await p.audio.resume();
    if (turnPlayback!==p) return;
    const start=Math.round(t.at*turnRate), end=Math.round(t.end*turnRate);
    let pcm=live?.recentAudio?.read(start,end);
    if (!pcm) {
      // Replay can display a turn a few seconds before its periodic checkpoint.
      if (run?.seed) await savePlayback(run,"progress");
      if (turnPlayback!==p) return;
      const path="/api/meetings/"+p.id+"/turn-audio/"+(index+1)+"?start="+start+"&end="+end;
      pcm=new Int16Array(await (await api(path,{signal:p.abort.signal})).arrayBuffer());
    }
    if (turnPlayback!==p) return;
    if (speechId!==p.id || currentSpeech?.turns[index]?.at!==t.at ||
        currentSpeech.turns[index].end!==t.end) return stopTurnAudio();
    const clip=p.audio.createBuffer(1,pcm.length,turnRate);
    const samples=clip.getChannelData(0);
    for (let i=0;i<pcm.length;i++) samples[i]=pcm[i]/32768;
    const source=p.audio.createBufferSource();
    source.buffer=clip;
    source.connect(p.audio.destination);
    if(typeof withRecordingQuality==="function") p.qualityReference=withRecordingQuality("reference",source,p.audio);
    source.onended=()=>{if (turnPlayback===p) stopTurnAudio();};
    source.start();
    p.source=source;
  } catch (err) {
    if (turnPlayback!==p) return;
    stopTurnAudio();
    if (speechId===p.id) inlineNotice(index,"無法回聽。"+err.message,true);
  }
}
window.addEventListener("pagehide",()=>stopTurnAudio(false));
