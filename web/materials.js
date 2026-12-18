"use strict";

// Only the editable text and terms are saved with the meeting.
globalThis.meetingMaterials = (() => {
  const panels = {};
  const trigger = $("reviewTerms"), status = $("reviewStatus"), results = $("termResults");
  let review = null;

  function clearReview() {
    review = null;
    trigger.disabled = false;
    status.textContent = "";
    results.replaceChildren();
  }

  function mount(prefix) {
    const current = prefix === "current";
    const box = element("div","","material-box");
    const label = element("label","上傳會議資料（選填）");
    const file = document.createElement("input");
    Object.assign(file,{type:"file",multiple:true,accept:".pdf,.docx,.pptx"});
    label.append(file);
    const message = element("p","","hint");
    message.setAttribute("role","status");
    const preview = element("details","");
    const summary = element("summary","");
    preview.append(summary);
    function field(name,rows,maxLength,placeholder) {
      const wrap = element("label",name), area = document.createElement("textarea");
      Object.assign(area,{rows,maxLength,placeholder,autocomplete:"off"});
      wrap.append(area);
      preview.append(wrap);
      return area;
    }
    const terms = field("本場術語",2,1500,"可補充 PICC、跨科照護小組等專有名詞");
    preview.append(element("p","用頓號或換行分隔，重要的詞放前面。雲端轉錄由 Deepgram 自動採用最多 50 個符合長度與篩選條件的詞，提示另計費。會中儲存後會更新即時辨識。清空術語可停用提示，參考文字仍可供摘要使用。","hint"));
    const text = field("參考文字",6,24000,"可直接貼上文字，或在上傳後刪除不需要的段落");
    const outline = field("建議議程（按下方按鈕才會帶入）",3,8000,"");
    const agenda = $(prefix+"Agenda");
    const copy = smallButton("附加到本次議程",()=>{
      const value = [agenda.value.trim(),outline.value.trim()].filter(Boolean).join("\n");
      if (value.length>agenda.maxLength) return alert("議程合計超過 8,000 字，請先精簡。");
      agenda.value = value;
      outline.value = "";
      message.textContent = "已附加到本次議程。" + saveHint();
      update();
    });
    const clear = smallButton("清除參考資料",()=>{
      if (!confirm("清除參考文字、術語和建議議程？已帶入的本次議程會保留。")) return;
      show(prefix,{});
      message.textContent = "已清除欄位。" + saveHint();
    });
    const p = panels[prefix] = {file,text,terms,outline,preview,message,update,job:null};
    const saveHint = ()=>current ? "請按「儲存設定」套用到本場。" : "開始錄音、上傳音檔或開始模擬時會一併儲存。";
    function update() {
      summary.textContent = text.value || terms.value ?
        "檢視與編輯 · 參考文字 "+text.value.length+" / 24,000 字 · 術語 "+terms.value.length+" / 1,500 字" :
        "貼上參考文字或填寫術語";
      outline.parentElement.hidden = copy.hidden = !outline.value;
      clear.hidden = !(text.value || terms.value || outline.value || p.job);
      if (current) {
        if (review && !saved()) clearReview();
        $("planMessage").textContent = "";
      }
    }
    for (const input of [text,terms]) input.oninput = ()=>{
      message.textContent = saveHint();
      update();
    };
    preview.append(copy,clear);
    box.append(label,element("p","文字型 PDF（前 100 頁）、Word（DOCX）、PowerPoint（PPTX），每份上限 15 MB。聲緒不保存原檔。雲端版由 Deepgram 參考術語、Gemini 校對與摘要。地端版由 Ollama 參考文字與術語整理摘要。請先移除姓名、病人資料與機密。","hint"),message,preview);
    $(prefix+"Fields").append(box);
    file.onchange = async()=>{
      const files = Array.from(file.files);
      file.value = "";
      if (!files.length || p.job) return;
      const job = p.job = new AbortController();
      const warnings = [];
      let imported = 0;
      try {
        file.disabled = true;
        update();
        for (const doc of files) {
          const kind = doc.name.split(".").pop().toLowerCase();
          if (!["pdf","docx","pptx"].includes(kind) || doc.size>15*1024*1024) {
            warnings.push(doc.name+" 格式不符或超過 15 MB。");
            continue;
          }
          if (text.value.length>=text.maxLength) {
            warnings.push("參考文字已滿，剩餘文件未匯入。");
            break;
          }
          message.textContent = "正在擷取 "+doc.name+"…";
          try {
            const data = await (await api("/api/meeting-materials?kind="+kind,{
              method:"POST",headers:{"Content-Type":"application/octet-stream"},body:doc,signal:job.signal
            })).json();
            if (job!==p.job) return;
            let truncated = data.truncated;
            for (const [area,value,join] of [[text,data.text,"\n\n"],[terms,data.terms,"、"],[outline,data.outline,"\n"]]) {
              const merged = [area.value,value].filter(Boolean).join(join);
              if (merged.length>area.maxLength) truncated = true;
              area.value = merged.slice(0,area.maxLength).replace(/[\uD800-\uDBFF]$/,"");
            }
            if (truncated) warnings.push(doc.name+" 僅匯入部分內容，請核對。");
            imported++;
            preview.open = true;
            update();
          } catch(err) {
            if (job!==p.job) return;
            warnings.push(doc.name+" "+err.message);
          }
        }
        message.textContent = warnings.join(" ") + (imported ? "已匯入 "+imported+" 份，請核對文字與術語。"+saveHint() : "");
      } finally {
        if (p.job===job) {
          p.job = null;
          file.disabled = false;
          update();
        }
      }
    };
    update();
  }

  function show(prefix,plan) {
    const p = panels[prefix];
    p.job?.abort();
    p.job = null;
    p.file.disabled = prefix==="pre" && (!signedIn || busy());
    p.file.value = p.outline.value = p.message.textContent = "";
    p.text.value = plan.reference_text || "";
    p.terms.value = plan.reference_terms || "";
    p.preview.open = false;
    if (prefix==="current") {
      clearReview();
      $("termReview").hidden = true;
    }
    p.update();
  }
  function read(prefix) {
    const p = panels[prefix];
    if (p.job) throw Error("會議文件仍在擷取中，請稍候。");
    return {reference_text:p.text.value.trim(),reference_terms:p.terms.value.trim()};
  }
  function saved() {
    const p = panels.current, plan = planOf();
    return !p.job && p.text.value.trim()===(plan.reference_text || "") &&
      p.terms.value.trim()===(plan.reference_terms || "");
  }
  function sync() {
    showTermStatus();
    const plan = planOf();
    if (review && (review.id!==speechId || review.final!==!!currentSpeech?.final || !saved())) clearReview();
    $("termReview").hidden = currentSpeech?.model_provider === "local" ||
      !(minutesReady && currentSpeech?.turns.length && (plan.reference_text || plan.reference_terms));
  }
  function eligible(job,index) {
    const turn = job.turns[index], latest = currentSpeech?.turns[index];
    return job===review && job.id===speechId && job.final===!!currentSpeech?.final && saved() &&
      turn && latest && turn.at===latest.at && turn.text===latest.text &&
      !markData.items.some(m=>m.tag==="校正" && m.spans.some(s=>overlaps(turn,s)));
  }
  function showCount() {
    status.textContent = results.childElementCount ? "待核對 "+results.childElementCount+" 筆，採用後會保留原句。" : "目前沒有待核對的建議。";
  }
  function cardFor(job,edit) {
    const index = edit.ref-1;
    if (!eligible(job,index)) return;
    const turn = job.turns[index], card = element("article","");
    const revised = turn.text.replace(edit.original,()=>edit.replacement);
    const discard = ()=>{card.remove(); showCount();};
    const accept = smallButton("採用校正",async()=>{
      if (!eligible(job,index)) {
        discard();
        return alert("原句或校正已變更，請重新校對。");
      }
      accept.disabled = true;
      const mark = newMark("校正",[spanOf(turn)],revised);
      const ok = await saveChange(job.id,mark);
      if (job!==review) return;
      if (ok) discard();
      else {
        accept.disabled = pendingMarks.has(mark.id);
        status.textContent = "未完成儲存，請查看標記提示。";
      }
    });
    card.append(element("strong",displayClock(turn.at)+"　"+edit.original+" → "+edit.replacement),
      element("p",turn.text),element("p","資料依據　"+edit.evidence,"hint"),
      accept,smallButton("略過",discard),smallButton("前往原句",()=>rowAt(index)?.scrollIntoView({block:"center"})));
    results.append(card);
  }
  trigger.onclick = async()=>{
    if (currentSpeech?.model_provider === "local") return alert("地端模擬請使用人工文字校正。");
    if (!saved()) return alert("請先在「編輯會議資料」按「儲存設定」。");
    if (!confirm("將本場已儲存的參考文字、術語和目前逐字稿送至 Google Gemini 校對，會使用額度。每次最多列出 30 筆，採用後才加上校正標記。請確認已取得同意且不含個資或機密。")) return;
    const job = review = {id:speechId,final:!!currentSpeech.final,turns:currentSpeech.turns.slice()};
    trigger.disabled = true;
    results.replaceChildren();
    status.textContent = "正在核對專有名詞…";
    try {
      const edits = await (await api("/api/meetings/"+job.id+"/proofread?version="+markData.version+"&final="+job.final,{method:"POST"})).json();
      if (job!==review) return;
      edits.forEach(edit=>cardFor(job,edit));
      showCount();
    } catch(err) {
      if (job===review) status.textContent = err.message;
    } finally {
      if (job===review) trigger.disabled = false;
    }
  };
  mount("pre");
  mount("current");
  return {show,read,sync};
})();
