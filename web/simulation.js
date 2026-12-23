"use strict";

// Source audio is immutable. Each run owns its transcript, feedback and summaries.
const simAudio = $("simPlayer");
let simulationRun = null, simPicked = null, simSources = [], simRate = 1;
const simPath = id => "/api/meetings/" + id + "/simulate";
const localSimulation = () => $("simLocal").checked;
function modelChoiceChanged() {
  $("simGemini").checked = false;
  updateSimControls();
  updateSoundOption();
}
function simMessage(text, error = false) {
  $("simStatus").textContent = text;
  $("simStatus").classList.toggle("error", error);
}
function simSource() {
  return simSources.find(m=>m.id === $("simSource").value);
}
function reusable(m) {
  return m?.speech?.status === "complete" && m.speech.has_text;
}
function sourceLabel(m) {
  return (m.speech?.topic || m.filename || "會議錄音") + " · " + new Date(m.created_at*1000).toLocaleString("zh-TW");
}
function loadSimList(list) {
  const box = $("simSource"), selected = box.value;
  const hadTranscript = reusable(simSource());
  simSources = list.filter(m=>m.state === "complete");
  box.replaceChildren(new Option("請選擇錄音",""));
  for (const m of simSources) {
    box.add(new Option((reusable(m) ? "有逐字稿｜" : "") + sourceLabel(m), m.id));
  }
  box.value = simSources.some(m=>m.id === selected) ? selected : "";
  if (!simulationRun && !hadTranscript && reusable(simSource())) {
    $("simReplay").checked = true;
    simMessage("完整逐字稿已就緒。已選擇省額度重播。");
  }
  updateSimControls();
}
function updateSimControls() {
  const blocked = !signedIn || busy() || signingIn;
  const saved = simSource();
  const canReplay = !!reusable(saved);
  const local = localSimulation();
  const ready = localAsrState("simAsr");
  updateAsrSelect("simAsr",local,blocked);
  const worker = localModelSettings.transport === "worker";
  $("simCloud").disabled = $("simLocal").disabled = blocked;
  $("simReloadModels").disabled = blocked;
  $("simWays").hidden = local;
  $("simSource").disabled = $("simPick").disabled = blocked;
  $("simGemini").disabled = blocked || !(local ? localModelSettings.summary : minutesReady);
  $("simReplay").disabled = blocked || !canReplay;
  $("simStream").disabled = blocked || !speechReady;
  const valid = local ? ready.configured && ready.realtime!==false && localWarmState("simAsr")?.ready!==false && !!(simPicked || saved) :
    $("simReplay").checked ? canReplay : speechReady && !!(simPicked || saved);
  $("simBegin").disabled = blocked || !valid;
  $("simSummaryLabel").textContent = local ? "用地端 " + (localModelSettings.summary_model || "qwen3:14b") + " 整理這次模擬" : "用 Gemini 整理這次模擬";
  if (local) updateAsrStatus("simAsr",ready);
  $("simModelStatus").textContent = local ? "播放時同步顯示文字與講者，同一講者沿用編號，結束後校正全稿。" :
    "雲端版可使用真實串流，或直接重播已有逐字稿。";
  $("simGemHint").textContent = local ?
    (worker ? "音檔先儲存在聲緒，播放到的音訊以 HTTPS 分段傳到 Mac mini 的 LocalGate 辨識；工作完成後移除 Mac 的工作音檔暫存。會後可由 Ollama 整理完整內容與標記。" :
      "播放到的音訊透過 LocalGate 由地端模型分段辨識；選用摘要時，會後交由 Ollama 整理完整內容與標記。") + "不會送 Deepgram 或 Gemini。" :
    "依音檔時間每約 5 分鐘送出已播放的逐字稿、會議筆記、會前資料、參考文字、術語、標記、校正與備註，結束時再整理全稿。會使用 Google API 額度。";
  if (!simulationRun) {
    $("simBegin").textContent = simPicked ? "上傳並開始模擬" : "開始模擬";
    $("simNow").textContent = simPicked?.file.name || (saved && sourceLabel(saved)) || "尚未選擇音檔";
    $("simName").textContent = !signedIn ? "請先連線再選擇音檔。" :
      !saved && !simPicked ? "可選現有錄音或新檔案。標有「有逐字稿」的錄音可直接重播。" :
      local ? "邊播放邊以地端模型辨識文字與講者；同一講者沿用編號，會後再核對整場。" :
      canReplay ? "可直接重播，原始逐字稿和標記不會更動。" :
      saved?.speech?.status === "working" ? "整場轉錄中，完成後將自動選擇省額度重播。" :
      saved?.speech?.status === "failed" ? "整場轉錄失敗，可從歷史錄音清單重試整場轉錄。" :
      "尚無完整逐字稿。首次可用真實串流，完成整場轉錄後就能省額度重播。";
  }
}
function resetSimClock() {
  $("simTime").textContent = "00:00:00";
  $("simLength").textContent = "--:--:--";
  $("simProgress").value = 0;
}
async function chooseSaved(id) {
  if (busy()) return;
  if (workspaceMode !== "sim" && !await switchMode("sim")) return;
  workspaceMeetings.sim = null;
  syncResult();
  simPicked = null;
  $("simFile").value = "";
  $("simSource").value = id;
  if (reusable(simSource())) $("simReplay").checked = true;
  else $("simStream").checked = true;
  $("simGemini").checked = false;
  $("simCancelPreparation").hidden = true;
  resetSimClock();
  simMessage("");
  updateSimControls();
  $("simPanel").scrollIntoView({block:"start"});
}
$("simSource").onchange = e=>chooseSaved(e.target.value);
$("simPick").onclick = ()=>$("simFile").click();
$("simStream").onchange = $("simReplay").onchange = updateSimControls;
$("simCloud").onchange = $("simLocal").onchange = ()=>{ if(localSimulation()) void ensureLocalWarm("simAsr"); modelChoiceChanged(); };
$("simAsr").onchange = ()=>{ if(localSimulation()) void ensureLocalWarm("simAsr"); updateSimControls(); updateSoundOption(); };
$("simReloadModels").onclick = () => { if (!busy() && signedIn) void speechSettings(); };
$("simFile").onchange = () => {
  const file = $("simFile").files[0];
  if (!file || busy()) return;
  $("simFile").value = "";
  if (!/\.(m4a|mp3|wav|aac|flac|ogg|opus|webm)$/i.test(file.name) || !file.size || file.size>MAX_FILE) {
    return simMessage("請選擇可播放的錄音檔，容量上限為 1 GB。",true);
  }
  workspaceMeetings.sim = null;
  syncResult();
  simPicked = {file, key:newKey(), offset:0};
  $("simSource").value = "";
  $("simStream").checked = true;
  $("simGemini").checked = false;
  resetSimClock();
  updateSimControls();
  simMessage("已選擇 " + fileSize(file.size) + " 的音檔，尚未上傳。");
};
for (const b of document.querySelectorAll("#simDeck [data-rate]")) {
  b.onclick = () => {
    simRate = Number(b.dataset.rate);
    simAudio.playbackRate = simRate;
    for (const other of b.parentElement.children) other.setAttribute("aria-pressed",String(other===b));
  };
}
function playerClock() {
  const duration = simAudio.duration;
  $("simTime").textContent = displayClock(simAudio.currentTime);
  if (Number.isFinite(duration) && duration > 0) {
    $("simLength").textContent = displayClock(duration);
    $("simProgress").value = Math.min(1,simAudio.currentTime/duration);
  } else {
    $("simLength").textContent = "時長待確認";
    $("simProgress").removeAttribute("value");
  }
}
function simPost(path,body,signal) {
  return api(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),signal}).then(r=>r.json());
}
async function importPractice(run,job) {
  while (job.offset < job.file.size) {
    const end = Math.min(job.offset+BLOCK,job.file.size);
    simMessage("正在上傳練習音檔 " + Math.floor(job.offset/job.file.size*100) + "%");
    const result = await (await api("/api/uploads/"+job.key+"?practice=true&offset="+job.offset+"&size="+job.file.size, {
      method:"PUT",signal:run.abort.signal,body:job.file.slice(job.offset,end),
      headers:{"X-ShengXu-Filename":encodeURIComponent(job.file.name),"Content-Type":"application/octet-stream"}
    })).json();
    if (result.id !== job.key || result.received !== end || result.complete !== (end===job.file.size)) {
      throw Error("無法確認練習檔案的上傳進度。");
    }
    job.offset = end;
  }
  return job.key;
}
function simCheck(run) {
  if (run !== simulationRun || run.abort.signal.aborted) throw Error("模擬已取消。");
}
function preparePlayer(run,blob) {
  return new Promise((resolve,reject)=>{
    run.url = URL.createObjectURL(blob);
    const done = err => {
      clearTimeout(deadline);
      simAudio.onloadedmetadata = simAudio.onerror = null;
      if (err) reject(Error("此瀏覽器無法播放音檔，請改用 MP3、M4A 或 WAV。"));
      else { playerClock(); resolve(); }
    };
    const deadline = setTimeout(()=>done(true),25000);
    simAudio.onloadedmetadata = ()=>done(false);
    simAudio.onerror = ()=>done(true);
    simAudio.src = run.url;
    simAudio.playbackRate = simRate;
    simAudio.load();
  });
}
function simSocket(run) {
  const c = capture;
  return new Promise((resolve,reject)=>{
    const ws = c.ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") +
       location.host + "/api/meetings/" + run.meeting.id + "/live");
    const fail = () => {
      if (run !== simulationRun || run.closing || !c.running) return;
      clearTimeout(c.timeout);
      c.running = false;
      showTermStatus();
      simAudio.pause();
      if (!c.ready) reject(Error(c.busy ? "地端即時字幕名額已滿，請稍後再試。" :
        run.meeting.model_provider === "local" ? "無法建立地端串流，請確認 Mac 工作站與網路。" : "無法建立 Deepgram 串流，請確認連線。"));
      else {
        run.lost = true;
        endOptions();
        simMessage("串流已中斷。可保留目前進度或選擇整場核對。",true);
      }
    };
    c.timeout = setTimeout(fail,15000);
    ws.onopen = ()=>ws.send(tabKey || "device");
    ws.onerror = ws.onclose = fail;
    ws.onmessage = event => {
      if (run !== simulationRun || !c.running || run.closing) return;
      const data = JSON.parse(event.data);
      if (data.kind === "stream_busy") { c.busy = true; return fail(); }
      if (data.kind === "ready") {
        clearTimeout(c.timeout);
        c.continuous = run.continuous = data.continuous === true;
        c.ready = true;
        resolve();
      } else if (data.kind === "keyterms") receiveTermStatus(c,data);
      else if (data.kind === "turns") receiveTurns(c,data);
      else if (data.kind === "refresh") void watchSpeech(c.meeting,false);
      else if (data.kind === "status") simMessage(data.text);
      else if (data.kind === "partial") receivePartial(c, data);
    };
  });
}
function reveal(run) {
  if (!run.seed || !currentSpeech || speechId !== run.meeting.id || currentSpeech.final) return;
  const rows = run.seed.turns, pos = simAudio.currentTime;
  const first = currentSpeech.turns.length;
  let next = first;
  while (next < rows.length && (rows[next].end ?? rows[next].at) <= pos) next++;
  if (next > first) {
    currentSpeech.turns.push(...rows.slice(first,next));
    currentSpeech.status = "preview";
    renderTurns(true);
  }
}
function refreshSimulationSpeech(m) {
  if (!simulationRun || simulationRun.closing || simulationRun.meeting?.id !== m.id) {
    if (m.state === "stopped") $("speechState").textContent = "已提前結束 · 以下只保留本次已播放的內容。";
    return;
  }
  if (simulationRun.seed) {
    currentSpeech.names = simulationRun.seed.names;
    $("speechState").textContent = (simulationRun.meeting.model_provider === "local" ? "地端模型模擬" : "省額度重播") + " · 播放到發言結尾時顯示文字。";
    reveal(simulationRun);
  } else $("speechState").textContent = "真實串流 · 使用原音檔時間標記，會後再核對。";
}
function savePlayback(run,action) {
  const position = simAudio.currentTime;
  run.write = run.write.catch(()=>{}).then(async()=>{
    simCheck(run);
    return simPost(simPath(run.meeting.id)+"/progress",{position,action},run.abort.signal);
  });
  return run.write;
}
function tick(run) {
  if (run !== simulationRun || run.closing || !run.initialized) return;
  const pos = simAudio.currentTime;
  playerClock();
  reveal(run);
  if (capture?.ready && capture.running && capture.ws.readyState === WebSocket.OPEN &&
      (pos > run.sent || Date.now()-run.ping > 2000)) {
    capture.ws.send(pos.toFixed(3));
    run.sent = pos;
    run.ping = Date.now();
  }
  if (!simAudio.paused && (pos >= run.saved + 15 || Math.floor(pos/300)>Math.floor(run.saved/300))) {
    checkpoint(run);
  }
}
function checkpoint(run) {
  if (!run || run.saving || run.closing || !run.initialized) return;
  run.saving = true;
  savePlayback(run,"progress").then(m=>{
    if (simulationRun !== run) return;
    if (m.state !== "simulating") {
      disposeRun();
      simMessage("本場已在其他分頁結束。");
      return refresh();
    }
    run.saved = m.position;
    if (run.meeting.checkpoint !== m.checkpoint) {
      run.meeting.checkpoint = m.checkpoint;
      return refresh();
    }
  }).catch(()=>{
    if (simulationRun === run) {
      simAudio.pause();
      $("simToggle").textContent = "繼續播放";
      simMessage("無法儲存進度，請檢查連線再繼續。",true);
    }
  }).finally(()=>{run.saving=false;});
}

function disposeRun() {
  stopTurnAudio(false);
  const run = simulationRun;
  simulationRun = null;
  if (run) {
    clearInterval(run.timer);
    clearTimeout(capture?.timeout);
    run.abort.abort();
    simAudio.onended = simAudio.onerror = simAudio.onloadedmetadata = null;
    simAudio.pause();
    simAudio.removeAttribute("src");
    simAudio.load();
    if (run.url) URL.revokeObjectURL(run.url);
    stopStreaming();
  }
  $("simSetup").hidden = $("simBegin").hidden = false;
  $("simRun").hidden = $("simDecision").hidden = true;
  $("jumpToStop").textContent = "回錄音控制 ↑";
  $("simGemini").checked = false;
  $("simCancelPreparation").hidden = true;
  controls();
}
function clearSimulation() {
  disposeRun();
  simPicked = null;
  $("simFile").value = "";
  loadSimList([]);
  simMessage("");
  resetSimClock();
}
function endOptions() {
  stopTurnAudio(false);
  const run = simulationRun;
  if (!run || run.closing) return;
  simAudio.pause();
  tick(run);
  if (!run.lost && !simAudio.ended) checkpoint(run);
  simMessage("已暫停，請選擇結束方式。");
  $("simToggle").textContent = "繼續播放";
  $("simToggle").disabled = !!run.lost || simAudio.ended;
  $("simDecision").hidden = false;
  $("simEndHint").textContent = "只保留已播進度會停止後續處理。完成整場核對會" +
    (run.seed ? "帶入完整逐字稿" : run.meeting.model_provider === "local" ? "將完整原檔交由地端模型校正文字與講者" : "將完整原檔及可用術語送 Deepgram 轉錄並計費") +
    (run.meeting.auto_minutes ? "，並將全稿、會議筆記、會前資料、文件文字、術語和標記交由" +
      (run.meeting.model_provider === "local" ? "地端 Ollama" : " Gemini") + "整理" : "") + "，包含尚未播放的部分。";
}
async function finishRun(action) {
  stopTurnAudio(false);
  const run = simulationRun;
  if (!run || run.closing) return;
  run.closing = true;
  simAudio.pause();
  const buttons = ["simToggle","simEnd","simSave","simFinish"].map($);
  buttons.forEach(b=>b.disabled=true);
  simMessage("正在保存模擬結果…");
  try {
    if (meetingNote.dirty()) await meetingNote.flush();
    simCheck(run);
    if (run.continuous && !run.lost) {
      run.lost = true;
      await finishContinuous(capture, simAudio.currentTime);
      simCheck(run);
    }
    const m = await savePlayback(run,action);
    simCheck(run);
    run.finished = true;
    const wasReplay = !!run.seed;
    await watchSpeech(m,false);
    await refresh().catch(()=>{});
    simCheck(run);
    disposeRun();
    $("simSource").value = m.state === "complete" ? m.id : run.source;
    if (m.state === "complete" || reusable(simSource())) $("simReplay").checked = true;
    else $("simStream").checked = true;
    updateSimControls();
    if (!simSource()) return simMessage("模擬結果已儲存。請重新整理歷史錄音清單。");
    simMessage(m.state==="stopped" ? "已保留目前的模擬進度與標記，沒有送出整場核對。" :
      m.model_provider === "local" ? "播放結束，正在地端核對完整音檔、文字與講者。暫稿及這次標記已保存。" :
      wasReplay ? "已完成省額度重播。這次沒有呼叫 Deepgram。" :
      reusable(simSource()) ? "整場轉錄完成。已選擇省額度重播。" :
      "播放結束，正在以原始音檔核對整場。轉錄完成後可用省額度模式重播。");
  } catch (err) {
    if (simulationRun === run) {
      run.closing = false;
      endOptions();
      simMessage("無法結束模擬，請確認網路再重試。" + err.message,true);
    }
  } finally {
    buttons.forEach(b=>b.disabled=false);
    if (simulationRun === run && (run.lost || simAudio.ended)) $("simToggle").disabled=true;
  }
}
async function playSim(run) {
  $("simDecision").hidden = true;
  try {
    simAudio.playbackRate = simRate;
    await simAudio.play();
    simCheck(run);
    $("simToggle").textContent = "暫停";
    simMessage(run.seed ? (run.meeting.model_provider === "local" ? "地端模型模擬中" : "省額度重播中") +
      " · 依原始時間顯示發言。" : run.continuous ? "地端持續串流中 · 隨播放進度更新文字與講者。" :
      run.meeting.model_provider === "local" ?
      "地端即時辨識中 · 文字與講者一起更新；辨識速度取決於 Mac、網路與播放速度。" : "真實串流中 · 辨識速度會隨網路與播放速度而變化。");
  } catch {
    if (simulationRun === run) {
      $("simToggle").textContent = "播放";
      simMessage("請按「播放」允許瀏覽器播放音檔。");
    }
  }
}
$("simToggle").onclick = () => {
  const run = simulationRun;
  if (!run || run.lost || run.closing) return;
  stopTurnAudio(false);
  if (simAudio.paused) { void playSim(run); return; }
  simAudio.pause();
  tick(run);
  checkpoint(run);
  $("simToggle").textContent = "繼續播放";
  simMessage("已暫停，可繼續標記或校正。");
};
$("simEnd").onclick = endOptions;
$("simSave").onclick = ()=>finishRun("stop");
$("simFinish").onclick = ()=>finishRun("finish");

$("simBegin").onclick = async () => {
  if (busy() || !signedIn || $("simBegin").disabled || $("simPanel").hidden) return;
  const plan = preflightPlan();
  if (plan === false) return;
  const file = simPicked, saved = simSource();
  const provider = localSimulation() ? "local" : "cloud";
  const mode = provider === "local" ? "local_stream" : $("simReplay").checked ? "replay" : "stream";
  const summarize = $("simGemini").checked && (provider === "local" ? localModelSettings.summary : minutesReady);
  const match = soundRequested();
  const terms = [
    match ? soundNotice : "",
    file ? "新音檔與檔名將保存在聲緒，不自動備份至 Drive。" : "",
    mode === "stream" ? "播放時會把音訊送往 Deepgram，播完再送完整原檔轉錄，兩次都會計費。有本場術語時會一併傳送篩選後的詞，術語提示另計費。" : "",
    provider === "local" ? "播放時會透過 LocalGate 以地端模型同步辨識文字與講者，並以本場聲音特徵維持講者編號。結束時再以完整音檔校正，包含尚未播放的內容。" : "",
    summarize ? (provider === "local" ? "逐字稿及會議資料交由地端 Ollama 摘要。" :
      "逐字稿、會議筆記、會前資料、文件文字、術語、標記、校正及備註將送 Google Gemini 整理，會使用額度。") : ""
  ].filter(Boolean);
  if (terms.length && !confirm(terms.join("\n")+"\n請確認已取得與會者同意、符合機構規範且內容不含病人個資或機密。開始模擬？")) return;
  const run = simulationRun = {write:Promise.resolve(), abort:new AbortController(), saved:0, sent:0, ping:0};
  controls();
  $("simBegin").textContent = "準備中…";
  $("simGemini").checked = summarize;
  try {
    if (provider === 'local') {
      simMessage('正在暖機地端模型，完成後開始模擬…');
      if (!await ensureLocalWarm("simAsr")) throw Error('地端模型暖機未完成，請稍後重試。');
    }
    if (meetingNote.dirty() && !await meetingNote.flush()) throw Error("請先儲存上一場會議的筆記。");
    simCheck(run);
    simMessage("讀取音檔，請保持分頁開啟。");
    const blob = file ? file.file : await (await api("/api/meetings/"+saved.id+"/audio",{signal:run.abort.signal})).blob();
    simCheck(run);
    await preparePlayer(run,blob);
    simCheck(run);
    if (Number.isFinite(simAudio.duration) && simAudio.duration > 28800) throw Error("模擬音檔上限 8 小時。");
    run.source = file ? await importPractice(run,file) : saved.id;
    simCheck(run);
    simMessage("正在建立獨立的模擬紀錄…");
    const result = await simPost(simPath(run.source),{mode,provider,summarize,plan,voice_match:match,
      asr_model:provider === "local" ? selectedLocalAsr("simAsr") : undefined},run.abort.signal);
    simCheck(run);
    resetPrePlan();
    run.meeting = result.meeting;
    run.seed = result.seed;
    if (mode === "local") {
      $("simCancelPreparation").hidden = false;
      simMessage("地端模型正在辨識完整音檔及區分講者，完成後開始播放。請保持此分頁開啟。");
      while (!run.seed) {
        const state = await (await api(simPath(run.meeting.id)+"/preparation",{signal:run.abort.signal})).json();
        simCheck(run);
        if (["failed","cancelled"].includes(state.status)) throw Error(state.message);
        if (state.status === "complete") {
          if (!state.seed) throw Error("本場已在其他分頁結束，請重新建立模擬。");
          run.seed = state.seed;
          break;
        }
        await new Promise((resolve,reject)=>{
          const timer=setTimeout(done,2000);
          function done() { run.abort.signal.removeEventListener("abort",cancel); resolve(); }
          function cancel() { clearTimeout(timer); reject(Error("模擬已取消。")); }
          run.abort.signal.addEventListener("abort",cancel,{once:true});
        });
      }
      $("simCancelPreparation").hidden = true;
    }
    simPicked = null;
    capture = {meeting:run.meeting, running:true, tail:"", ready:false};
    startSoundMatch(run.meeting);
    $("speechPanel").after($("notesPanel"));
    $("jumpToStop").textContent = "回播放控制 ↑";
    $("simNow").textContent = run.meeting.filename;
    $("simSetup").hidden = $("simBegin").hidden = true;
    await watchSpeech(run.meeting,false,"sim");
    simCheck(run);
    if (!currentSpeech || speechId !== run.meeting.id) throw Error("無法讀取模擬逐字稿。");
    if (["stream","local_stream"].includes(mode)) {
      simMessage(provider === "local" ? "連接地端即時逐字稿…" : "連接 Deepgram 即時串流中…");
      await simSocket(run);
      simCheck(run);
    }
    run.initialized = true;
    $("simRun").hidden = false;
    $("simToggle").disabled = false;
    simAudio.onended = () => { tick(run); void finishRun("finish"); };
    simAudio.onerror = () => {
      run.lost = true;
      endOptions();
      simMessage("音檔播放中斷，可保留目前進度或核對整場。",true);
    };
    run.timer = setInterval(()=>tick(run),200);
    void refresh().catch(()=>{});
    await playSim(run);
  } catch (err) {
    if (simulationRun !== run) return;
    if (run.meeting) await savePlayback(run,"stop").catch(()=>{});
    if (file && err.status === 410) file.offset=0;
    disposeRun();
    simMessage(err.message,true);
    void refresh().catch(()=>{});
  }
};
$("simCancelPreparation").onclick = async () => {
  const run = simulationRun;
  if (!run?.meeting || run.initialized) return;
  try {
    await savePlayback(run,"stop");
    disposeRun();
    simMessage("已取消這次地端模擬，原始錄音仍保留。");
    void refresh().catch(()=>{});
  } catch (err) { simMessage("暫時無法取消：" + err.message,true); }
};
async function closeInterrupted(meeting) {
  if (busy() || !confirm("確定這場模擬已停止？會保留已儲存的進度與標記，不執行整場核對。")) return;
  try {
    await simPost(simPath(meeting.id)+"/progress",{position:meeting.position,action:"stop"});
    await refresh();
  } catch (err) { message(err.message); }
}
void restore();
