"use strict";

// Keep the editor outside the transcript redraw cycle. One writer per meeting.
const meetingNote = (() => {
  const panel = $("meetingNotePanel"), input = $("meetingNote"), save = $("saveMeetingNote");
  const reload = $("reloadMeetingNote"), badge = $("meetingNoteBadge");
  // On narrow screens the two floating controls already occupy both corners.
  function placeMarks() {
    if (compactPeople.matches) $("turns").before($("markList"));
    else panel.after($("markList"));
  }
  compactPeople.addEventListener("change", placeMarks);
  placeMarks();

  let editor = null, timer, composing = false;
  const dirty = () => !!editor && (input.value !== editor.saved || !!editor.writing);

  function status(message, error = false) {
    panel.toggleAttribute("data-error", error);
    $("meetingNoteStatus").textContent = message;
    badge.textContent = error ? "尚未儲存" : dirty() ? "編輯中" : input.value ? "已記錄" : "";
    save.disabled = !dirty() || !!editor?.writing || composing;
  }
  function reset() {
    clearTimeout(timer);
    editor = null;
    composing = false;
    input.value = "";
    panel.open = false;
    panel.hidden = reload.hidden = true;
    status("");
  }
  function sync(data) {
    const revision = data.note_revision || 0;
    if (editor && (dirty() || composing || revision <= editor.revision)) return;
    editor = {id:speechId, generation:epoch, revision, saved:data.meeting_note || ""};
    input.value = editor.saved;
    panel.hidden = false;
    reload.hidden = true;
    status(editor.saved ? "已儲存" : "最多 8,000 字");
  }
  function flush() {
    clearTimeout(timer);
    const e = editor;
    if (!e || !dirty()) return Promise.resolve(true);
    if (e.writing) return e.writing;
    if (composing || !signedIn || e.id !== speechId || e.generation !== epoch) return Promise.resolve(false);
    e.writing = write(e).finally(() => {
      e.writing = null;
      if (e !== editor) return;
      if (dirty()) save.disabled = composing;
      else status("已儲存");
    });
    status("儲存中…");
    return e.writing;
  }
  async function write(e) {
    try {
      while (e === editor && input.value !== e.saved && !composing) {
        const text = input.value;
        const abort = new AbortController();
        const timeout = setTimeout(() => abort.abort(), 10000);
        let data;
        try {
          data = await (await api("/api/meetings/" + e.id + "/meeting-note", {
            method:"PUT", keepalive:true, signal:abort.signal, headers:{"Content-Type":"application/json"},
            body:JSON.stringify({text,revision:e.revision})
          })).json();
        } finally { clearTimeout(timeout); }
        if (e !== editor || e.generation !== epoch || e.id !== speechId) return false;
        e.saved = text;
        e.revision = data.note_revision || 0;
        reload.hidden = true;
        adoptMarks(data);
        if (currentSpeech) renderMinutes(currentSpeech.minutes, {auto_minutes:capture?.meeting.auto_minutes});
      }
      return e === editor && input.value === e.saved;
    } catch (err) {
      if (e !== editor) return false;
      reload.hidden = err.status !== 409;
      status(err.status === 409 ? "另一分頁已更新。請先複製草稿，再載入已儲存版本。" : "儲存失敗，請重試。", true);
      return false;
    }
  }
  function changed() {
    clearTimeout(timer);
    if (!editor) return;
    if (!reload.hidden) return;
    if (!dirty()) return status("已儲存");
    status("編輯中…");
    if (!composing) timer = setTimeout(flush, 800);
  }
  input.oncompositionstart = () => { composing = true; clearTimeout(timer); };
  input.oncompositionend = () => { composing = false; changed(); };
  input.oninput = changed;
  input.onblur = () => { if (reload.hidden) void flush(); };
  save.onclick = flush;
  reload.onclick = async () => {
    const e = editor, draft = input.value;
    if (!e || !confirm("載入已儲存版本會取代目前草稿。確定已保留需要的內容？")) return;
    try {
      const data = await (await api(speechPath(e.id))).json();
      if (e !== editor || draft !== input.value || e.writing) return;
      adoptMarks(data.marks);
      editor = null;
      sync(markData);
      if (currentSpeech) renderMinutes(currentSpeech.minutes);
    } catch {
      if (e === editor) status("讀取失敗，草稿仍保留。", true);
    }
  };
  function fitKeyboard() {
    const view = window.visualViewport;
    if (!view || !panel.open || !matchMedia("(max-width:1079px)").matches) return;
    panel.style.setProperty("--note-bottom", (innerHeight-view.height-view.offsetTop+8)+"px");
    panel.style.setProperty("--note-height", Math.max(110,view.height-24)+"px");
  }
  window.visualViewport?.addEventListener("resize",fitKeyboard);
  window.visualViewport?.addEventListener("scroll",fitKeyboard);
  panel.ontoggle = () => {
    fitKeyboard();
    if (panel.open && !panel.hidden) input.focus({preventScroll:true});
    else if (reload.hidden) void flush();
  };
  panel.addEventListener("keydown", event => {
    if (event.key === "Escape" && !event.isComposing) {
      panel.open = false;
      panel.querySelector("summary").focus({preventScroll:true});
    }
  });
  window.addEventListener("beforeunload", event => {
    if (dirty()) { event.preventDefault(); event.returnValue = true; }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && reload.hidden) void flush();
  });
  new IntersectionObserver(([entry]) => {
    panel.classList.toggle("in-view", entry.isIntersecting);
  }).observe($("speechPanel"));
  new MutationObserver(() => {
    if (compactPeople.matches && peopleOpen && !rail.hidden) panel.open = false;
  }).observe(rail,{attributes:true,attributeFilter:["class","hidden"]});
  return {sync, reset, flush, dirty};
})();
