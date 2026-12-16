"use strict";

// Attendance and the optional estimate never create or force speaker identities.
function planFields(prefix) {
  const box = $(prefix+"Fields");
  const pair = element("div","","voice-selects");
  for (const [key,title,hint] of [["Attendance","出席人數","選填"],["Expected","預計發言人數","自動判斷"]]) {
    const label = element("label",title);
    const input = document.createElement("input");
    Object.assign(input,{id:prefix+key,type:"number",min:"1",max:"100000",placeholder:hint,inputMode:"numeric"});
    label.append(input);
    pair.append(label);
  }
  const roles = element("label","候選角色或代號（每行一位，不必列出所有出席者）");
  const input = document.createElement("textarea");
  Object.assign(input,{id:prefix+"Roles",rows:3,placeholder:"主持人\n教學組\n紀錄者"});
  roles.append(input);
  box.append(pair,element("p","例如 6 人出席、3 人發言。預計發言人數留空就不提醒差異。","hint"),
    roles,element("p","名單供人工指定，不會自動配對聲音。請使用代號，勿填病人資料。","hint"));
}
planFields("pre");
planFields("current");
function readPlan(prefix) {
  const num = key => {
    const input = $(prefix+key);
    if (!input.validity.valid) throw Error("請輸入正整數或留空。");
    return input.value ? Number(input.value) : null;
  };
  const attendees = num("Attendance"), expected = num("Expected");
  if (attendees && expected && expected > attendees) throw Error("預計發言人數不能大於出席人數。");
  const roles = $(prefix+"Roles").value.split(/[\n、,，]/).map(s=>s.trim()).filter(Boolean);
  // Keep the stored value of pre-upgrade roles when editing attendance.
  if (prefix==="current") roles.forEach((role,i)=>{
    const old=planOf().roles[i];
    if (old && displayRole(old)===role) roles[i]=old;
  });
  if (roles.length>200 || new Set(roles).size!==roles.length || roles.some(r=>Array.from(r).length>40))
    throw Error("角色請勿重複，每個稱呼最多 40 字，最多 200 位。");
  return {attendees,expected,roles};
}
function displayRole(role) {
  return role.replace(/^手動 ([A-Z]|\d+)$/,"發言者 $1");
}
function showPlan(prefix,plan={}) {
  $(prefix+"Attendance").value = plan.attendees || "";
  $(prefix+"Expected").value = plan.expected || "";
  $(prefix+"Roles").value = (plan.roles || []).map(displayRole).join("\n");
}
function resetPrePlan() {
  showPlan("pre");
  $("prePlan").open = false;
}
function preflightPlan() {
  try {
    const plan = readPlan("pre");
    return plan.attendees || plan.expected || plan.roles.length ? plan : null;
  } catch (err) {
    $("prePlan").open = true;
    alert(err.message);
    return false;
  }
}
function voiceApi(id,suffix,data,method="POST") {
  return api("/api/meetings/"+id+"/speaker-"+suffix,{method,headers:{"Content-Type":"application/json"},
    body:JSON.stringify(data)}).then(r=>r.json());
}
const putPlan = (id,plan,version)=>voiceApi(id,"plan?version="+version,plan,"PUT");
let voiceMode="", planStamp="", voiceBusy=false, adviceStamp="", advice=[];
const planOf = ()=>markData.plan || {attendees:null,expected:null,roles:[]};
const stampVoice = ()=>[speechId,!!currentSpeech?.final,markData.version].join("/");
function resetVoicePanel() {
  planStamp = adviceStamp = "";
  advice = [];
  $("voiceAdvice").hidden = true;
  $("voiceAdvice").replaceChildren();
  $("voiceChecks").open=false;
  $("voiceChecks").hidden=true;
  $("checkRows").replaceChildren();
  delete $("checkRows").dataset.stamp;
  $("currentPlan").open = false;
  $("voiceCount").replaceChildren();
  $("voiceWarning").hidden = true;
  $("planMessage").textContent = "";
  showPlan("current");
  closeVoiceEditor();
}
function voiceKey(t) {
  return t.speaker == null ? "" : (currentSpeech.final?"d":"v")+t.speaker+(t.part?"_"+t.part:"");
}
// Keep provider IDs for edits/undo, and number only the voices displayed in this
// meeting. Roles keep their assigned slots even if more provider IDs arrive.
let directory = null;
function numberedRole(name) {
  return /^(?:(?:手動|發言者) )?([A-Z]|\d+)$/.exec(name)?.[1];
}
function buildDirectory() {
  const scope=speechId+"/"+currentSpeech.final;
  const previous=directory?.scope===scope ? directory.codes : new Map();
  const codes=new Map(), taken=new Set(), providers=new Set(), used=new Set(), waiting=new Set();
  const roles=planOf().roles.map((role,i)=>{
    const key="r"+i, code=numberedRole(role);
    if (code && !taken.has(code)) {
      codes.set(key,code);
      taken.add(code);
    }
    return key;
  });
  const pending=soundSession?.id===speechId && !currentSpeech.final ? soundSession.pending : null;
  const checks=new Map((currentSpeech.checks || []).filter(c=>c.ref && !currentSpeech.voices?.[c.ref-1]).map(c=>[c.ref,c]));
  currentSpeech.turns.forEach((t,i)=>{
    if (checks.has(i+1)) return;
    const key=voiceKey(t), row=pieces(t,i);
    // A matched turn must not leave a phantom provider in the picker.
    if (pending?.has(i+1) && !currentSpeech.voices?.[i] && !previous.has(key) && !providers.has(key) && key) {
      waiting.add(key);
      return;
    }
    if (key && !row[0]?.autoId && !row[0]?.acceptedMatch && !waiting.has(key)) providers.add(key);
    for (const p of row) {
      if (!p.who || (waiting.has(p.who) && !currentSpeech.voices?.[i])) continue;
      used.add(p.who);
      if (!p.who.startsWith("r")) providers.add(p.who);
    }
  });
  for (const key of providers) {
    waiting.delete(key);
    const old=previous.get(key);
    if (old && !taken.has(old)) {
      codes.set(key,old);
      taken.add(old);
    }
  }
  let next=0;
  for (const key of [...roles,...providers]) {
    if (codes.has(key) || (key.startsWith("r") && !numberedRole(planOf().roles[Number(key.slice(1))]))) continue;
    let code;
    do {
      code=next<26 ? String.fromCharCode(65+next) : String(next+1);
      next++;
    } while (taken.has(code));
    codes.set(key,code);
    taken.add(code);
  }
  function rank(key) {
    const code=codes.get(key);
    if (!code) return Infinity;
    return /^\d+$/.test(code) ? Number(code) : code.charCodeAt(0)-64;
  }
  const available=new Set([...providers,...roles].sort((a,b)=>rank(a)-rank(b)));
  directory={scope,codes,used,available,waiting,checks};
}
function personName(key) {
  if (!currentSpeech) return "";
  const saved=currentSpeech.aliases?.[key];
  if (saved!==undefined) return saved;
  if (key.startsWith("r") || (currentSpeech.final && key.startsWith("v"))) return "";
  return currentSpeech.names?.[key.slice(1).split("_")[0]] || "";
}
function voiceName(key) {
  if (!key) return "未區分";
  if (key==="new") return "新講者";
  if (directory?.waiting.has(key)) return "聲音比對中…";
  const code=directory?.codes.get(key);
  const name=personName(key);
  if (name) return name;
  if (key.startsWith("r")) return code ? "發言者 "+code : planOf().roles[Number(key.slice(1))] || "待核對角色";
  const part = key.split("_")[1];
  const provisional = key.startsWith("v") && currentSpeech?.final;
  return (provisional?"暫稿 ":"")+(part?"第 "+part+" 段 ":"")+
    (code ? "發言者 "+code : "待核對講者");
}
function pieces(t,index) {
  return currentSpeech.voices?.[index] || [{who:voiceKey(t),text:t.text}];
}
function voiceLines(t,index) {
  const corrected = currentSpeech.voices?.[index];
  if (!corrected) {
    const key=voiceKey(t);
    const tentative=soundSession?.id===speechId && !currentSpeech.final && soundSession.tips.has(index+1);
    const check=directory.checks.has(index+1);
    const label=check && !directory.codes.has(key) ? "講者待核對" :
      voiceName(key)+(check?" · 待核對":tentative?" · 待確認":"");
    return [{key,label:displayClock(t.at)+"  "+label,text:t.text}];
  }
  return corrected.map(p=>({key:p.who,label:displayClock(t.at)+"  "+voiceName(p.who)+(p.autoId?" · 自動校正":" · 已校正"),text:p.text}));
}
function voiceMarkName(m) {
  const keys = new Set(m.edits.flatMap(e=>e.who));
  return m.tag+" · "+[...keys].map(voiceName).join("、");
}
function updateVoiceButtons() {
  const block = !!voiceMode || voiceBusy || !!editTag;
  $("assignBtn").disabled = block || !picks.size;
  $("splitBtn").disabled = block || picks.size!==1;
  $("mergeBtn").disabled = block || !currentSpeech?.turns.length;
  $("suggestBtn").disabled = block || !minutesReady || !currentSpeech?.turns.length;
  $("updatePlan").disabled = block;
  $("saveVoice").disabled = $("addRole").disabled = voiceBusy;
}
function renderVoicePanel() {
  const plan = planOf(), stamp = JSON.stringify(plan);
  if (stamp !== planStamp) {
    showPlan("current",plan);
    planStamp = stamp;
  }
  renderVoiceChecks();
  const {used,waiting} = directory;
  const counts = [];
  if (plan.attendees) counts.push("出席 "+plan.attendees+" 人");
  if (plan.expected) counts.push("預計發言 "+plan.expected+" 人");
  const fragmented = currentSpeech.turns.some(t=>t.part);
  counts.push(fragmented ? "分段講者待整場核對" : "目前 "+used.size+" 個講者標籤");
  if (waiting.size) counts.push("聲音比對中…");
  $("voiceCount").textContent = counts.join("　·　");
  const warnings = [];
  if (!waiting.size && !fragmented && plan.expected && currentSpeech.turns.length && used.size!==plan.expected)
    warnings.push("目前有 "+used.size+" 個發言標籤，與預計人數不同。可稍後核對，不會自動拆分或合併。");
  if (currentSpeech.review?.length) warnings.push(currentSpeech.review.length+" 筆講者校正需核對，請展開紀錄者標記。");
  $("voiceWarning").hidden = !warnings.length;
  $("voiceWarning").textContent = warnings.join(" ");
  if (adviceStamp!==stampVoice()) {
    advice = [];
    $("voiceAdvice").hidden = true;
  }
  updateVoiceButtons();
}
function redrawVoices() {
  renderTurns();
  renderMinutes(currentSpeech.minutes,{auto_minutes:capture?.meeting.auto_minutes});
}
async function refreshVoiceProjection(id) {
  const state = await (await api(speechPath(id))).json();
  if (speechId!==id || !currentSpeech || state.final!==currentSpeech.final || state.marks.version<markData.version) return;
  adoptMarks(state.marks);
  currentSpeech.voices = state.voices;
  currentSpeech.review = state.review;
  currentSpeech.checks = state.checks;
  if (state.aliasRevision>=currentSpeech.aliasRevision) copyNames(currentSpeech,state);
  redrawVoices();
}
async function setCurrentPlan(plan) {
  const id = speechId;
  const result = await putPlan(id,plan,markData.version);
  if (id!==speechId || !currentSpeech) return false;
  const previousRoles=planOf().roles;
  adoptMarks(result);
  previousRoles.forEach((role,i)=>{
    if (role!==planOf().roles[i] && currentSpeech.aliases) delete currentSpeech.aliases["r"+i];
  });
  redrawVoices();
  return true;
}
$("updatePlan").onclick = async()=>{
  $("planMessage").textContent = "";
  try {
    if (await setCurrentPlan(readPlan("current"))) $("planMessage").textContent = "已儲存。";
  } catch (err) { $("planMessage").textContent=err.message; }
};
function closeVoiceEditor() {
  voiceMode="";
  $("voiceEditor").hidden = true;
  $("extraRole").value = "";
  $("cutPreview").replaceChildren();
  $("voiceTarget").replaceChildren();
  $("voiceOther").replaceChildren();
  updateVoiceButtons();
  resumeFollow();
}
function fillPeople(box,keys,selected) {
  box.replaceChildren(new Option("請選擇",""));
  for (const key of keys) box.add(new Option(voiceName(key),key));
  if (keys.has(selected)) box.value=selected;
}
function previewCut() {
  const t = currentSpeech.turns[[...picks][0]];
  const chars = Array.from(t.text), at=Number($("cutAt").value);
  $("cutPreview").replaceChildren(element("div","前段　"+chars.slice(0,at).join("")),
    element("div","後段　"+chars.slice(at).join("")));
}
function editVoice(mode) {
  if (voiceBusy || voiceMode || editTag || !currentSpeech) return;
  const {available,used} = directory;
  const idx=[...picks][0], t=currentSpeech.turns[idx];
  if (mode==="split" && (!t || Array.from(t.text).length<2)) return reportMark("這段文字太短，無法拆分。");
  if (mode==="merge" && !used.size) return reportMark("請先指定講者。");
  voiceMode=mode;
  $("voiceTitle").textContent = {assign:"指定所選 "+picks.size+" 段的發言者",split:"拆成兩人發言",merge:"合併目前逐字稿的講者"}[mode];
  $("voiceTip").textContent = mode==="merge" ? "會調整目前所有符合的發言，不影響之後新增的發言。" :
    mode==="split" ? "兩人共用原句時間。全稿文字改變時會標示待核對。" : "選擇發言者或新增角色。校正可從紀錄者標記移除。";
  $("otherLabel").hidden = mode==="assign";
  const pair = $("otherLabel").parentElement;
  if (mode==="split") pair.append($("otherLabel"));
  else pair.prepend($("otherLabel"));
  $("cutBox").hidden = mode!=="split";
  $("otherTitle").textContent = mode==="merge"?"原講者":"後段講者";
  $("targetTitle").textContent = mode==="split"?"前段講者":mode==="merge"?"合併至":"指定為";
  const first = t ? pieces(t,idx)[0].who : "";
  fillPeople($("voiceOther"),mode==="merge"?used:available,mode==="merge"?first:"");
  fillPeople($("voiceTarget"),available,mode==="split"?first:"");
  if (mode==="split") {
    const chars=Array.from(t.text), center=Math.floor(chars.length/2);
    const natural = chars.map((c,i)=>/[，,。？！?!；]/.test(c) ? i+1:0)
      .filter(i=>i>0 && i<chars.length).sort((a,b)=>Math.abs(a-center)-Math.abs(b-center));
    $("cutAt").max = chars.length-1;
    $("cutAt").value = natural[0] || center;
    previewCut();
  }
  $("voiceEditor").hidden=false;
  reportMark("");
  updateVoiceButtons();
  $("voiceEditor").scrollIntoView({block:"nearest"});
}
$("assignBtn").onclick=()=>editVoice("assign");
$("splitBtn").onclick=()=>editVoice("split");
$("mergeBtn").onclick=()=>editVoice("merge");
$("cancelVoice").onclick=closeVoiceEditor;
$("cutAt").oninput=previewCut;
$("addRole").onclick=async()=>{
  const name=$("extraRole").value.trim();
  const plan=planOf();
  if (!name || plan.roles.includes(name) || /[,、，]/.test(name)) return reportMark("請輸入一個尚未使用的代號或職稱。");
  try {
    const mode=voiceMode, key="r"+plan.roles.length;
    if (!await setCurrentPlan({...plan,roles:[...plan.roles,name]}) || mode!==voiceMode) return;
    const {available,used}=directory;
    fillPeople($("voiceTarget"),available,mode==="split" && $("voiceTarget").value ? $("voiceTarget").value:key);
    fillPeople($("voiceOther"),mode==="merge"?used:available,mode==="split" && $("voiceTarget").value!==key ? key:$("voiceOther").value);
    $("extraRole").value="";
    reportMark("已新增角色，請確認選項後套用。");
  } catch(err) { reportMark(err.message); }
};

function selectedRefs() {
  return [...picks].sort((a,b)=>a-b).map(i=>i+1);
}
async function voiceRequest(suffix,details) {
  const id=speechId, stamp=stampVoice(), req={...details,version:markData.version,final:currentSpeech.final};
  const run=simulationRun;
  // Local replay reveals rows before the next periodic server snapshot.
  if (run?.seed && run.meeting.id===id && !run.closing) await savePlayback(run,"progress");
  if (stamp!==stampVoice()) throw Error("資料已更新，請重新選取。");
  const result=await voiceApi(id,suffix,req);
  if (stamp!==stampVoice()) {
    if (speechId===id && suffix==="edits") await refreshVoiceProjection(id);
    throw Error("資料已更新，請核對最新逐字稿。");
  }
  return result;
}
async function saveVoiceEdit(body, inline = false, useSample = true) {
  if (voiceBusy) return;
  voiceBusy=true;
  updateVoiceButtons();
  const id=speechId;
  try {
    const editId=newKey();
    const ref=body.refs[0];
    const accepted_match=body.action==="assign" && body.refs.length===1 &&
      (directory.checks.get(ref)?.who===body.target ||
       (soundSession?.id===id && soundSession.tips.get(ref)?.who===body.target));
    const result=await voiceRequest("edits",{...body,id:editId,accepted_match});
    adoptMarks(result.marks);
    currentSpeech.voices=result.voices;
    currentSpeech.review=result.review;
    currentSpeech.checks=result.checks;
    if (!inline) clearPick();
    redrawVoices();
    if (useSample && body.action==="assign" && body.refs.length===1) learnSound(body.refs[0],editId);
    reportMark("講者校正已儲存，原稿保留。可從紀錄者標記移除。");
    return true;
  } catch(err) {
    if (speechId===id) reportMark("請核對講者校正是否已儲存。"+err.message);
    if (inline) throw err;
    return false;
  } finally { voiceBusy=false; updateVoiceButtons(); }
}
$("saveVoice").onclick=()=>{
  const target=$("voiceTarget").value, other=$("voiceOther").value;
  if (!target || (voiceMode!=="assign" && (!other || other===target))) return reportMark("請選好講者，兩位需不同。");
  if (voiceMode==="merge" && !confirm("將目前所有「"+voiceName(other)+"」的發言合併至「"+voiceName(target)+"」？")) return;
  void saveVoiceEdit({refs:selectedRefs(),target,other,action:voiceMode,cut:Number($("cutAt").value)});
};
function showAdvice() {
  const box=$("voiceAdvice");
  box.hidden=!advice.length;
  box.replaceChildren();
  if (!advice.length) return;
  box.append(element("strong","Gemini 講者建議 · 請核對原句"));
  for (const item of advice) {
    const t=currentSpeech.turns[item.ref-1];
    const card=element("div","","suggest-card");
    const title=displayClock(t.at)+"　"+voiceName(voiceKey(t))+" → "+voiceName(item.target);
    const jump=smallButton(title,()=>$("turn-"+item.ref)?.scrollIntoView({block:"center"}));
    const dismiss=smallButton("維持原判斷",()=>{
      advice=advice.filter(s=>s!==item);
      showAdvice();
    });
    const accept=smallButton(item.target==="new"?"指定新講者":"接受修正",async()=>{
      if (voiceBusy || adviceStamp!==stampVoice() || voiceMode || editTag) return reportMark("請先結束編輯或重新取得建議。");
      if (item.target==="new") {
        clearPick();
        picks.add(item.ref-1);
        updatePick();
        editVoice("assign");
        $("extraRole").focus();
        return;
      }
      const previous=advice, id=speechId;
      if (await saveVoiceEdit({refs:[item.ref],target:item.target,action:"assign"},false,false) && id===speechId) {
        adviceStamp=stampVoice();
        advice=previous.filter(s=>s!==item && !currentSpeech.voices?.[s.ref-1]);
        showAdvice();
      }
    });
    card.append(jump,element("p","「"+item.evidence+"」"),element("p",item.reason,"hint"),accept,dismiss);
    box.append(card);
  }
}
$("suggestBtn").onclick=async()=>{
  const refs=selectedRefs(), id=speechId;
  const range=refs.length?"選取的 "+refs.length+" 段":"最近最多 40 段";
  if (!confirm("將"+range+"及各段前後最多兩段文字、講者代碼與候選角色清單傳給 Google Gemini，會使用額度。請確認已取得同意且無敏感資料。只提供建議，不自動修改。")) return;
  voiceBusy=true;
  updateVoiceButtons();
  reportMark("正在分析講者，仍可閱讀逐字稿。");
  try {
    const end=currentSpeech.turns.length;
    const recent=Array.from({length:Math.min(end,40)},(_,i)=>end-i);
    const result=await voiceRequest("suggestions",{refs:refs.length?refs:recent});
    advice=result;
    adviceStamp=stampVoice();
    showAdvice();
    reportMark(advice.length?"請核對下方建議，接受後才會套用。":"沒有足夠依據提出講者變更。");
  } catch (err) { if (speechId===id) reportMark(err.message); }
  finally { voiceBusy=false; updateVoiceButtons(); }
};
