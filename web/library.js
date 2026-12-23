"use strict";

// Filtering only affects the library. Live recording, replay and polling keep the full list.
function recordingPage(list,query,filter,page,size=6) {
  const lower=value=>value.normalize("NFKC").toLowerCase();
  const words=lower(query).trim().split(/\s+/).filter(Boolean);
  const items=list.filter(m=>{
    const type=m.practice || m.source==="simulation" ? "simulation" : m.source || "live";
    const summary=m.speech?.minutes?.status;
    const attention=[summary,m.speech?.status,m.drive?.status].includes("failed") ||
      (m.backup_allowed && m.drive?.status==="not_connected") || m.drive?.status==="interrupted" ||
      !!m.error || m.state==="recording" || m.state==="simulating";
    if (filter==="attention" ? !attention :
        filter==="summary" ? summary!=="complete" : filter!=="all" && filter!==type) return false;
    if (!words.length) return true;
    const d=new Date(m.created_at*1000);
    const iso=[d.getFullYear(),String(d.getMonth()+1).padStart(2,"0"),String(d.getDate()).padStart(2,"0")].join("-");
    const haystack=lower([m.speech?.topic,m.filename,m.id,iso,iso.replaceAll("-","/"),d.toLocaleDateString("zh-TW")].join(" "));
    return words.every(w=>haystack.includes(w));
  });
  const pages=Math.max(1,Math.ceil(items.length/size));
  page=Math.max(1,Math.min(page,pages));
  const start=(page-1)*size;
  return {page,pages,total:items.length,start,items:items.slice(start,start+size)};
}

const library=(()=>{
  let recordings=[], page=1;
  const query=$("recordingQuery"), filter=$("recordingFilter"), box=$("meetings");
  function jump(id) {
    const target=$(id);
    if (!target || target.hidden) return;
    target.focus({preventScroll:true});
    target.scrollIntoView({block:"start"});
  }
  function draw() {
    const result=recordingPage(recordings,query.value,filter.value,page);
    page=result.page;
    const total=result.total;
    $("libraryCount").textContent=total ?
      "顯示第 "+(result.start+1)+"–"+(result.start+result.items.length)+" 筆，共 "+total+" 筆" :
      recordings.length ? "沒有符合條件的錄音" : "目前沒有錄音";
    $("libraryPages").hidden=result.pages===1;
    $("libraryPage").textContent=page+" / "+result.pages;
    $("prevRecordings").disabled=page===1;
    $("nextRecordings").disabled=page===result.pages;
    const expanded=new Set([...box.querySelectorAll("details[open]")].map(d=>d.dataset.id));
    const focused=box.contains(document.activeElement) && document.activeElement;
    const priorId=focused && focused.closest(".item")?.dataset.id;
    box.replaceChildren(...result.items.map(m=>{
      const row=meetingRow(m);
      const details=row.querySelector("details");
      if (details && expanded.has(m.id)) details.open=true;
      return row;
    }));
    if (!total && recordings.length) box.append(smallButton("清除篩選",()=>{reset();query.focus()}));
    if (priorId) {
      const row=Array.from(box.children).find(r=>r.dataset.id===priorId);
      const next=row && [...row.querySelectorAll("summary,button,a")].find(n=>n.textContent===focused.textContent);
      next?.focus({preventScroll:true});
    }
  }
  function reset() { query.value=""; filter.value="all"; page=1; draw(); }
  query.oninput=filter.onchange=()=>{page=1;draw()};
  for(const [id,step] of [["prevRecordings",-1],["nextRecordings",1]]) {
    $(id).onclick=()=>{page+=step;draw();jump("libraryTitle")};
  }
  document.querySelectorAll("[data-jump]").forEach(b=>b.onclick=()=>jump(b.dataset.jump));
  return {
    redraw:draw,
    clear(){recordings=[];reset()},
    update(list){recordings=list;draw()},
    jump
  };
})();
