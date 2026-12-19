"use strict";

// Names have their own save queue. Neither an input nor a network reply
// restarts capture, changes speaker keys, or submits a training example.
const rail=$("speakerRail"), peopleList=$("nameFields");
const compactPeople=matchMedia("(max-width: 1079px)");
let peopleScope="", peopleOpen=!compactPeople.matches;
const people=new Map();
function isPreviewKey(key) {
  return currentSpeech.final && key.startsWith("v");
}
function colorSpeaker(el,key) {
  const code=directory.codes.get(key);
  const n=code ? (/^[A-Z]$/.test(code) ? code.charCodeAt(0)-65 : Number(code)-1) : 3+Number(key.slice(1));
  const colors=["#176753","#275fa7","#a54c12","#765197","#a13f62","#116876","#666523","#594db0"];
  el.style.setProperty("--speaker",colors[n%colors.length] || "#276b58");
}
function copyNames(target,data) {
  target.aliases=data.aliases;
  target.aliasRevision=data.aliasRevision;
  target.unmappedNames=data.unmappedNames;
}
function setPeopleOpen(open) {
  peopleOpen=open;
  $("speakerNames").hidden=!open;
  $("speakerToggle").hidden=open;
  $("speakerToggle").setAttribute("aria-expanded",String(open));
  rail.classList.toggle("folded",!open);
  positionPeopleButton();
}
$("speakerToggle").onclick=()=>setPeopleOpen(true);
const savePeopleButton=$("savePeople");
savePeopleButton.onclick=async()=>{
  const scope=peopleScope;
  savePeopleButton.disabled=true;
  savePeopleButton.textContent="儲存中…";
  try {
    // Blur may have already started a request. Wait for its last queued edit too.
    await Promise.all([...people.values()].map(savePerson));
    if (scope!==peopleScope || [...people.values()].some(p=>p.error || p.dirty || p.writing || p.composing)) return;
    setPeopleOpen(false);
    $("speakerToggle").focus({preventScroll:true});
  } finally {
    savePeopleButton.disabled=false;
    savePeopleButton.textContent="儲存";
  }
};
rail.addEventListener("keydown",event=>{
  if (event.key==="Escape" && !event.isComposing && peopleOpen) savePeopleButton.click();
});
compactPeople.addEventListener("change",()=>{
  if (!rail.contains(document.activeElement)) setPeopleOpen(!compactPeople.matches);
});
// The mobile launcher only floats over the transcript, never the recorder.
function positionPeopleButton() {
  if (!compactPeople.matches || peopleOpen || rail.hidden) return;
  const rect=$("turns").getBoundingClientRect();
  rail.classList.toggle("avoid-tags",rect.bottom>innerHeight-76 && rect.top>76);
}
window.addEventListener("scroll",positionPeopleButton,{passive:true});
window.addEventListener("resize",positionPeopleButton);
new ResizeObserver(positionPeopleButton).observe($("turns"));
new IntersectionObserver(([entry])=>{
  if (entry.isIntersecting) positionPeopleButton();
  rail.classList.toggle("in-view",entry.isIntersecting);
}).observe($("turns"));
function focusPerson(key) {
  const person=people.get(key);
  if (!person) return;
  setPeopleOpen(true);
  person.input.focus({preventScroll:true});
  person.input.select();
  const parent=peopleList.getBoundingClientRect(), rect=person.card.getBoundingClientRect();
  if (rect.top<parent.top || rect.bottom>parent.bottom) peopleList.scrollTop+=rect.top-parent.top;
  if (!compactPeople.matches && rail.getBoundingClientRect().bottom<40) rail.scrollIntoView({block:"nearest"});
}
function clearPeople() {
  for (const p of people.values()) {
    clearTimeout(p.timer);
    if (p.epoch===epoch && p.dirty && !p.error) void savePerson(p);
  }
  people.clear();
  peopleScope="";
  peopleList.replaceChildren();
  rail.hidden=true;
  $("namesStatus").textContent="";
  $("unmappedNames").textContent="";
  $("retryNames").hidden=true;
  setPeopleOpen(!compactPeople.matches);
}
function nameStatus() {
  const rows=[...people.values()];
  const failure=rows.find(p=>p.error);
  $("retryNames").hidden=!failure;
  $("namesStatus").classList.toggle("mark-warn",!!failure);
  $("namesStatus").textContent=failure ? failure.error :
    rows.some(p=>p.writing || p.dirty) ? "正在儲存姓名…" :
    rows.some(p=>p.saved) ? "✓ 姓名已儲存" : "姓名會自動儲存";
}
function savePerson(p) {
  clearTimeout(p.timer);
  if (p.writing) return p.writing;
  if (!p.dirty || p.composing || p.epoch!==epoch) return;
  p.error="";
  const name=p.input.value.trim(), key=p.key;
  p.dirty=false;
  p.writing=writePerson(p,name,key).finally(()=>{
    p.writing=false;
    if (p.epoch===epoch && p.id===speechId) nameStatus();
    if (p.dirty && !p.error && !p.composing) return savePerson(p);
  });
  nameStatus();
  return p.writing;
}
async function writePerson(p,name,key) {
  try {
    const run=simulationRun;
    if (run?.seed && run.meeting?.id===p.id && !run.closing && !key.startsWith("r")) {
      // Local replay can be ahead of the most recent saved checkpoint.
      await savePlayback(run,"progress");
    }
    if (p.epoch!==epoch) return;
    const res=await api("/api/meetings/"+p.id+"/speaker-name",{
      method:"PUT",keepalive:true,headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name,key,role:p.role})
    });
    const data=await res.json();
    if (p.epoch!==epoch || p.id!==speechId || !currentSpeech) return;
    p.saved=true;
    if (data.final!==currentSpeech.final) {
      // A final transcript can arrive while an earlier name is in flight.
      const latest=await (await api(speechPath(p.id))).json();
      if (p.id===speechId && latest.final===currentSpeech?.final && latest.aliasRevision>=currentSpeech.aliasRevision) {
        copyNames(currentSpeech,latest);
        refreshPersonLabels();
      }
    } else if (data.aliasRevision>=currentSpeech.aliasRevision) {
      copyNames(currentSpeech,data);
      refreshPersonLabels();
    }
  } catch (err) {
    if (!p.dirty) p.error="姓名未儲存。"+err.message;
    p.dirty=true;
  }
}
function refreshPersonLabels() {
  if (currentSpeech?.final) renderMinutes(currentSpeech.minutes);
  // Keep selection, scroll, open inline editors and ongoing audio intact.
  syncInlineNames(inlineOptions());
  renderPeople();
  renderVoiceChecks();
  renderMarkList();
  if (soundSession?.id===speechId && soundSession.ready && !currentSpeech.final) {
    showSoundCounts(soundSession);
    for (const ref of new Set([...soundSession.tips.keys(),...soundSession.refs])) {
      if (currentSpeech.turns[ref-1]) drawSoundRow(soundSession,ref-1);
    }
  }
  if (advice.length && adviceStamp===stampVoice()) showAdvice();
  for (const box of [$("voiceTarget"),$("voiceOther")]) {
    for (const o of box.options) if (o.value) o.textContent=voiceName(o.value);
  }
}
function retryPeople() {
  for (const p of people.values()) if (p.error) void savePerson(p);
}
$("retryNames").onclick=retryPeople;
window.addEventListener("online",retryPeople);
window.addEventListener("pagehide",()=>{for (const p of people.values()) void savePerson(p);});
// A phone keyboard's Done/Go action belongs to this form, never the recorder.
$("speakerNameForm").onsubmit=event=>{
  event.preventDefault();
  event.stopPropagation();
  for (const p of people.values()) void savePerson(p);
};
function createPerson(key,role) {
  const card=element("div","","person-card");
  const chip=element("span","","person-code");
  const input=document.createElement("input");
  Object.assign(input,{maxLength:40,placeholder:(role && roleTitle(key)) || "姓名或職稱",autocomplete:"off",type:"text",inputMode:"text",enterKeyHint:"done"});
  const info=element("span","","person-info");
  const listen=smallButton("▶ 回聽",()=>{
    if (p.index!=null) void playTurnAudio(currentSpeech.turns[p.index],p.index);
  });
  listen.classList.add("person-audio");
  const p={card,chip,input,info,listen,key,role,epoch,id:speechId};
  input.value=personName(key);
  input.oncompositionstart=()=>{p.composing=true;clearTimeout(p.timer);};
  input.oncompositionend=()=>{p.composing=false;changed();};
  function changed() {
    p.dirty=true;
    p.error="";
    clearTimeout(p.timer);
    if (!p.composing) p.timer=setTimeout(()=>void savePerson(p),550);
    nameStatus();
  }
  input.oninput=changed;
  input.onblur=()=>void savePerson(p);
  input.onkeydown=e=>{
    if (e.key!=="Enter" || e.isComposing || p.composing || e.keyCode===229) return;
    e.preventDefault();
    e.stopPropagation();
    input.blur();
  };
  card.append(chip,input,info,listen);
  peopleList.append(card);
  return p;
}

// Use an enrolled example first, then a manually confirmed single-speaker
// turn. A normal provider turn is labelled as such, never as a voice sample.
function representativeTurns(speech,refs,checks) {
  const samples=new Set(refs), best=new Map();
  speech.turns.forEach((t,index)=>{
    const length=t.end-t.at;
    if (!(length>0 && length<=90) || checks.has(index+1)) return;
    const group=pieces(t,index), key=group[0]?.who;
    if (!key || group.length!==1 || !directory.available.has(key)) return;
    const level=samples.has(index+1) ? 3 : speech.voices?.[index] && !group[0].autoId ? 2 :
      group[0].autoId ? 0 : 1;
    const score=level*100+Math.max(0,10-Math.abs(length-5));
    if (!best.has(key) || score>=best.get(key).score) best.set(key,{index,score,level});
  });
  return best;
}
function syncPanelPlayback() {
  for (const p of people.values()) {
    const playing=turnPlayback?.id===p.id && p.index===turnPlayback.index;
    p.listen.textContent=playing ? "■ 停止" : "▶ 回聽";
    p.listen.setAttribute("aria-pressed",String(playing));
    p.listen.setAttribute("aria-label",(playing?"停止回聽 ":"回聽 ")+voiceName(p.key));
  }
}
function renderPeople() {
  if (!currentSpeech || !directory) return;
  if (peopleScope!==directory.scope) {
    clearPeople();
    peopleScope=directory.scope;
  }
  const active=soundSession?.id===speechId && !currentSpeech.final ? soundSession : null;
  const refs=active?.refs || [], counts=new Map();
  for (const ref of refs) {
    const who=currentSpeech.voices?.[ref-1]?.[0]?.who;
    if (who) counts.set(who,(counts.get(who)||0)+1);
  }
  const clips=representativeTurns(currentSpeech,refs,directory.checks);
  const keys=[...directory.used].filter(k=>!isPreviewKey(k));
  const count=keys.length;
  // Do not discard a name being edited while a late correction changes the roster.
  for (const [key,p] of people) {
    if (!directory.used.has(key) && (p.dirty || p.writing || p.composing)) keys.push(key);
  }
  for (const [key,p] of people) {
    if (keys.includes(key) && (!key.startsWith("r") || planOf().roles[Number(key.slice(1))]===p.role)) continue;
    clearTimeout(p.timer);
    p.card.remove();
    people.delete(key);
  }
  // Keep speaker tools reachable during an unassigned or pending turn.
  rail.hidden=!keys.length && !currentSpeech.turns.length;
  $("speakerTotal").textContent=String(count);
  $("peopleCount").textContent=count+" 位";
  keys.forEach((key,i)=>{
    const role=key.startsWith("r") ? planOf().roles[Number(key.slice(1))] : undefined;
    if (!people.has(key)) people.set(key,createPerson(key,role));
    const p=people.get(key), code=directory.codes.get(key) || role || "待核對", clip=clips.get(key);
    colorSpeaker(p.card,key);
    p.card.style.order=i;
    p.chip.textContent=code;
    p.chip.title=code;
    p.input.setAttribute("aria-label","講者 "+code+" 的姓名或職稱");
    if (!p.dirty && !p.writing && !p.composing && p.input!==document.activeElement) {
      const name=personName(key);
      if (p.input.value!==name) p.input.value=name;
    }
    const n=counts.get(key)||0;
    p.info.textContent=active?.ready ? "樣本 "+n+"/3"+(n===3 ? ($("soundAuto").checked?" · 自動校正":" · 只提示"):"") :
      clip ? (clip.level>=2?"已確認發言":"發言片段")+" · "+displayClock(currentSpeech.turns[clip.index].at) : "尚無可回聽的單人發言";
    p.info.classList.toggle("trained",!!active && n===3);
    if (turnPlayback?.id!==speechId || turnPlayback.index!==p.index) p.index=clip?.index;
    p.listen.disabled=p.index==null;
    p.listen.title=clip ? "回聽 "+displayClock(currentSpeech.turns[clip.index].at)+" 的"+(clip.level===3?"聲音樣本":"發言") : "尚無可回聽的單人發言";
  });
  syncPanelPlayback();
  const missed=currentSpeech.unmappedNames || [];
  $("unmappedNames").hidden=!missed.length;
  $("unmappedNames").textContent=missed.length ? "會後分段已變更，請回聽並重新確認 "+missed.join("、") : "";
  nameStatus();
}
