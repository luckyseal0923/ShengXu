"use strict";

// Keep capture independent. A failed relay must never call MediaRecorder.stop().
let capture = null;
function openAudio() {
  try {
    const audio = new AudioContext();
    if (!audio.audioWorklet || !window.WebSocket || audio.sampleRate < 16000) {
      void audio.close();
      return null;
    }
    void audio.resume().catch(() => {});
    return audio;
  } catch { return null; }
}

function isStreaming(id) {
  return capture?.meeting.id === id && capture.running;
}

function showTermStatus() {
  const hint = $("liveTermStatus");
  if (!hint) return;
  const result = capture?.running && capture.meeting.id === speechId && capture.termStatus;
  hint.hidden = !result;
  hint.textContent = !result ? "" : result.ok
    ? (result.count ? "即時辨識已套用 "+result.count+" 個本場術語" : "即時辨識已清除術語提示")
    : "術語更新未成功，仍使用 "+result.count+" 個術語。錄音繼續進行。";
}

function receiveTermStatus(c, data) {
  c.termStatus = data;
  showTermStatus();
}

// End the model stream while the meeting still accepts the last sentence.
// Detach first so a normal close cannot trigger the connection-loss path.
function finishContinuous(c, position) {
  if (!c?.continuous || c.ws?.readyState !== WebSocket.OPEN) return;
  const socket = c.ws;
  c.running = false;
  c.ws = null;
  socket.onmessage = null;
  return new Promise(resolve => {
    const finish = () => {
      clearTimeout(timer);
      socket.onclose = socket.onerror = null;
      socket.close();
      resolve();
    };
    const timer = setTimeout(finish, 6000);
    socket.onclose = socket.onerror = finish;
    try {
      if (Number.isFinite(position)) socket.send(position.toFixed(3));
      socket.send("stop");
    } catch { finish(); }
  });
}

function closeRelay(c, flush = false) {
  stopTurnAudio(false);
  c.recentAudio=null;
  stopSoundMatch();
  c.running = false;
  showTermStatus();
  resetFollow();
  clearInterval(c.guard);
  c.health?.finish(false);
  if (c.node) {
    c.node.port.onmessage = null;
    c.node.disconnect();
  }
  c.source?.disconnect();
  if (c.audio && c.audio.state !== "closed") void c.audio.close().catch(() => {});
  const finishing = flush && finishContinuous(c);
  if (c.ws) {
    c.ws.onclose = c.ws.onmessage = c.ws.onerror = null;
    if (c.ws.readyState === WebSocket.OPEN) c.ws.send("stop");
    c.ws.close();
  }
  c.tail = "";
  showPartial();
  return finishing;
}

function stopStreaming(flush = false) {
  const finishing = capture && closeRelay(capture, flush);
  capture = null;
  $("quickLive").hidden = $("captureTools").hidden = $("partial").hidden = $("followLive").hidden = true;
  $("partial").textContent = "";
  return finishing;
}

function showPartial() {
  const tail = isStreaming(speechId) && capture.tail;
  const local = capture?.meeting.model_provider === "local" && currentSpeech && !currentSpeech.final;
  // A provisional hint never claims a letter or enters the speaker picker.
  const label = local && tail ? partialSpeakerLabel(capture.tailSpeaker) : "講者辨識中";
  $("partial").hidden = !tail;
  $("partial").textContent = tail ? label + "　" + tail : "";
}

function receivePartial(c, data) {
  c.tail = data.text;
  c.tailSpeaker = data.speaker;
  showPartial();
}

function receiveTurns(c, data) {
  if (speechId !== c.meeting.id) return;
  if (!currentSpeech || currentSpeech.final || currentSpeech.turns.length + data.turns.length !== data.count) {
    if (!currentSpeech || currentSpeech.turns.length < data.count) void watchSpeech(c.meeting, false);
    return;
  }
  currentSpeech.status = "preview";
  currentSpeech.updated = data.updated;
  currentSpeech.turns.push(...data.turns);
  $("speechState").textContent = c.meeting.model_provider === "local" ? "文字與講者暫稿 · 同一講者沿用編號，會後再校正全稿。" : "已分段 · 點選發言可標記，會後再核對講者與內容。";
  renderTurns(true);
}

async function startStreaming(meeting, stream, audio) {
  const c = capture = {meeting, audio, running:true, tail:"", ready:false,lastPCM:Date.now()};
  startSoundMatch(meeting);
  $("quickLive").hidden = $("captureTools").hidden = false;
  const local=meeting.model_provider === "local";
  $("streamStatus").textContent = local ? "連接地端即時轉錄中…" : "連接 Deepgram 即時轉錄中…";
  $("speechPanel").after($("notesPanel"));
  const fallback = (reason) => {
    if (capture !== c || !c.running) return;
    closeRelay(c);
    $("streamStatus").textContent = local && reason === "stream_busy" ? "地端即時字幕名額已滿。錄音繼續保存，將由地端分段及會後轉錄。" :
      local && reason === "stream_offline" ? "地端即時字幕暫時無法連線。錄音繼續保存，將由地端分段及會後轉錄。" :
      local ? "地端即時連線已中斷，原始錄音持續保存，後續分段及會後仍交由地端模型處理。" :
      "即時轉錄無法連線，已切換為每約 5 分鐘分段轉錄。原始錄音繼續保存。";
    void refresh().catch(() => {});
  };
  try {
    if (!audio) return fallback();
    c.guard = setInterval(() => {
      if(document.visibilityState==="hidden" || Date.now()<c.resumingUntil) return;
      if (Date.now() - c.lastPCM > 8000) fallback();
    }, 2000);
    await audio.audioWorklet.addModule("/static/pcm.js?v=20261216-live1");
    if (!c.running) return;
    const ws = c.ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") +
      location.host + "/api/meetings/" + meeting.id + "/live");
    const waiting = [];
    c.recentAudio = new RecentAudio();
    // Offset the worklet setup delay on the MediaRecorder timeline.
    for (let n = Math.round((Date.now() - started) / 100); n > 0 && n <= 80; n--) {
      const silence=new ArrayBuffer(3200);
      c.recentAudio.add(silence);
      waiting.push(silence);
    }
    ws.onopen = () => { if (c.running) ws.send(tabKey || "device"); };
    ws.onerror = ws.onclose = fallback;
    ws.onmessage = event => {
      if (!c.running) return;
      const data = JSON.parse(event.data);
      if (local && (data.kind === "stream_busy" || data.kind === "stream_offline")) return fallback(data.kind);
      if (data.kind === "ready") {
        c.ready = true;
        c.continuous = local && data.continuous === true;
        c.canCheck=data.health_check===true;
        for (const frame of waiting) ws.send(frame);
        waiting.length = 0;
        $("streamStatus").textContent = local && data.continuous ? "地端持續串流中 · 即時更新文字與講者，會後校正全稿。" :
          local ? "地端即時轉錄中 · 文字與講者一起更新，同一講者沿用編號；會後校正全稿。" : "即時轉錄中 · 灰字仍在辨識，分段後即可標記。";
      } else if (data.kind === "health") {c.lastHealthy=Date.now();c.health?.finish(true);}
      else if (data.kind === "keyterms") receiveTermStatus(c,data);
      else if (data.kind === "turns") receiveTurns(c, data);
      else if (data.kind === "refresh") void watchSpeech(c.meeting,false);
      else if (data.kind === "status") $("streamStatus").textContent=data.text;
      else if (data.kind === "partial") receivePartial(c, data);
    };
    c.source = audio.createMediaStreamSource(stream);
    c.node = new AudioWorkletNode(audio, "meeting-pcm", {channelCount:1, channelCountMode:"explicit"});
    c.node.onprocessorerror = fallback;
    c.node.port.onmessage = event => {
      if (!c.running) return;
      c.lastPCM = Date.now();
      if (waiting.length >= 105 || ws.bufferedAmount > 256000) return fallback();
      c.recentAudio.add(event.data);
      if (!c.ready) waiting.push(event.data);
      else if (ws.readyState === WebSocket.OPEN) ws.send(event.data);
      else fallback();
    };
    c.source.connect(c.node).connect(audio.destination);
  } catch { fallback(); }
}

function checkLiveConnection(c) {
  if(!c?.running || c.ws?.readyState!==WebSocket.OPEN) return Promise.resolve(false);
  if(!c.canCheck) return Promise.resolve(null);
  if(c.lastHealthy && Date.now()-c.lastHealthy<1000) return Promise.resolve(true);
  if(c.health) return c.health.promise;
  let finish,timer;
  const promise=new Promise(resolve=>{finish=ok=>{
    clearTimeout(timer);if(c.health?.finish===finish) c.health=null;resolve(ok);
  };});
  c.health={promise,finish};
  timer=setTimeout(()=>finish(false),1800);
  try {c.ws.send("check");} catch {finish(false);}
  return promise;
}

async function checkLiveRecording(id,stream,recorder) {
  const c=capture?.meeting.id===id ? capture : null;
  const began=Date.now();
  let resumed=Promise.resolve();
  if(c?.running) {
    c.resumingUntil=began+3000;
    if(c.audio && c.audio.state!=="running" && c.audio.state!=="closed") {
      try {resumed=Promise.resolve(c.audio.resume()).catch(()=>{});} catch {}
    }
  }
  let timer;
  await Promise.race([resumed,new Promise(resolve=>{timer=setTimeout(resolve,1200);})]);
  clearTimeout(timer);
  while(c?.running && !c.ready && Date.now()-began<800)
    await new Promise(resolve=>setTimeout(resolve,100));
  const connected=await checkLiveConnection(c);
  // Give a resumed worklet a short chance to deliver a real PCM packet.
  while(c?.running && c.lastPCM<began && Date.now()-began<2200)
    await new Promise(resolve=>setTimeout(resolve,100));
  const tracks=stream.getAudioTracks();
  let input;
  if(recorder.state==="inactive" || !tracks.length || tracks.every(t=>t.readyState==="ended"))
    input={text:"麥克風或錄音已中斷，請結束這場後重新開始。",kind:"bad"};
  else if(recorder.state==="paused" || tracks.every(t=>t.muted || !t.enabled))
    input={text:"收音暫停或暫無訊號，請檢查麥克風與錄音狀態。",kind:"warn"};
  else if(c?.running && c.audio?.state==="running" && c.lastPCM>=began)
    input={text:"收音處理已恢復，持續收到音訊片段。",kind:"good"};
  else input={text:"麥克風已連接，尚未確認持續音訊；請重新檢查。",kind:"warn"};
  const connection=connected===true ? {text:"即時連線已收到伺服器回應。",kind:"good"} :
    connected===null ? {text:"連線已開啟，此版本無法確認伺服器回應。",kind:"warn"} :
    {text:"即時連線未回應或已中斷，請留意原音保存；會後可再轉錄。",kind:"warn"};
  return {input,connection};
}

$("backLive").onclick = async () => {
  if (!capture) return;
  if (speechId !== capture.meeting.id) await watchSpeech(capture.meeting, false);
  $("speechPanel").scrollIntoView({block:"start"});
  follow();
};

const picks = new Set();
let markData = {version:0, items:[]};
let editTag = "";
const markTags = ["重點", "忽略", "待決議", "已決議", "待辦", "下次追蹤", "校正", "備註"];
function element(tag, value, cls = "") {
  const node = document.createElement(tag);
  node.textContent = value;
  node.className = cls;
  return node;
}
function smallButton(value, click) {
  const b = element("button", value, "small");
  b.type = "button";
  b.onclick = click;
  return b;
}
function spanOf(turn) {
  return {start:turn.at, end:turn.end || turn.at + 1};
}
function overlaps(t, s) {
  const end = t.end || t.at + 1;
  return Math.min(end,s.end) - Math.max(t.at,s.start) >=
    Math.min(.25,.45 * Math.max(.01,Math.min(end - t.at,s.end - s.start)));
}
function rangeText(m) {
  return m.spans.map(s => displayClock(s.start) + "–" + displayClock(s.end)).join("、");
}
function markName(m) {
  if (m.edits) return voiceMarkName(m);
  return m.tag + (m.note ? " · " + m.note : "");
}
function exportMarks() {
  if (!markData.items.length) return "";
  return "\n\n紀錄者標記（逐字稿保留原文）\n" +
    markData.items.map(m => rangeText(m) + "　" + markName(m)).join("\n");
}
function adoptMarks(data) {
  if (data && data.version >= markData.version) markData = data;
}
function showTranscriptHelp(open) {
  $("transcriptHelp").hidden = !open;
  $("helpToggle").setAttribute("aria-expanded", String(open));
}
$("helpToggle").onclick = () => showTranscriptHelp($("transcriptHelp").hidden);
function resetMarks() {
  stopTurnAudio(false);
  directory=null;
  resetInline();
  showTranscriptHelp(false);
  markData = {version:0, items:[]};
  $("markRows").replaceChildren();
  $("markList").open = false;
  $("markStatus").textContent = "";
  $("quickLive").hidden = $("markTools").hidden = $("markList").hidden = $("partial").hidden = $("followLive").hidden = true;
  $("partial").textContent = "";
  clearPick();
}
function clearPick() {
  closeVoiceEditor();
  picks.clear();
  editTag = "";
  $("markText").value = "";
  $("markEdit").hidden = true;
  updatePick();
  resumeFollow();
}
function updatePick() {
  updateVoiceButtons();
  const batch = picks.size >= 2;
  $("batchTools").hidden = !batch;
  $("picked").textContent = batch ? "已選 " + picks.size + " 段" : "";
  for (const b of $("turns").querySelectorAll(".pick")) {
    b.setAttribute("aria-pressed", String(picks.has(Number(b.dataset.index))));
  }
}
function reportMark(text) {
  $("markStatus").textContent = text;
}
// Each new turn follows the live edge, even if a previous tag changed row height.
// Defer while writing, then catch up without waiting for another speaker.
let followFrame = 0, followPending = false, firstTurn = true;
let reviewingMark = false;
const feed = $("turns");
function liveFeed() {
  return currentSpeech && !currentSpeech.final && capture?.running && capture.meeting.id===speechId;
}
function resetFollow() {
  reviewingMark=false;
  cancelAnimationFrame(followFrame);
  followFrame=0;
  followPending=false;
  firstTurn=true;
  feed.classList.remove("is-live");
  $("followLive").hidden=true;
}
function atLiveEdge() {
  return feed.scrollHeight-feed.clientHeight-feed.scrollTop<=4;
}
function updateFollowButton() {
  $("followLive").hidden=!liveFeed() || (!reviewingMark && atLiveEdge());
}
function follow() {
  reviewingMark=false;
  followPending=false;
  feed.scrollTop=feed.scrollHeight;
  $("followLive").hidden=true;
}
function resumeFollow() {
  if (reviewingMark || !followPending || followFrame) return;
  followFrame=requestAnimationFrame(()=>{
    followFrame=0;
    if (!liveFeed()) return resetFollow();
    if (reviewingMark || inlineDraft || editTag || voiceMode || turnPlayback || picks.size >= 2) return updateFollowButton();
    const rect=feed.getBoundingClientRect();
    const show=firstTurn || (rect.bottom>0 && rect.top<innerHeight);
    firstTurn=false;
    follow();
    // Keep the bottom of a growing transcript visible without pulling the
    // page away from playback controls when the user leaves the transcript.
    if (show && !document.activeElement?.matches("input,textarea,select")) {
      const space=$("partial").hidden ? (simulationRun?.seed ? 14 : 60) : $("partial").offsetHeight+18;
      const reserve=compactPeople.matches && !rail.hidden ? 70 : 0;
      const gap=rect.bottom+Math.max(space,reserve)-innerHeight;
      if (gap>0) window.scrollBy(0,Math.ceil(gap));
    }
  });
}
function requestFollow() {
  if (!liveFeed() || !feed.childElementCount) return;
  followPending=true;
  resumeFollow();
}
feed.addEventListener("scroll",updateFollowButton,{passive:true});
$("followLive").onclick=follow;
window.addEventListener("resize",requestFollow);

function renderTurns(append = false) {
  const box = $("turns"), turns = currentSpeech.turns;
  const old = box.scrollTop;
  const added = turns.length > box.childElementCount;
  const atEnd = atLiveEdge();
  box.classList.toggle("is-live",!!liveFeed());
  queueSoundComparisons();
  buildDirectory();
  if (capture?.tail && isStreaming(speechId)) showPartial();
  renderPeople();
  const opts = inlineOptions();
  syncInlineNames(opts);
  const start = append && opts.stamp === box.dataset.people ? box.childElementCount : 0;
  box.dataset.people = opts.stamp;
  while (box.childElementCount > turns.length) box.lastElementChild.remove();
  const active = document.activeElement;
  const draftFocus = inlineDraft && inlineDraft.input === active;
  const caret = draftFocus ? [active.selectionStart, active.selectionEnd] : null;
  for (let index=start; index<turns.length; index++) {
    const turn = turns[index];
    const matches = markData.items.filter(m=>!m.edits && m.spans.some(s=>overlaps(turn,s)));
    const previous = box.children[index];
    const stamp = JSON.stringify([turn, currentSpeech.voices?.[index], opts.stamp, directory.waiting.has(voiceKey(turn)), directory.checks.has(index+1), soundSession?.tips.has(index+1), matches.map(m=>m.id)]);
    if (previous?.rowStamp === stamp) continue;
    const row = element("div", "", "turn-row");
    row.rowStamp = stamp;
    row.id = "turn-" + (index + 1);
    row.tabIndex = -1;
    const stack = element("div","","voice-stack");
    const selectTurn=()=> {
      if (voiceMode || editTag) return reportMark("請先完成或取消目前的編輯。");
      const wasBatch = picks.size >= 2;
      if (picks.has(index)) picks.delete(index);
      else if (picks.size < 100) picks.add(index);
      else return reportMark("一次最多選取 100 段。");
      updatePick();
      reportMark("");
      if (!wasBatch && picks.size === 2) $("batchTools").scrollIntoView({block:"nearest"});
      if (wasBatch && picks.size < 2) resumeFollow();
    };
    for (const p of voiceLines(turn,index)) {
      const line = element("div","","voice-line");
      const editable=directory.available.has(p.key) && !isPreviewKey(p.key);
      const title=editable ? smallButton(p.label,()=>focusPerson(p.key)) : element("strong",p.label);
      title.classList.add("person-link");
      title.dataset.key=p.key;
      if (editable) {
        title.title="編輯講者姓名或職稱";
        colorSpeaker(title,p.key);
      }
      const pick=element("button",p.text,"pick");
      pick.type="button";
      pick.dataset.index=index;
      pick.setAttribute("aria-pressed",String(picks.has(index)));
      pick.onclick=selectTurn;
      const head=element("div","","voice-heading");
      head.append(title);
      for (const tag of new Set(matches.map(m=>m.tag))) {
        const chip=element("span",(tag==="重點"?"★ ":"")+tag,"turn-label");
        chip.dataset.tag=tag;
        chip.title=matches.filter(m=>m.tag===tag).map(markName).join("\n");
        head.append(chip);
      }
      line.append(head,pick);
      stack.append(line);
    }
    addInline(row,stack,turn,index,opts,matches);
    if (previous) previous.replaceWith(row);
    else box.append(row);
  }
  $("quickLive").hidden = capture?.meeting.id !== speechId;
  $("downloadText").hidden = !currentSpeech.final || !turns.length;
  $("speechActions").hidden = $("downloadText").hidden;
  $("markTools").hidden = !turns.length && !markData.items.length;
  if (!append) updatePick();
  if (caret && inlineDraft?.input.isConnected && document.activeElement!==active) {
    active.focus({preventScroll:true});
    active.setSelectionRange(...caret);
  }
  refreshSoundMatch();
  renderVoicePanel();
  renderMarkList();
  if (liveFeed() && turns.length && (added || atEnd)) requestFollow();
  else {
    box.scrollTop=old;
    updateFollowButton();
  }
}

// Match against the current transcript again after final transcription changes the rows.
function jumpToMark(span) {
  const index = currentSpeech?.turns.findIndex(t => overlaps(t,span)) ?? -1;
  const target = index < 0 ? null : feed.children[index];
  if (!target) return;
  reviewingMark = !!liveFeed();
  if (compactPeople.matches) $("markList").open = false;
  target.focus({preventScroll:true});
  target.scrollIntoView({block:"center",inline:"nearest"});
  updateFollowButton();
}

function markExcerpt(text) {
  const clean = text.trim().replace(/\s+/gu," ");
  const chars = Array.from(clean);
  if (chars.length <= 40) return clean;
  const first = chars.slice(0,39).join("");
  const sentence = first.match(/^.{8,}?[。！？!?]/u);
  return (sentence?.[0] || first) + "…";
}

function markCard(m, index) {
  const turns = currentSpeech.turns;
  const refs = m.spans.map(span => turns.findIndex(t => overlaps(t,span)));
  const primary = refs.findIndex(ref => ref >= 0);
  const span = m.spans[Math.max(0,primary)];
  const missing = refs.includes(-1) || (m.edits ? currentSpeech.review?.includes(m.id) :
    m.tag === "校正" && turns.filter(t=>overlaps(t,span)).length !== 1);
  const time = displayClock(span.start);
  const note = m.edits ? voiceMarkName(m).replace(m.tag+" · ","") : m.note?.trim();
  let source = note || "";
  if (!source && primary >= 0) {
    // A quick mark can cover several short utterances. Keep their original order.
    for (let i=refs[primary]; i<turns.length && turns[i].at<span.end && source.length<80; i++) {
      if (overlaps(turns[i],span)) source += (source ? " " : "") + turns[i].text;
    }
  }
  const excerpt = markExcerpt(source);
  const warning = missing ? (currentSpeech.final ? "時間未能精確對應，請覆核" : "等待完整比對") : "";
  // Preserve focus, scroll and expanded details when new live turns arrive.
  const stamp = JSON.stringify([m.id, m.spans, refs, m.tag, note, excerpt, warning, turns[refs[primary]]?.at]);
  const old = $("markRows").children[index];
  if (old?.markStamp === stamp) return {row:old, missing};

  const row = element("div","","marked-item");
  row.markStamp = stamp;
  row.setAttribute("role","listitem");
  const jump = smallButton("",()=>jumpToMark(span));
  jump.className = "mark-jump";
  jump.disabled = primary < 0;
  const heading = element("span","","mark-heading");
  const chip = element("span",m.tag,"mark-chip");
  chip.dataset.tag = m.tag;
  heading.append(chip,element("time",time));
  jump.append(heading,element("span",excerpt || (currentSpeech.final ? "未找到對應發言" : "等待逐字稿")));
  jump.title = displayClock(span.start)+"–"+displayClock(span.end);
  if (primary >= 0) jump.title += "　前往發言 "+displayClock(turns[refs[primary]].at);
  row.append(jump);
  if (warning) row.append(element("span",warning,"mark-warn"));

  if (note && note !== excerpt) {
    const full = element("details","");
    full.append(element("summary","查看完整內容"),element("p",note));
    row.append(full);
  }
  if (m.spans.length > 1) {
    const more = element("details","");
    const times = element("div","","mark-times");
    m.spans.forEach((part,i)=>{
      const button = smallButton(displayClock(part.start),()=>jumpToMark(part));
      button.disabled = refs[i] < 0;
      button.title = displayClock(part.start)+"–"+displayClock(part.end);
      times.append(button);
    });
    more.append(element("summary","查看全部 "+m.spans.length+" 個時間點"),times);
    row.append(more);
  }
  const remove = smallButton("移除",()=>{
    if (confirm("移除此筆標記？逐字稿原文會保留。")) void saveChange(speechId,m,true);
  });
  remove.className = "mark-remove";
  remove.setAttribute("aria-label","移除 "+time+" 的「"+m.tag+"」標記");
  row.append(remove);
  return {row,missing};
}

function renderMarkList() {
  const list = $("markRows");
  const items = markData.items;
  $("markList").hidden = !items.length;
  let review = 0;
  items.forEach((m,index)=>{
    const {row,missing} = markCard(m,index);
    if (missing) review++;
    const old = list.children[index];
    if (!old) list.append(row);
    else if (row !== old) old.replaceWith(row);
  });
  while (list.childElementCount > items.length) list.lastElementChild.remove();
  $("markTotal").textContent = items.length+" 筆";
  $("markReview").hidden = !review;
  $("markReview").textContent = review ? review+" 筆待核對" : "";
}

const pendingMarks = new Map();
function newMark(tag, spans, note = "") {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
  return {tag, spans, note, id};
}
async function saveChange(id, mark, remove = false) {
  const session = epoch;
  if (!signedIn || !id) return;
  const base = "/api/meetings/" + id + "/marks";
  try {
    const res = remove ? await api(base + "/" + mark.id,{method:"DELETE"}) :
      await api(base,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(mark)});
    const state = await res.json();
    pendingMarks.delete(mark.id);
    if (session !== epoch) return;
    if (id === speechId) {
      adoptMarks(state);
      if (remove && mark.edits) {
        await refreshVoiceProjection(id);
        return reportMark(mark.automatic ? "已撤銷自動校正，原始發言保留。" : "已移除講者校正。");
      }
      if (currentSpeech) {
        renderTurns();
        renderMinutes(currentSpeech.minutes, {auto_minutes: capture?.meeting.auto_minutes});
      }
      reportMark(remove ? "已移除標記" : "已儲存「" + mark.tag + "」" + (mark.spans.length > 1 ? " · 共 " + mark.spans.length + " 段" : ""));
    }
    if (!simulationRun && id === capture?.meeting.id && !remove) {
      $("streamStatus").textContent = (capture.running ? "即時轉錄" : "分段轉錄") +
        " · 已標記 " + displayClock(mark.spans[0].start) + "「" + mark.tag + "」";
    }
    return true;
  } catch (err) {
    if (session !== epoch) return;
    if (!err.status || err.status >= 500) {
      pendingMarks.set(mark.id,{id,mark,remove});
      message("標記尚未儲存，請保留本頁。網路恢復後會重試。");
    }
    if (id === speechId) reportMark("標記未儲存。" + err.message);
    return false;
  }
}
function retryMarks() {
  if (!signedIn) return;
  for (const {id,mark,remove} of pendingMarks.values()) void saveChange(id,mark,remove);
}
window.addEventListener("online",retryMarks);
$("retry").addEventListener("click",retryMarks);
$("jumpToStop").onclick = () => $(simulationRun ? "simDeck" : "stop").scrollIntoView({block:"center"});
$("quickFlag").onclick = () => $("lastFifteen").click();
$("lastFifteen").onclick = () => {
  if (!capture) return;
  const end = simulationRun ? $("simPlayer").currentTime : Math.max(.1,(Date.now()-started)/1000);
  if (end <= 0) return reportMark("開始播放後才能標記。");
  void saveChange(capture.meeting.id,newMark("重點",[{start:Math.max(0,end-15),end}]));
};
function applyMark(tag,note = "") {
  if (picks.size < 2 || !currentSpeech) return;
  const spans = [...picks].sort((a,b)=>a-b).map(i=>spanOf(currentSpeech.turns[i]));
  const mark = newMark(tag,spans,note);
  clearPick();
  void saveChange(speechId,mark);
}
for (const tag of markTags) {
  if (tag === "校正") continue; // Text corrections belong to one utterance.
  const b = smallButton(tag === "重點" ? "★ 重點" : tag, () => {
    if (voiceMode || editTag) return reportMark("請先儲存或取消編輯。");
    if (tag !== "備註") return applyMark(tag);
    editTag = tag;
    $("markEdit").hidden = false;
    updateVoiceButtons();
    $("markText").value = "";
    $("markText").focus();
  });
  b.dataset.tag = tag;
  $("tagOptions").insertBefore(b, $("assignBtn"));
}
$("clearPick").onclick = clearPick;
$("cancelMark").onclick = clearPick;
$("saveMark").onclick = () => {
  const text = $("markText").value.trim();
  if (!text) return reportMark("請填寫內容。");
  if (editTag) applyMark(editTag,text);
};
