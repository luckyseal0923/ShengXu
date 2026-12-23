"use strict";

// Only turn references travel over this socket. Audio stays in the existing
// live relay or the original simulation file. No embeddings enter the browser.
let soundReady=false, soundSession=null;
// Local live and simulations use the selected Mac's speaker model. The cloud
// recorder has its own service requirements. Neither can enable the other.
function soundAvailability() {
  const live=!$("livePanel").hidden, sim=!$("simPanel").hidden;
  const local=(live && typeof localRecording==="function" && localRecording()) ||
    (sim && typeof localSimulation==="function" && localSimulation());
  if (local) {
    const ready=localAsrState(live ? "liveAsr" : "simAsr");
    return {local, available:!!(ready.configured && ready.realtime)};
  }
  return {local:false, available:soundReady && (sim || (live && speechReady && minutesReady))};
}
function updateSoundOption() {
  const {local,available}=soundAvailability();
  $("soundSetup").hidden=!signedIn || !$("filePanel").hidden || busy() ||
    ($("livePanel").hidden && $("simPanel").hidden);
  $("soundBadge").textContent=available ? "自動啟用" : "暫不可用";
  const description="手動校正講者後，自動擷取該段聲音。每人累積 3 段有效樣本後，自動校正後續高相似發言。請先取得與會者同意，會中可停用並清除樣本。";
  $("soundInfo").textContent=local ?
    (available ? "由地端 Mac 比對。" : "地端 Mac 尚未就緒，以下功能暫不可用。") + description :
    available ? description : !soundReady ? "聲音模型尚未就緒，仍可手動校正講者。" :
    "智慧錄音尚未就緒。已有逐字稿的模擬仍可比對。";
}
function soundRequested() {
  return signedIn && !signingIn && !busy() && $("filePanel").hidden && soundAvailability().available;
}
const soundNotice="確認後啟用本場聲音比對。聲緒會將每段最多 8 秒的聲音交由管理者的 Mac 工作站透過 LocalGate 比對。手動指定講者或接受聲音建議後會自動取樣。每人滿 3 段有效樣本後，系統會自動校正後續高相似發言，可撤銷或改為只提示。待核對建議隨會議保存。結束後清除聲音特徵，保留原錄音、逐字稿及校正紀錄。";
function soundStatus(text) {
  $("soundStatus").textContent=text;
}
function stopSoundMatch(message="") {
  const s=soundSession;
  soundSession=null;
  const redraw=s && (s.pending.size || directory?.waiting.size || s.tips.size);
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
  $("soundStop").hidden=$("soundAutoLabel").hidden=true;
  $("soundProgress").textContent="";
  $("soundTitle").textContent="本場聲音比對";
  soundStatus(message);
  for (const el of inlineList.querySelectorAll(".sound-result")) el.remove();
  if (redraw && s.id===speechId && currentSpeech) renderTurns();
  else if (s && s.id===speechId && currentSpeech && directory) renderPeople();
}
$("soundStop").onclick=()=>stopSoundMatch("已停止比對。已儲存的講者校正仍保留。");
window.addEventListener("pagehide",()=>stopSoundMatch());
function startSoundMatch(meeting) {
  stopSoundMatch();
  if (!meeting.voice_match) return;
  const s=soundSession={id:meeting.id,queue:[],tips:new Map(),pending:new Set(),dismissed:new Set(),refs:[],seen:0,version:-1,ready:false};
  $("soundPanel").hidden=$("soundStop").hidden=$("soundAutoLabel").hidden=false;
  $("soundAuto").checked=true;
  $("soundAuto").onchange=()=>{ renderPeople(); soundStatus($("soundAuto").checked ?
    "每位講者滿 3 段有效樣本後，只自動校正高相似的新發言。" : "目前只提示，請核對後再接受。"); };
  soundStatus("正在連接本場聲音比對…");
  const fail=()=>{if(soundSession===s) stopSoundMatch("聲音比對已中斷，仍可手動校正。");};
  try {
    const ws=s.ws=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+
      "/api/meetings/"+meeting.id+"/voice-match");
    s.timeout=setTimeout(fail,12000);
    ws.onopen=()=>ws.send(tabKey || "device");
    ws.onclose=ws.onerror=fail;
    ws.onmessage=async e=>{
      if (soundSession!==s) return;
      const msg=JSON.parse(e.data);
      clearTimeout(s.timeout);
      if (msg.action==="ready") {
        s.ready=true;
        soundStatus("已啟用。手動改講者就會自動取樣，請選至少 2 秒的清晰單人發言。講者已正確時可按「採用此聲音」。");
        s.heartbeat=setInterval(()=>enqueueSound(s,{action:"sync"}),12000);
        refreshSoundMatch();
      } else {
        if (msg.applied && s.id===speechId) {
          try {
            await refreshVoiceProjection(s.id);
            if (s===soundSession) soundStatus("已自動校正為 "+voiceName(msg.applied)+"。可在發言旁撤銷。");
          } catch {
            if (s===soundSession) soundStatus("已儲存自動校正，但畫面尚未同步。請稍後核對。");
          }
        }
        if (s!==soundSession) return;
        receiveSound(s,msg);
        s.inflight=null;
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
    if (job.action==="compare") job.quiet=$("soundAuto").checked;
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
function confirmationReason(msg) {
  if (!$("soundAuto").checked) return "目前只提示";
  if (msg.eligible) return "比對時正在編輯、選取發言或更新樣本";
  return reviewText(msg.reviewReason);
}
function reviewText(reason) {
  return ({
    manual:"比對時未能自動套用，請核對講者",
    examples:"這句之前未滿 3 段有效樣本",
    short:"這句不足 2 秒",
    earlier:"這句在最近一次取樣完成前已出現",
    close:"與兩位講者的相似度太接近",
    inconsistent:"這位講者的 3 段樣本差異較大",
    similarity:"這句與樣本的相似度未達自動校正門檻"
  })[reason] || "講者資料已更新";
}
function showSoundCounts(s) {
  if (s.counts) $("soundProgress").textContent=Object.entries(s.counts)
    .map(([who,n])=>voiceName(who)+" "+n+"/3").join("　·　");
}
function receiveSound(s,msg) {
  const previous=s.refs;
  const ref=msg.ref || s.inflight?.ref;
  const hadTip=s.tips.has(ref);
  let applying=false, deferred=false;
  s.refs=msg.refs || [];
  if (previous.some(ref=>!s.refs.includes(ref))) {
    s.tips.clear();
    if (!s.refs.length) soundStatus("樣本已移除。請重新指定一段清楚的發言。");
  }
  $("soundTitle").textContent="本場聲音比對 · "+s.refs.length+" 段樣本";
  if (msg.counts) {
    s.counts=msg.counts;
    showSoundCounts(s);
  }
  if (msg.reset?.length) soundStatus("已清除 "+msg.reset.map(voiceName).join("、")+" 的樣本。重新確認 3 段後才能再自動校正。");
  if (msg.action==="learn") {
    if (msg.learned) {
      const n=msg.counts?.[msg.learned] || 1;
      soundStatus("已採用 "+voiceName(msg.learned)+" 的聲音。"+(!$("soundAuto").checked ? "目前只提示。" :
        n<3 ? "再確認 "+(3-n)+" 段有效發言即可自動校正。" : "樣本已足夠。高相似的新發言會自動校正，可隨時撤銷。"));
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
  if (msg.suggestion && s.id===speechId && msg.version===markData.version &&
      !currentSpeech?.voices?.[msg.ref-1] && !s.dismissed.has(msg.ref)) {
    // Keep manual work ahead of automation. The server rechecks the exact
    // proposal and revision on this socket before storing the correction.
    if (msg.eligible && $("soundAuto").checked && !simulationRun?.closing && !currentSpeech.final &&
        !voiceBusy && !voiceMode && !editTag && !inlineDraft && !inlinePending.size &&
        !picks.size && !s.queue.some(job=>job.action==="learn")) {
      applying=true;
      s.queue.unshift({action:"apply",ref:msg.ref});
    } else if (msg.check && $("soundAuto").checked) {
      deferred=true;
      const checks=currentSpeech.checks || [];
      currentSpeech.checks=[...checks.filter(c=>c.id!==msg.check.id),msg.check];
      s.tips.delete(ref);
    } else {
      if (msg.checkFailed) soundStatus("待核對清單未儲存這句，請在發言旁確認。");
      s.tips.set(msg.ref,{who:msg.suggestion,reason:confirmationReason(msg)});
    }
  }
  const settled=!applying && (msg.action==="compare" || msg.action==="apply") && s.pending.delete(ref);
  if (s.id===speechId && currentSpeech && !currentSpeech.final &&
      (deferred || (settled && directory?.waiting.size) || hadTip!==s.tips.has(ref) || msg.action==="learn" || previous.some(r=>!s.refs.includes(r)))) {
    renderTurns();
  } else {
    refreshSoundMatch();
    if (s.id===speechId && currentSpeech && directory && typeof renderPeople==="function") renderPeople();
  }
}
function queueSoundComparisons() {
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
  const learning=[s.inflight,...s.queue].filter(j=>j?.action==="learn").map(j=>j.ref);
  if (s.refs.length || learning.length) {
    for (let i=s.seen;i<turns.length;i++) {
      const t=turns[i];
      if (t.end-t.at>=1.5 && !s.dismissed.has(i+1) && !currentSpeech.voices?.[i] && (s.refs.some(r=>r<i+1) || learning.some(r=>r<i+1)) &&
          !s.pending.has(i+1)) {
        s.pending.add(i+1);
        enqueueSound(s,{action:"compare",ref:i+1});
      }
    }
  }
  s.seen=turns.length;
}
function refreshSoundMatch() {
  queueSoundComparisons();
  const s=soundSession;
  if (!s?.ready || s.id!==speechId || !currentSpeech || currentSpeech.final || simulationRun?.closing) return;
  for (let i=0;i<currentSpeech.turns.length;i++) drawSoundRow(s,i);
}
function drawSoundRow(s,i) {
  const row=rowAt(i);
  if (!row) return;
  const ref=i+1, t=currentSpeech.turns[i], group=pieces(t,i);
  if (currentSpeech.voices?.[i]) s.tips.delete(ref);
  const suggestion=s.tips.get(ref), tip=suggestion?.who;
  const enrolled=s.refs.includes(ref);
  const canLearn=group.length===1 && group[0].who && !directory.waiting.has(group[0].who) && !directory.checks.has(ref) && t.end-t.at>=2;
  const stamp=JSON.stringify([suggestion,enrolled,canLearn,group[0]?.who,tip && voiceName(tip),enrolled && voiceName(group[0]?.who)]);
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
      if (s!==soundSession || s.id!==speechId || s.tips.get(ref)!==suggestion || voiceBusy || editTag || voiceMode) return;
      take.disabled=true;
      if (await saveVoiceEdit({action:"assign",refs:[ref],target:tip},true)) s.tips.delete(ref);
      take.disabled=false;
    });
    const skip=smallButton("維持原判斷",()=>{
      s.dismissed.add(ref);
      s.tips.delete(ref);
      renderTurns();
    });
    box.classList.add("sound-tip");
    take.title="確認講者並嘗試將這一段加入本場聲音樣本";
    box.append(element("span","可能是 "+voiceName(tip)+"。"+suggestion.reason+"，請確認。"),take,skip);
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

// A review contains only timing and a proposed speaker. The final transcript
// may have different turn boundaries, so never accept a guessed row index.
function renderVoiceChecks() {
  const list=$("checkRows"), panel=$("voiceChecks");
  const checks=(currentSpeech.checks || []).filter(c=>!c.ref || !currentSpeech.voices?.[c.ref-1]);
  panel.hidden=!checks.length;
  $("checkCount").textContent="待核對講者 · "+checks.length+" 句";
  const stamp=JSON.stringify([stampVoice(),checks,[...directory.codes],currentSpeech.names,currentSpeech.aliases]);
  if (list.dataset.stamp===stamp) return;
  list.dataset.stamp=stamp;
  list.replaceChildren();
  for (const c of checks.sort((a,b)=>a.at-b.at)) {
    const index=c.ref-1, turn=currentSpeech.turns[index], card=element("div","","suggest-card");
    const target=turn && directory.available.has(c.who) && c.who!==voiceKey(turn);
    const unnumbered=turn && voiceKey(turn) && !directory.codes.has(voiceKey(turn));
    const title=displayClock(c.at)+(turn ? "　"+(unnumbered?"講者待核對":voiceName(voiceKey(turn))) : "");
    const jump=smallButton(title,()=>{
      const i=turn ? index : currentSpeech.turns.findIndex(t=>(t.end ?? t.at)>=c.at);
      rowAt(i)?.scrollIntoView({block:"center"});
      rowAt(i)?.focus({preventScroll:true});
    });
    card.append(jump);
    if (turn) card.append(turnAudioButton(turn,index));
    card.append(element("p",turn?.text || "整場轉錄的斷句已改變，請點時間核對附近發言。"));
    const info=element("p",(target ? "可能是 "+voiceName(c.who)+"。" : "")+reviewText(c.reason)+"。","hint");
    card.append(info);
    const valid=()=>stamp===list.dataset.stamp && !voiceBusy && !editTag && !voiceMode;
    if (target) card.append(smallButton("接受 "+voiceName(c.who),async()=>{
      if (!valid()) return;
      try {
        await saveVoiceEdit({action:"assign",refs:[c.ref],target:c.who},true);
      } catch (err) { info.textContent=err.message; }
    }));
    const keep=smallButton(unnumbered?"保留為新講者":turn?"維持原判斷":"已核對",async()=>{
      if (!valid()) return;
      keep.disabled=true;
      const id=speechId;
      try {
        const data=await (await api("/api/meetings/"+id+"/marks/"+c.id,{method:"DELETE"})).json();
        if (speechId!==id) return;
        if (soundSession?.id===id && c.ref) soundSession.dismissed.add(c.ref);
        adoptMarks(data);
        await refreshVoiceProjection(id);
      } catch (err) { info.textContent=err.message; }
      finally { keep.disabled=false; }
    });
    card.append(keep);
    list.append(card);
  }
}
