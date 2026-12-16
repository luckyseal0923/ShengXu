"use strict";

// Single-turn controls share the same time spans and revisions as batch edits.
let inlineDraft = null, inlineMore = -1;
let inlineQueue = Promise.resolve(), inlineEpoch = 0;
const inlinePending = new Set();
const inlineList = $("turns");
function resetInline() {
  inlineEpoch++;
  inlineDraft = null;
  inlineMore = -1;
  resetFollow();
  inlinePending.clear();
  inlineQueue = Promise.resolve();
  inlineList.replaceChildren();
}

function inlineOptions() {
  const {available,used,codes} = directory;
  const keys = [...available].sort((a,b)=>Number(!codes.has(a) && !used.has(a))-Number(!codes.has(b) && !used.has(b)));
  const options = keys.map(key=>{
    const name = voiceName(key);
    const short = personName(key) || codes.get(key) || name;
    return {key,name,short,manual:key.startsWith("r") && codes.has(key)};
  });
  return {options,stamp:JSON.stringify([speechId,currentSpeech.final,options.map(o=>[o.key,o.manual,codes.get(o.key)])])};
}
// Names can change while a turn is selected. Update only the affected labels.
let inlineNames=new Map();
function syncInlineNames({options}) {
  const changed=new Map();
  for (const option of options) {
    const old=inlineNames.get(option.key);
    if (old && (old.name!==option.name || old.short!==option.short)) changed.set(option.key,option);
  }
  inlineNames=new Map(options.map(o=>[o.key,o]));
  if (!changed.size) return;
  for (const title of inlineList.querySelectorAll(".person-link")) {
    if (!changed.has(title.dataset.key)) continue;
    const i=Number(title.closest(".turn-row").dataset.index);
    if (!currentSpeech.turns[i]) continue;
    const line=voiceLines(currentSpeech.turns[i],i).find(p=>p.key===title.dataset.key);
    if (line) title.textContent=line.label;
  }
  for (const b of inlineList.querySelectorAll('[data-action="speaker"]')) {
    const option=changed.get(b.dataset.value);
    if (!option) continue;
    b.textContent=option.short;
    b.title=option.name;
    b.setAttribute("aria-label",b.parentNode.firstElementChild.textContent+" "+option.name);
  }
}
function exactSingle(m,t) {
  return m.spans.length===1 && m.spans[0].start===t.at && m.spans[0].end===spanOf(t).end;
}
function rowAt(index) {
  return inlineList.children[index];
}
function inlineButton(label,action,value,pressed) {
  const b=element("button",label,"inline-btn");
  b.type="button";
  b.dataset.action=action;
  b.dataset.value=value;
  if (pressed!==undefined) b.setAttribute("aria-pressed",String(pressed));
  return b;
}
function addInline(row,pick,t,index,opts,matches) {
  row.dataset.index=index;
  const content=element("div","","turn-content");
  const controls=element("div","","turn-controls");
  content.append(pick,turnAudioButton(t,index));
  row.append(content,controls);
  const time = displayClock(t.at);
  const parts=pieces(t,index);
  const autoId=parts[0]?.autoId;
  if (autoId) {
    const undo=smallButton("撤銷自動校正",()=>{
      const mark=markData.items.find(m=>m.id===autoId && m.automatic);
      if (!mark || currentSpeech?.voices?.[index]?.[0]?.autoId!==autoId) return;
      undo.disabled=true;
      void saveChange(speechId,mark,true).finally(()=>{undo.disabled=false;});
    });
    undo.title="還原原始講者，重新累積這位講者的聲音樣本";
    content.append(undo);
  }
  for (const [n,p] of parts.entries()) {
    const bar=element("div","","inline-bar");
    const title=parts.length===1 ? "講者" : (n===0?"前段":"後段");
    bar.dataset.piece=n;
    bar.setAttribute("role","group");
    bar.setAttribute("aria-label",time+" "+title);
    bar.append(element("span",title,"inline-caption"));
    const choices=opts.options.filter(o=>o.key!==parts[1-n]?.who);
    const main=choices.filter((o,i)=>i<4 || o.manual || p.who===o.key);
    const shown=inlineMore===index ? choices : main;
    for (const o of shown) {
      const b=inlineButton(o.short,"speaker",o.key,p.who===o.key);
      colorSpeaker(b,o.key);
      b.title=o.name;
      b.setAttribute("aria-label",title+" "+o.name);
      bar.append(b);
    }
    if (choices.length>main.length) {
      const more=inlineButton(inlineMore===index?"收起":"其他","more","");
      more.setAttribute("aria-expanded",String(inlineMore===index));
      bar.append(more);
    }
    const plus=inlineButton("＋ 新講者","speaker","new");
    plus.title="新增本場代號，指定這一段";
    bar.append(plus);
    if (directory.waiting.has(p.who)) {
      plus.disabled=true;
      plus.title="正在比對本場聲音，完成後即可新增講者";
    }
    if (n===0) {
      const menu=element("details","","turn-extra");
      const toggle=element("summary","⋯","inline-btn");
      toggle.setAttribute("aria-label",time+" 更多講者操作");
      toggle.title="更多講者操作";
      const split=inlineButton("拆分講者","split","");
      split.disabled=Array.from(t.text).length<2;
      menu.append(toggle,split);
      if (parts.length===2) menu.append(inlineButton("整段改為一人","assign",""));
      bar.append(menu);
    }
    controls.append(bar);
  }
  const tags=element("div","","inline-tags");
  tags.setAttribute("role","group");
  tags.setAttribute("aria-label",time+" 即時標記");
  for (const label of markTags) {
    const has=matches.some(m=>m.tag===label && exactSingle(m,t));
    const b=inlineButton((label==="重點"?"★ ":"")+label,"tag",label,has);
    b.dataset.tag=label;
    if (has && label!=="校正" && label!=="備註") b.title="再點一次移除這段標籤";
    tags.append(b);
  }
  controls.append(tags);
  for (const m of matches) {
    if (!m.note && exactSingle(m,t)) continue;
    const chip=element("span",markName(m)+(m.spans.length>1?" · 多段":""),"mark-chip");
    chip.dataset.tag=m.tag;
    content.append(chip);
  }
  const status=element("div","","inline-status");
  status.setAttribute("role","status");
  content.append(status);
  if (inlineDraft?.index===index) controls.append(inlineDraft.form);
}
function inlineNotice(index,text,error=false) {
  const node=rowAt(index)?.querySelector(".inline-status");
  if (!node) return;
  if (liveFeed() && atLiveEdge()) requestFollow();
  node.textContent=text;
  node.classList.toggle("error",error);
}
function repaintInline(index) {
  if (rowAt(index)) rowAt(index).rowStamp=null;
  renderTurns();
}
function closeInlineNote() {
  inlineDraft?.form.remove();
  inlineDraft=null;
  resumeFollow();
}
function openInlineNote(index,label) {
  if (inlineDraft) {
    if (inlineDraft.index===index && inlineDraft.label===label) return inlineDraft.input.focus();
    inlineNotice(index,"請先儲存或取消正在編輯的內容。",true);
    return;
  }
  const t=currentSpeech.turns[index];
  const form=element("div","","inline-editor");
  const input=document.createElement("textarea");
  input.rows=2;
  input.maxLength=600;
  input.setAttribute("aria-label",displayClock(t.at)+" "+label);
  input.placeholder=label==="校正"?"填寫正確文字，原文會保留":"輸入這段話的備註";
  if (label==="校正") input.value=t.text;
  const save=inlineButton("儲存"+label,"write",label);
  form.append(input,save,inlineButton("取消","cancel",""));
  inlineDraft={index,label,input,form};
  rowAt(index).querySelector(".turn-controls").append(form);
  input.focus({preventScroll:true});
  form.scrollIntoView({block:"nearest"});
}

// Serialize rapid changes so the next speaker edit sees the last saved revision.
// Drop queued actions when switching meetings or replacing a preview with the final text.
function queueInline(index,action,task) {
  const token=index+":"+action;
  if (inlinePending.has(token)) return;
  const generation=inlineEpoch, id=speechId, t=currentSpeech.turns[index];
  const valid=()=>generation===inlineEpoch && id===speechId && currentSpeech &&
    currentSpeech.turns[index]?.at===t.at && currentSpeech.turns[index]?.text===t.text;
  inlinePending.add(token);
  inlineNotice(index,"儲存中…");
  inlineQueue=inlineQueue.then(async()=>{
    try {
      if (!valid()) return;
      const message=await task();
      if (valid()) inlineNotice(index,message || "");
    } catch(err) {
      if (valid()) inlineNotice(index,err.message || "儲存失敗，請重試。",true);
    } finally {
      if (generation===inlineEpoch) inlinePending.delete(token);
    }
  });
}
function quickTag(index,tag,note="") {
  const t=currentSpeech.turns[index], draft=note && inlineDraft;
  queueInline(index,"tag-"+tag,async()=>{
    const old=!note && markData.items.find(m=>m.tag===tag && !m.note && exactSingle(m,t));
    const mark=old || newMark(tag,[spanOf(t)],note);
    const ok=await saveChange(speechId,mark,!!old);
    if (!ok) {
      if (pendingMarks.has(mark.id) && draft && draft===inlineDraft) closeInlineNote();
      throw Error($("markStatus").textContent || "標記未儲存。");
    }
    if (draft && draft===inlineDraft) closeInlineNote();
    return old?"已移除「"+tag+"」":"已標記「"+tag+"」";
  });
}
function quickSpeaker(index,n,key) {
  if (voiceMode || editTag || voiceBusy) return inlineNotice(index,"請先完成上方編輯或等待講者處理完成。",true);
  queueInline(index,"speaker-"+n+"-"+key,async()=>{
    if (voiceMode || editTag || voiceBusy) throw Error("請先完成上方講者操作。");
    const t=currentSpeech.turns[index], parts=pieces(t,index);
    if (!parts[n] || parts[n].who===key) return "";
    let body={action:"assign",target:key,refs:[index+1]};
    if (parts.length===2) {
      if (parts[1-n].who===key) throw Error("前後段講者相同，請從「⋯」選擇整段改為一人。");
      body={...body,action:"split",target:n===0?key:parts[0].who,
        other:n===1?key:parts[1].who,cut:Array.from(parts[0].text).length};
    }
    const old=inlineMore;
    inlineMore=-1;
    if (old!==-1 && rowAt(old)) rowAt(old).rowStamp=null;
    if (!await saveVoiceEdit(body,true)) throw Error("講者尚未儲存，請重試。");
    return "已指定 "+voiceName(pieces(t,index)[n]?.who)+(key==="new" && !soundSession?"。未啟用聲音比對。":"");
  });
}

inlineList.addEventListener("click",e=>{
  const b=e.target.closest("button.inline-btn");
  if (!b || !currentSpeech) return;
  const index=Number(b.closest(".turn-row").dataset.index);
  const {action,value}=b.dataset;
  if (action==="split" || action==="assign") {
    if (voiceMode || editTag || voiceBusy || inlineDraft) return inlineNotice(index,"請先完成目前的編輯。",true);
    if (picks.size>=2) return inlineNotice(index,"請先取消批次選取。",true);
    b.closest("details").open=false;
    picks.clear();
    picks.add(index);
    updatePick();
    editVoice(action);
    return;
  }
  if (action==="more") {
    const previous=inlineMore;
    inlineMore=previous===index?-1:index;
    if (previous!==-1 && rowAt(previous)) rowAt(previous).rowStamp=null;
    repaintInline(index);
    return;
  }
  if (action==="speaker") {
    if (b.getAttribute("aria-pressed")==="true") return;
    quickSpeaker(index,Number(b.closest(".inline-bar").dataset.piece),value);
  }
  if (action==="tag") {
    if (value==="校正" || value==="備註") openInlineNote(index,value);
    else quickTag(index,value);
  }
  if (action==="cancel") closeInlineNote();
  if (action==="write" && inlineDraft?.index===index) {
    const text=inlineDraft.input.value.trim();
    if (!text) return inlineNotice(index,"請填寫內容。",true);
    quickTag(index,value,text);
  }
});
