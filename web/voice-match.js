"use strict";

// Only turn references travel over this socket. Audio stays in the existing
// live relay or the original simulation file. No embeddings enter the browser.
let soundReady=false, soundSession=null;
function updateSoundOption() {
  const option=$("soundOpt");
  option.disabled=!soundReady || !signedIn || busy() || signingIn || ($("simPanel").hidden && !speechReady);
  if (signedIn && !soundReady) $("soundInfo").textContent="聲音模型尚未就緒。一般講者校正仍可使用。";
  else if (soundReady) $("soundInfo").textContent="需取得同意。校正單段講者後，只在聲緒伺服器記憶體比對本場聲音。會後清除聲音特徵，保留錄音和校正。";
}
$("soundOpt").onchange=()=>{
  if (!$("soundOpt").checked) return;
  const live=$("simPanel").hidden;
  const msg=(live?"即時錄音會一併啟用 Deepgram 雲端轉錄並使用額度。":"")+
    "聲緒會在伺服器暫存本場的聲音特徵，即時錄音另暫存最近 3 分鐘音訊。只用於提示講者，結束或關閉後清除。原錄音、逐字稿與已確認的校正仍會保存。已取得與會者同意並符合機構規範？";
  if (!confirm(msg)) $("soundOpt").checked=false;
  else if (live) $("autoSpeech").checked=true;
};
function soundStatus(text) {
  $("soundStatus").textContent=text;
}
function stopSoundMatch(message="") {
  const s=soundSession;
  soundSession=null;
  if (s) {
    clearInterval(s.heartbeat);
    clearTimeout(s.timeout);
    if (s.ws) {
      s.ws.onclose=s.ws.onerror=s.ws.onmessage=s.ws.onopen=null;
      if (s.ws.readyState===WebSocket.OPEN) s.ws.send("stop");
      s.ws.close();
    }
    s.queue.length=0;
    s.tips.clear();
  }
  $("soundPanel").hidden=!message;
  $("soundStop").hidden=true;
  $("soundTitle").textContent="本場聲音比對";
  soundStatus(message);
  for (const el of inlineList.querySelectorAll(".sound-result")) el.remove();
}
$("soundStop").onclick=()=>stopSoundMatch("已停止比對。已儲存的講者校正仍保留。");
window.addEventListener("pagehide",()=>stopSoundMatch());
function startSoundMatch(meeting) {
  stopSoundMatch();
  if (!meeting.voice_match) return;
  const s=soundSession={id:meeting.id,queue:[],tips:new Map(),dismissed:new Set(),refs:[],seen:0,version:-1,ready:false};
  $("soundPanel").hidden=$("soundStop").hidden=false;
  soundStatus("正在連接本場聲音比對…");
  const fail=()=>{if(soundSession===s) stopSoundMatch("聲音比對已中斷，仍可手動校正。");};
  try {
    const ws=s.ws=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+
      "/api/meetings/"+meeting.id+"/voice-match");
    s.timeout=setTimeout(fail,12000);
    ws.onopen=()=>ws.send(tabKey || "device");
    ws.onclose=ws.onerror=fail;
    ws.onmessage=e=>{
      if (soundSession!==s) return;
      const msg=JSON.parse(e.data);
      clearTimeout(s.timeout);
      if (msg.action==="ready") {
        s.ready=true;
        soundStatus("選擇至少 2 秒、單人清晰的發言，直接改講者，或按「採用此聲音」。");
        s.heartbeat=setInterval(()=>enqueueSound(s,{action:"sync"}),12000);
        refreshSoundMatch();
      } else {
        s.inflight=null;
        receiveSound(s,msg);
      }
      void pumpSound(s);
    };
  } catch { fail(); }
}
function enqueueSound(s,job) {
  if (s!==soundSession) return;
  if (job.action==="sync" && s.queue.some(t=>t.action==="sync")) return;
  if (job.action==="learn") s.queue.unshift(job);
  else s.queue.push(job);
  void pumpSound(s);
}
async function pumpSound(s) {
  if (s!==soundSession || !s.ready || s.inflight || !s.queue.length) return;
  const job=s.inflight=s.queue.shift();
  try {
    s.timeout=setTimeout(()=>{
      if (s===soundSession) stopSoundMatch("聲音比對逾時，可繼續手動校正。");
    },28000);
    const run=simulationRun;
    if (job.action==="compare" && run?.seed && !run.closing && run.meeting?.id===s.id &&
        (run.seed.turns[job.ref-1]?.end ?? Infinity)>Math.max(s.saved || 0,run.saved || 0)) {
      // The replay UI can be ahead of its periodic server checkpoint.
      s.saved=(await savePlayback(run,"progress")).position;
    }
    if (s===soundSession) s.ws.send(JSON.stringify(job));
  } catch {
    if (s===soundSession) stopSoundMatch("聲音比對暫時無法使用，錄音和校正仍可繼續。");
  }
}
function learnSound(ref,id) {
  const s=soundSession;
  if (!s || s.id!==speechId || currentSpeech.final) return;
  soundStatus("講者已儲存，正在檢查這段聲音…");
  enqueueSound(s,{action:"learn",ref,id});
}
function receiveSound(s,msg) {
  const previous=s.refs;
  s.refs=msg.refs || [];
  if (previous.some(ref=>!s.refs.includes(ref))) {
    s.tips.clear();
    if (!s.refs.length) soundStatus("樣本已移除。請重新指定一段清楚的發言。");
  }
  $("soundTitle").textContent="本場聲音比對 · "+s.refs.length+" 段樣本";
  if (msg.action==="learn") {
    if (msg.learned) {
      soundStatus("已採用 "+voiceName(msg.learned)+" 的聲音。後續有相似發言時會提示，請核對後再接受。");
      // Catch up on recent speech without rescanning an entire long recording.
      const count=s.id===speechId ? currentSpeech?.turns.length || 0 : s.seen;
      s.seen=Math.max(Math.min(s.seen,msg.ref),count-10);
      for (const ref of s.tips.keys()) if (ref>msg.ref) s.tips.delete(ref);
    } else {
      const reasons={short:"發言不足 2 秒",quiet:"有效語音不足或有失真",overlap:"時間與其他發言重疊",
        audio:"原音無法擷取或超過暫存時間",pending:"發言尚未同步",limit:"本場樣本已滿",invalid:"這段校正已變更"};
      soundStatus("講者校正仍保留。"+(reasons[msg.reason] || "此段無法取樣")+"，請選另一段單人發言。");
    }
  }
  if (msg.suggestion && s.id===speechId && msg.version===markData.version && !currentSpeech?.voices?.[msg.ref-1]) {
    s.tips.set(msg.ref,msg.suggestion);
  }
  refreshSoundMatch();
}
function refreshSoundMatch() {
  const s=soundSession;
  if (!s) return;
  const here=s.id===speechId && currentSpeech && !currentSpeech.final && !simulationRun?.closing;
  $("soundPanel").hidden=!here;
  if (!here || !s.ready) return;
  if (s.version!==markData.version) {
    s.version=markData.version;
    enqueueSound(s,{action:"sync"});
  }
  const turns=currentSpeech.turns;
  if (s.refs.length) {
    for (let i=s.seen;i<turns.length;i++) {
      const t=turns[i];
      if (t.end-t.at>=1.5 && !s.dismissed.has(i+1) && !currentSpeech.voices?.[i] && s.refs.some(r=>r<i+1) &&
          !s.queue.some(j=>j.action==="compare" && j.ref===i+1)) {
        enqueueSound(s,{action:"compare",ref:i+1});
      }
    }
  }
  s.seen=turns.length;
  for (let i=0;i<turns.length;i++) drawSoundRow(s,i);
}
function drawSoundRow(s,i) {
  const row=rowAt(i);
  if (!row) return;
  const ref=i+1, t=currentSpeech.turns[i], group=pieces(t,i);
  if (currentSpeech.voices?.[i]) s.tips.delete(ref);
  const tip=s.tips.get(ref);
  const enrolled=s.refs.includes(ref);
  const canLearn=group.length===1 && group[0].who && t.end-t.at>=2;
  const stamp=JSON.stringify([tip,enrolled,canLearn,group[0]?.who,tip && voiceName(tip)]);
  const old=row.querySelector(".sound-result");
  if (old?.dataset.state===stamp) return;
  if (!old && !tip && !enrolled && !canLearn) return;
  if (row===inlineList.lastElementChild && atLiveEdge()) requestFollow();
  old?.remove();
  if (!tip && !enrolled && !canLearn) return;
  const box=element("div","","sound-result");
  box.dataset.state=stamp;
  if (tip) {
    const take=smallButton("接受",async()=>{
      if (s!==soundSession || s.id!==speechId || s.tips.get(ref)!==tip || voiceBusy || editTag || voiceMode) return;
      take.disabled=true;
      if (await saveVoiceEdit({action:"assign",refs:[ref],target:tip},true,false)) s.tips.delete(ref);
      take.disabled=false;
    });
    const skip=smallButton("維持原判斷",()=>{
      s.dismissed.add(ref);
      s.tips.delete(ref);
      drawSoundRow(s,i);
    });
    box.classList.add("sound-tip");
    box.append(element("span","聲音相似，可能是 "+voiceName(tip)),take,skip);
  } else if (enrolled) {
    box.append(element("span","✓ 本場聲音樣本 · "+voiceName(group[0].who)));
  } else {
    const learn=smallButton("採用此聲音",async()=>{
      if (s!==soundSession || s.id!==speechId || voiceBusy || voiceMode || editTag) return;
      learn.disabled=true;
      await saveVoiceEdit({action:"assign",refs:[ref],target:group[0].who},true);
      learn.disabled=false;
    });
    learn.title="確認目前講者，並用這一段聲音比對後續發言";
    box.append(learn);
  }
  row.querySelector(".inline-bar").after(box);
}
