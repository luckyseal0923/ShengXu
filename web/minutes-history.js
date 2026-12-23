"use strict";

let savingMeeting = "", minutesTimer, minutesRequest = 0, historyRequest = 0;
// A selected snapshot is read-only. Never replace the active transcript or its edit token.
let viewedRevision = null;
let minutesEdit = null;
const minutesPath = id => "/api/meetings/" + id + "/minutes";
const minutesDate = time => time ? new Date(time*1000).toLocaleString("zh-TW") : "時間未記錄";
const versionTitle = meta => "第 " + meta.number + " 版 · " + (meta.approvedAt ? "已定稿" : "未定稿");
const versionInfo = (meta,withStatus=true) => [withStatus ? versionTitle(meta) : "第 "+meta.number+" 版", minutesDate(meta.created), meta.author,
  meta.approvedAt ? meta.approvedBy+" 於 "+minutesDate(meta.approvedAt)+" 定稿" : ""].filter(Boolean).join(" · ");

const versionToggle = $("versionToggle");
versionToggle.onclick = () => {
  versionToggle.setAttribute("aria-expanded", String(versionToggle.getAttribute("aria-expanded") !== "true"));
};

function clearMinutes() {
  closeMinutesEditor();
  clearTimeout(minutesTimer);
  minutesRequest++;
  historyRequest++;
  viewedRevision = null;
  $("historyStatus").textContent = "";
  $("versionSource").open = false;
  $("versionSourceText").textContent = "";
  $("latestMinutes").hidden = $("versionSource").hidden = true;
  detailedMinutes = false;
  $("historyDialog").close();
  $("historyContent").replaceChildren();
  $("minutesChanges").open = false;
  $("minutesHistory").open = false;
  versionToggle.setAttribute("aria-expanded","false");
  $("historyList").replaceChildren();
  $("changesBody").replaceChildren();
  $("revisionReason").value = $("revisionReason").defaultValue = "";
  $("notesPanel").hidden = true;
  $("downloadText").hidden = true;
  $("notesBody").replaceChildren();
  $("notesMeeting").textContent = $("notesState").textContent = notesDownload = "";
}

function minutesProgress(stage, message) {
  $("minutesStage").textContent = stage;
  $("versionStatus").textContent = stage;
  $("notesState").textContent = message;
  $("notesPanel").dataset.stage = stage;
}

function inputsChanged(result) {
  return result.checkedVersion !== (markData.summary_version ?? markData.version) ||
    result.checkedAlias !== (currentSpeech.aliasRevision || 0) ||
    result.checkedAttendees !== (planOf().attendees || null);
}

function scheduleMinutesSync(delay=350) {
  clearTimeout(minutesTimer);
  const seq = ++minutesRequest, id = speechId, generation = epoch;
  const valid = () => id===speechId && generation===epoch && seq===minutesRequest && currentSpeech?.final;
  minutesTimer = setTimeout(async () => {
    if (!valid()) return;
    try {
      const latest = await (await api(minutesPath(id))).json();
      if (!valid()) return;
      if (inputsChanged(latest)) {
        const m = Object.values(workspaceMeetings).find(x=>x?.id===id);
        if (m) await watchSpeech(m,false);
        return;
      }
      currentSpeech.minutes = latest;
      renderMinutes(latest);
    } catch (err) {
      if (valid()) minutesProgress("待核對",err.message+" 請重新載入本場會議。");
    }
  },delay);
}

function renderMinutes(result, meeting) {
  clearTimeout(minutesTimer);
  minutesRequest++;
  const final = !!currentSpeech?.final;
  const ended = final || currentSpeech?.meeting_state==="complete" || meeting?.state==="complete";
  if (ended && savingMeeting===speechId) savingMeeting="";
  const saving = !!speechId && savingMeeting===speechId;
  const preview = !ended && !saving;
  const notes = (final || preview) && result?.notes;
  const working = result?.status==="working", failed = result?.status==="failed";
  const meta = final && result?.history?.at(-1);
  if (!meta || !notes || !result.history.some(v=>v.number===viewedRevision?.meta.number)) viewedRevision = null;
  const historical = viewedRevision && viewedRevision.meta.number !== meta.number;
  $("latestMinutes").hidden = !historical;
  $("versionSource").hidden = !viewedRevision;
  const pending = final && !!currentSpeech.turns.length && !!result && inputsChanged(result);
  const stale = !!meta && (pending || result.stale);
  $("notesPanel").hidden = preview && !notes;
  $("notesPanel").dataset.hasNotes = String(!!notes);
  $("notesTitle").textContent = preview ? "會中暫定重點" : "會議紀錄";
  $("notesProvider").textContent = meta?.provider==="manual" ? "人工編輯" :
    currentSpeech?.model_provider==="local" ? "地端 Ollama" : "Gemini";
  $("editMinutes").hidden = !meta || !notes || working || pending || !result.token;
  $("notesProvider").hidden = !notes && !(final && working);
  $("notesMeeting").textContent = (meta?.topic || planOf().topic || $("speechTitle").textContent) +
    (planOf().attendees && !stale ? " · 出席 "+planOf().attendees+" 人" : "");
  $("minutesVersion").textContent = meta ? versionInfo(meta,stale || working || failed) : "";
  $("notesBody").replaceChildren();
  notesDownload = "";
  for (const id of ["downloadNotes","approveMinutes","makeNotes","minutesChanges","minutesFormat","revisionControls","minutesHistory"])
    $(id).hidden = true;
  $("downloadText").hidden = !final || !currentSpeech.turns.length;
  $("speechActions").hidden = $("downloadText").hidden;
  if (preview) {
    if (notes) {
      minutesProgress("暫稿","會後將依整場逐字稿重新整理。");
      renderMinutesBody(notes,false);
    }
    return;
  }
  if (saving) return minutesProgress("處理中","錄音已結束，正在儲存並合併錄音。");
  if (!final) {
    const status = currentSpeech?.status;
    if (status==="failed") return minutesProgress("處理失敗",(currentSpeech.message || "轉錄失敗。")+" 請至歷史錄音清單重試轉錄。");
    if (status==="working") return minutesProgress("轉錄中","正在核對整場逐字稿與講者，完成後會自動更新。");
    return minutesProgress("待轉錄","錄音已結束，整場轉錄尚未完成。可至歷史錄音清單查看進度或啟動轉錄。");
  }
  if (!currentSpeech.turns.length) return minutesProgress("無可用文字","轉錄完成，未辨識到語音，無法產生會議紀錄。");
  if (pending || working) scheduleMinutesSync(pending ? 350 : 5500);
  if (historical) {
    const selected = viewedRevision.meta;
    $("minutesVersion").textContent = versionInfo(selected);
    $("notesProvider").textContent = selected.model || (selected.provider==="local" ? "地端 Ollama" : "歷史版本");
    minutesProgress("歷史版本","編輯後可另存新版。只有最新版可以定稿。");
    renderHistory(result.history);
    renderSelectedMinutes();
    return;
  }
  const available = summaryAvailable();
  const canMake = available && !working && !pending && (!notes || stale || failed);
  $("makeNotes").hidden = !canMake;
  $("makeNotes").textContent = notes || failed ? "重新產生會議紀錄" : "產生會議紀錄";
  $("approveMinutes").hidden = !meta || !!meta.approvedAt || stale || working || failed;
  const unavailable = available ? "" : " 摘要服務尚未就緒。";
  if (working) minutesProgress("處理中","整場轉錄已完成，正在產生會議紀錄。"+(notes?" 目前顯示前一版。":""));
  else if (pending) minutesProgress("待核對","正在比對最新修改…");
  else if (failed) minutesProgress("處理失敗",result.message+(notes?" 前一版已保留。":" 逐字稿已保留。")+unavailable);
  else if (stale) minutesProgress("待更新","目前版本尚未納入最新修改。請核對變更後重新產生紀錄，原版會保留。"+unavailable);
  else if (!notes) minutesProgress("轉錄完成",available?"可使用本次逐字稿產生會議紀錄。":"逐字稿已備妥。"+unavailable);
  else if (meta?.approvedAt) minutesProgress("已定稿","已保留定稿。後續修訂會另存新版本。");
  else minutesProgress("待確認","請核對決議、待辦與引用的發言，確認後再定稿。");
  if (!notes) return;
  if (meta?.legacy) $("notesState").textContent += " 舊版未保存當時的逐字稿，請以原始錄音核對。";
  if (stale && failed) $("notesState").textContent += " 逐字稿已修改，請核對後重新產生會議紀錄。";
  if (stale && !pending && result.changes) {
    $("minutesChanges").hidden = false;
    $("changesTitle").textContent = "查看修改內容 · "+result.changes.reason;
    renderChanges($("changesBody"),result.changes.items);
  }
  const input = $("revisionReason");
  if (canMake) {
    $("revisionControls").hidden = false;
    const suggested = result.changes?.reason || "重試產生會議紀錄";
    if (!input.value || input.value===input.defaultValue || input.dataset.base!==String(meta?.number)) input.value = suggested;
    input.defaultValue = suggested;
    input.dataset.base = String(meta?.number);
  }
  if (meta) renderHistory(result.history);
  if (viewedRevision) {
    viewedRevision.meta = meta;
    renderSelectedMinutes();
  } else {
    renderMinutesBody(notes,true);
  }
}

function renderSelectedMinutes() {
  const {meta, source, notes} = viewedRevision;
  $("notesTitle").textContent = "會議紀錄 · 第 "+meta.number+" 版";
  const plan = source?.plan;
  $("notesMeeting").textContent = [meta.topic || plan?.topic, plan?.attendees ? "出席 "+plan.attendees+" 人" : "",
    source ? "" : "此版未保存當時的逐字稿，請以原始錄音核對。"].filter(Boolean).join(" · ");
  $("versionSource").hidden = !source;
  renderMinutesBody(notes,true,viewedRevision);
}

function selectRevision(entry) {
  if (!leaveMinutesEdit()) return;
  historyRequest++;
  viewedRevision = entry;
  $("historyStatus").textContent = "";
  $("versionSource").open = false;
  $("versionSourceText").textContent = "";
  versionToggle.setAttribute("aria-expanded","false");
  renderMinutes(currentSpeech.minutes);
  $("notesTitle").focus({preventScroll:true});
  $("notesPanel").scrollIntoView({block:"start"});
}
$("latestMinutes").onclick=()=>selectRevision(null);
$("versionSource").ontoggle=()=>{
  if ($("versionSource").open && viewedRevision?.source)
    $("versionSourceText").textContent=archivedSource(viewedRevision.source);
};

function renderChanges(container, changes) {
  container.replaceChildren();
  const display = value => Array.isArray(value) ? value.join("、") : value || "（無）";
  for (const change of changes) {
    const row = element("div","","revision-item");
    row.append(element("strong",(change.at!=null ? displayClock(change.at)+"　" : "")+change.label));
    if ("before" in change) {
      row.append(element("p","修改前　"+display(change.before)),element("p","修改後　"+display(change.after)));
    }
    container.append(row);
  }
}

async function submitMinutes(approve) {
  if (minutesEdit) return;
  const id = speechId, generation = epoch;
  const valid = () => speechId===id && generation===epoch && signedIn;
  const result = currentSpeech?.minutes, meta = result?.history?.at(-1);
  if (!valid() || !currentSpeech?.final || (viewedRevision && viewedRevision.meta.number!==meta?.number) ||
      $(approve?"approveMinutes":"makeNotes").hidden) return;
  const msg = text => { if (valid()) $("notesState").textContent=text; };
  if (inlinePending.size || inlineDraft || editTag || voiceMode || voiceBusy ||
      [...pendingMarks.values()].some(m=>m.id===id) ||
      [...people.values()].some(p=>p.dirty || p.writing || p.error || p.composing))
    return msg("請先完成或儲存講者、校正與標記的修改。");
  if (meetingNote.dirty()) {
    const saved = await meetingNote.flush();
    return msg(saved ? "筆記已儲存，請重新核對後再操作。" : "筆記尚未儲存，請先重試儲存。");
  }
  const reason = $("revisionReason").value.trim();
  if (!approve && meta && !reason) {
    $("revisionReason").focus();
    return msg("請簡短說明此次修訂原因。");
  }
  const local = currentSpeech.model_provider==="local";
  const notice = approve ? "已核對第 "+meta.number+" 版的內容，確認定稿？定稿會保留，後續修改須另產生新版。"
    : (meta?"修訂原因　"+reason+"\n前一版將保留在修訂歷程。\n\n":"") +
      (local ? "由地端 Ollama 整理逐字稿、會議資料與標記。開始產生會議紀錄？" :
      "確認與會者同意後，將整場逐字稿、會議筆記、會前資料、文件文字、術語、時間對應的標記、校正及備註送 Google Gemini 產生會議紀錄。會使用額度，請勿傳送病人資料或機密內容。");
  if (!confirm(notice)) return;
  historyRequest++;
  $("historyStatus").textContent="";
  const submittedRevision = viewedRevision;
  $("approveMinutes").disabled = $("makeNotes").disabled = true;
  try {
    const body = approve ? {token:result.token,number:meta.number} : {token:result.token,reason:meta?reason:""};
    const latest = await (await api(minutesPath(id)+(approve?"/approve":""),{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
    })).json();
    if (!valid()) return;
    if (!approve && submittedRevision && viewedRevision===submittedRevision) {
      viewedRevision=null;
      $("versionSource").open=false;
      $("versionSourceText").textContent="";
    }
    currentSpeech.minutes=latest;
    renderMinutes(latest);
    $("notesPanel").scrollIntoView({block:"start"});
    void refresh().catch(()=>{ if (valid()) scheduleMinutesSync(); });
  } catch (err) {
    msg(err.message);
    if (valid() && err.status===409) scheduleMinutesSync();
  } finally {
    $("approveMinutes").disabled = $("makeNotes").disabled = false;
  }
}
$("approveMinutes").onclick=()=>submitMinutes(true);
$("makeNotes").onclick=()=>submitMinutes(false);

const editableSections = [
  ["discussion","討論過程與理由"], ["decisions","明確決議"], ["actions","待辦事項"],
  ["followups","下次追蹤"], ["questions","待確認事項"]
];

function warnMinutesEdit(event) {
  if (!minutesEdit?.dirty && !minutesEdit?.saving) return;
  event.preventDefault();
  event.returnValue = "";
}

function closeMinutesEditor() {
  if (!minutesEdit) return;
  minutesEdit = null;
  window.removeEventListener("beforeunload",warnMinutesEdit);
  $("notesPanel").dataset.editing = "false";
  $("minutesEditor").hidden = true;
  $("editMinutesFields").replaceChildren();
  $("editMinutesStatus").textContent = "";
  $("editMinutesFields").disabled = $("saveMinutesEdit").disabled = $("cancelMinutesEdit").disabled = false;
}

function leaveMinutesEdit() {
  if (!minutesEdit) return true;
  if (minutesEdit.saving || (minutesEdit.dirty && !confirm("會議紀錄尚未儲存，確定要捨棄修改嗎？"))) return false;
  closeMinutesEditor();
  return true;
}

function minutesField(label, value, limit, rows=0) {
  const field = element(rows ? "textarea" : "input","");
  field.setAttribute("aria-label",label);
  field.maxLength = limit;
  field.value = value || "";
  if (rows) {
    field.rows = rows;
    field.required = true;
  }
  return field;
}

function minutesSection(key, title, items) {
  const section = element("section","","edit-section");
  const list = element("div","");
  const add = smallButton("＋ 新增",()=>appendRow({},null));
  add.setAttribute("aria-label","新增"+title);
  const heading = element("div","","edit-heading");
  heading.append(element("h4",title),add);
  section.append(heading,list);
  function appendRow(item,index) {
    const row = element("div","","edit-item");
    if (index!==null) row.dataset.original = String(index);
    const field = minutesField(title,item.text,8000,2);
    field.placeholder = "輸入"+title;
    const remove = smallButton("移除",()=>{
      row.remove();
      minutesEdit.dirty = true;
      add.disabled = list.children.length>=200;
    });
    remove.setAttribute("aria-label","移除這筆"+title);
    row.append(field,remove);
    if (key==="actions") {
      const details = element("div","","edit-task");
      for (const [name,label] of [["owner","負責人"],["due","期限"]]) {
        const wrap = element("label",label);
        const input = minutesField(label,item[name],300);
        input.placeholder = "待確認";
        input.dataset.task = name;
        wrap.append(input);
        details.append(wrap);
      }
      row.append(details);
    }
    list.append(row);
    add.disabled = list.children.length>=200;
    if (index===null) {
      minutesEdit.dirty = true;
      field.focus();
    }
  }
  items.forEach(appendRow);
  $("editMinutesFields").append(section);
  return list;
}

$("editMinutes").onclick = () => {
  const result = currentSpeech?.minutes;
  const meta = viewedRevision?.meta || result?.history?.at(-1);
  if (!meta || minutesEdit || $("editMinutes").hidden || $("approveMinutes").disabled || $("makeNotes").disabled) return;
  const notes = viewedRevision?.notes || result.notes;
  historyRequest++;
  $("historyStatus").textContent = "";
  versionToggle.setAttribute("aria-expanded","false");
  const fields = $("editMinutesFields");
  const overview = minutesField("會議摘要",notes.overview,24000,5);
  const reason = minutesField("修訂原因","",160);
  reason.placeholder = "選填，請勿填入個資";
  minutesEdit = {id:speechId,number:meta.number,token:result.token,overview,reason,lists:{},dirty:false,saving:false};
  $("editMinutesTitle").textContent = "編輯第 "+meta.number+" 版";
  $("editSourceNotice").hidden = !result.stale && !meta.legacy && meta.number===result.history.at(-1).number;
  fields.replaceChildren(element("h4","會議摘要"),overview);
  for (const [key,title] of editableSections)
    minutesEdit.lists[key] = minutesSection(key,title,notes[key] || []);
  const label = element("label","修訂原因");
  label.append(reason);
  fields.append(label);
  $("notesPanel").dataset.editing = "true";
  $("minutesEditor").hidden = false;
  window.addEventListener("beforeunload",warnMinutesEdit);
  overview.focus({preventScroll:true});
  $("notesPanel").scrollIntoView({block:"start"});
};
$("minutesEditor").oninput = () => {
  if (minutesEdit) minutesEdit.dirty = true;
  $("editMinutesStatus").textContent = "";
};
$("cancelMinutesEdit").onclick = () => {
  if (leaveMinutesEdit()) $("editMinutes").focus();
};
$("minutesEditor").onsubmit = async event => {
  event.preventDefault();
  const draft = minutesEdit;
  if (!draft || draft.saving || draft.id!==speechId || !signedIn) return;
  const status = $("editMinutesStatus");
  if (!draft.dirty) {
    status.textContent = "尚未修改內容。";
    return;
  }
  const current = currentSpeech?.minutes;
  if (current?.token && current.token!==draft.token) {
    const latest = current.history?.at(-1);
    if (!latest || current.status==="working" || inputsChanged(current)) {
      status.textContent = "資料正在更新，請稍後再儲存。";
      return;
    }
    if (!confirm("編輯期間，會議資料或紀錄已更新至第 "+latest.number+" 版。\n仍要以第 "+draft.number+
        " 版的編輯內容另存新版嗎？不會合併其他人的修改，原版仍保留。逐字稿或會議資料有變更時，舊引用將不沿用。")) return;
    draft.token = current.token;
  }
  const notes = {overview:draft.overview.value.trim()};
  for (const [key,list] of Object.entries(draft.lists)) {
    notes[key] = Array.from(list.children,row=>{
      const item = {text:row.querySelector("textarea").value.trim()};
      if (row.dataset.original!==undefined) item.original = Number(row.dataset.original);
      for (const input of row.querySelectorAll("[data-task]")) item[input.dataset.task] = input.value.trim();
      return item;
    });
  }
  const empty = [...$("editMinutesFields").querySelectorAll("textarea")].find(field=>!field.value.trim());
  if (empty) {
    status.textContent = "請填寫內容或移除空白項目。";
    empty.focus();
    return;
  }
  const body = {token:draft.token,number:draft.number,reason:draft.reason.value.trim(),notes};
  draft.saving = $("editMinutesFields").disabled = $("saveMinutesEdit").disabled = $("cancelMinutesEdit").disabled = true;
  status.textContent = "正在儲存…";
  try {
    const latest = await (await api(minutesPath(draft.id)+"/edit",{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
    })).json();
    if (draft!==minutesEdit || draft.id!==speechId) return;
    closeMinutesEditor();
    currentSpeech.minutes = latest;
    selectRevision(null);
    void refresh().catch(()=>{ if (draft.id===speechId) scheduleMinutesSync(); });
  } catch (error) {
    if (draft!==minutesEdit) return;
    draft.saving = $("editMinutesFields").disabled = $("saveMinutesEdit").disabled = $("cancelMinutesEdit").disabled = false;
    status.textContent = error.status===422 ? "請檢查欄位內容與長度。" : error.message;
    if (error.status===409) scheduleMinutesSync();
  }
};

function downloadMinutesText(text,meta,edition) {
  const url = URL.createObjectURL(new Blob(["\uFEFF",text],{type:"text/plain;charset=utf-8"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "會議紀錄-第"+meta.number+"版-"+(meta.approvedAt?"已定稿":"未定稿")+"-"+edition+"-"+speechId+".txt";
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),60000);
}

function historySections(entry) {
  const {notes,source} = entry;
  const sections = [["摘要",[notes.overview]]];
  for (const [key,title] of [["discussion","討論過程與理由"],["decisions","明確決議"],["actions","待辦事項"],
      ["followups","下次追蹤"],["questions","待確認事項"]]) {
    const items = (notes[key] || []).map(item=>{
      const refs = (item.refs || []).map(n=>source?.turns[n-1] ? displayClock(source.turns[n-1].at) : "第 "+n+" 段");
      return item.text + (item.owner!==undefined ? "　負責人 "+item.owner+"　期限 "+item.due : "") +
        (refs.length ? "　["+refs.join("、")+"]" : "");
    });
    sections.push([title,items]);
  }
  return sections;
}

function archivedText(entry) {
  const {meta} = entry;
  const lines = [meta.topic || "會議紀錄",versionInfo(meta),"修訂原因　"+meta.reason,
    meta.provider==="manual" ? "來源　人工編輯" : "模型　"+(meta.model || "未記錄")];
  for (const [title,items] of historySections(entry)) {
    if (items.length) lines.push("",title,...items.map(text=>"• "+text));
  }
  return lines.join("\n");
}

function archivedSource(source) {
  if (!source) return "此舊版本未保存當時的逐字稿。";
  const rows=source.turns.map((turn,i)=>source.voices?.[i] || [{
    who:turn.speaker==null ? "" : "d"+turn.speaker+(turn.part?"_"+turn.part:""),text:turn.text
  }]);
  const codes=new Map();
  for (const i of spokenOrder(source.turns)) {
    for (const {who,text} of rows[i]) {
      if (who && !who.startsWith("v") && text?.trim() && !codes.has(who)) codes.set(who,speakerCode(codes.size));
    }
  }
  function label(key) {
    if (!key) return "未辨識";
    const role=key.startsWith("r") ? source.plan.roles?.[Number(key.slice(1))] : "";
    const name=source.aliases?.[key] ?? (key.startsWith("d") ? source.names?.[key.slice(1).split("_")[0]] : "");
    if (name) return name;
    if (role && !numberedRole(role)) return role;
    return codes.has(key) ? "發言者 "+codes.get(key) : "講者待核對";
  }
  const lines = [];
  for (const [key,title] of [["topic","主題"],["attendees","出席人數"],["agenda","議程"],["previous_minutes","上次紀錄"],
      ["reference_text","參考文件"],["reference_terms","術語"]]) {
    if (source.plan[key]) lines.push(title+"　"+source.plan[key]);
  }
  if (source.meeting_note) lines.push("會議筆記　"+source.meeting_note);
  lines.push("","紀錄者標記及校正");
  for (const item of source.items) {
    if (item.edits) continue;
    lines.push(item.spans.map(s=>displayClock(s.start)).join("、")+"　"+item.tag+"　"+(item.note || ""));
  }
  lines.push("","逐字稿與講者");
  source.turns.forEach((turn,i)=>{
    for (const part of rows[i])
      lines.push(displayClock(turn.at)+"　"+label(part.who)+"　"+part.text);
  });
  return lines.join("\n");
}

function compareHistory(container,previous,entry) {
  const before = historySections(previous);
  let changed = false;
  historySections(entry).forEach(([title,items],i)=>{
    const old = [...before[i][1]], added = [];
    for (const item of items) {
      const index = old.indexOf(item);
      if (index===-1) added.push(item);
      else old.splice(index,1);
    }
    if (!old.length && !added.length) return;
    changed = true;
    container.append(element("h3",title));
    for (const line of old) container.append(element("p","前版　"+line,"revision-old"));
    for (const line of added) container.append(element("p","新版　"+line,"revision-new"));
  });
  if (!changed) container.append(element("p","兩版會議紀錄的文字與引用相同。"));
  if (entry.changes) {
    container.append(element("h3","原始資料的修改"));
    const details = element("div","");
    renderChanges(details,entry.changes.items);
    container.append(details);
  }
}

async function openHistory(number,action) {
  const seq = ++historyRequest, id = speechId, generation = epoch;
  const valid = () => seq===historyRequest && id===speechId && generation===epoch && signedIn;
  const load = async n => (await api(minutesPath(id)+"/versions/"+n)).json();
  $("historyStatus").textContent = "正在讀取第 "+number+" 版…";
  try {
    const [entry,previous] = await Promise.all([load(number),action==="compare" ? load(number-1) : null]);
    if (!valid()) return;
    $("historyStatus").textContent = "";
    if (action==="view") return selectRevision(entry);
    if (action==="download") return downloadMinutesText(archivedText(entry),entry.meta,"詳細版");
    const dialog = $("historyDialog"), content = $("historyContent");
    $("historyHeading").textContent="比較第 "+(number-1)+" 版與第 "+number+" 版";
    content.replaceChildren(element("p","修訂原因　"+entry.meta.reason));
    compareHistory(content,previous,entry);
    dialog.showModal();
    dialog.scrollTop=0;
  } catch (err) {
    if (valid()) $("historyStatus").textContent="無法讀取歷史版本。"+err.message;
  }
}
$("closeHistory").onclick=()=>$("historyDialog").close();
$("historyDialog").onclose=()=>$("historyContent").replaceChildren();

function renderHistory(versions) {
  $("minutesHistory").hidden=false;
  $("historyTitle").textContent="修訂歷程 · "+versions.length+" 版";
  const list = $("historyList");
  list.replaceChildren();
  const latest = versions.at(-1).number;
  const selected = viewedRevision?.meta.number ?? latest;
  for (const meta of [...versions].reverse()) {
    const active = selected===meta.number;
    const row = element("article","",active ? "history-row selected" : "history-row");
    const view = ()=>openHistory(meta.number,"view");
    const desc = element("button","","history-select");
    desc.type = "button";
    desc.onclick = view;
    desc.setAttribute("aria-current",String(active));
    desc.setAttribute("aria-controls","minutesMain");
    desc.append(element("strong",versionTitle(meta)+(active ? " · 目前顯示" : meta.number===latest ? " · 最新版" : "")),
      element("span",minutesDate(meta.created)+" · "+meta.author,"history-meta"));
    if (meta.approvedAt) {
      desc.append(element("span",minutesDate(meta.approvedAt)+" · "+meta.approvedBy+" 定稿","history-meta"));
    }
    desc.append(element("span",meta.reason));
    const controls = element("div","","history-tools");
    if (meta.number>1) controls.append(smallButton("與前版比較",()=>openHistory(meta.number,"compare")));
    controls.append(smallButton("下載",()=>openHistory(meta.number,"download")));
    row.append(desc,controls);
    list.append(row);
  }
}
