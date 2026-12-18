"use strict";
const $ = id => document.getElementById(id);
let recorder = null, draining = false, drainTask = null, started = 0, timer = null;

let dbPromise, accountOwner="", accountUsername="";
function openRecordingQueue(owner) {
  return new Promise((resolve,reject) => { const r=indexedDB.open(owner==="shengxu" ? "shengxu" : "shengxu-"+owner,1); r.onupgradeneeded=()=>{r.result.createObjectStore("parts",{keyPath:"key"});r.result.createObjectStore("sessions",{keyPath:"id"})};r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error) });
}
async function dbop(store, mode, operation, queue=dbPromise) { const db=await queue; return new Promise((resolve,reject)=>{const tx=db.transaction(store,mode);let result;try{const r=operation(tx.objectStore(store));r.onsuccess=()=>result=r.result;r.onerror=()=>reject(r.error)}catch(e){reject(e)}tx.oncomplete=()=>resolve(result);tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error)}) }
const put=(s,v,queue)=>dbop(s,"readwrite",o=>o.put(v),queue); const all=(s,q)=>dbop(s,"readonly",o=>o.getAll(),q); const del=(s,k,q)=>dbop(s,"readwrite",o=>o.delete(k),q);
let signedIn = false, remembered = false, persistent = false, expiryTimer, epoch = 0;
let lastCheck = 0, signingIn = false;
let tabKey = "";
const deviceOption = location.protocol === "https:" ||
  (window.isSecureContext && location.hostname === "localhost");
const notices = typeof BroadcastChannel === "function" ? new BroadcastChannel("sx-access") : null;
try {
  sessionStorage.removeItem("sx-token"); // Retire the old password-based session.
  tabKey = sessionStorage.getItem("sx-tab") || "";
} catch { /* With storage blocked the tab still works until reload. */ }
if (!deviceOption) {
  $("remember").disabled = true;
  $("rememberHint").textContent = "請透過 HTTPS 開啟聲緒，才能記住此裝置。";
}

const BLOCK = 4 * 1024 * 1024;
const MAX_FILE = 1024 ** 3;
let selected = null;
let sending = null;
let starting = false;
let listVersion = 0;
let listTimer;

function busy() {
  return !!(timer || starting || sending || simulationRun);
}

function resetDriveLabel() {
  $("driveLabel").value = "";
  $("driveNaming").open = false;
}
function previewDriveName() {
  const label = $("driveLabel").value.normalize("NFC").replace(/[\\/:*?"<>|_\p{Cc}\p{Cf}]+/gu, " ")
    .replace(/\s+/g," ").replace(/^[ .-]+|[ .-]+$/g,"");
  const fileMode = !$("filePanel").hidden;
  const ext = fileMode && selected ? selected.file.name.split(".").pop().toLowerCase() : "m4a";
  const parts = ["2026-12-17","09-30",label,fileMode ? "上傳錄音" : "即時錄音","A3F621"];
  $("backupExample").textContent = "檔名範例　" + parts.filter(Boolean).join("_") + "." + ext;
}
function namingControls() {
  $("driveNaming").hidden = !signedIn || !$("simPanel").hidden;
  $("driveLabel").disabled = $("useTopic").disabled = busy() || signingIn;
  if (!$("driveNaming").hidden) previewDriveName();
}
$("driveLabel").oninput = previewDriveName;
$("useTopic").onclick = () => {
  const topic = $("preTopic").value.trim();
  if (!topic) {
    $("prePlan").open = true;
    $("preTopic").focus();
    return;
  }
  $("driveLabel").value = Array.from(topic).slice(0,32).join("");
  previewDriveName();
  $("driveLabel").focus();
};
function nameHeader() {
  const label = $("driveLabel").value.trim();
  return label ? {"X-ShengXu-Drive-Label":encodeURIComponent(label)} : {};
}

function updateModes() {
  namingControls();
  $("simMode").disabled = $("libraryMode").disabled = busy();
  syncResult();
  $("liveMode").disabled = !!sending || !!simulationRun || starting;
  $("fileMode").disabled = starting || !!timer || !!simulationRun;
  updateSimControls();
  const blocked = !signedIn || signingIn || busy();
  $("pickFile").disabled = blocked;
  $("removeFile").disabled = !!sending;
  $("uploadFile").disabled = blocked || !selected;
  if (!signedIn && !selected) fileMessage("請先登入，再選擇錄音檔。");
  else if (signedIn && !selected && !sending && !$("fileStatus").className) fileMessage("");
}

// Only recordings started in this tab belong to the live and simulation views.
// Opening a saved recording never replaces either of those selections.
const workspaceMeetings = {live:null, sim:null, library:null};
let workspaceMode = "live", workspaceRevision = 0;

function syncResult() {
  const selectedMeeting = workspaceMeetings[workspaceMode];
  const visible = !!selectedMeeting && selectedMeeting.id === speechId;
  const detail = workspaceMode === "library" && visible;
  $("meetingResult").hidden = !visible;
  $("library").hidden = workspaceMode !== "library" || detail;
  $("libraryDetail").hidden = !detail;
  $("recordingTitle").textContent = detail ? $("speechTitle").textContent : "";

  // Keep live terminology changes available in setup, away from the transcript.
  const editingLive = visible && !!currentSpeech &&
    ((workspaceMode === "live" && !!timer) ||
     (workspaceMode === "sim" && simulationRun?.meeting?.id === speechId));
  const editor = $("currentPlan");
  const parent = editingLive ? $("setupColumn") : $("libraryPanel");
  if (editor.parentElement !== parent) {
    editor.open = false;
    if (editingLive) $("prePlan").after(editor);
    else parent.append(editor);
  }
  $("prePlan").hidden = editingLive;
  editor.hidden = !editingLive && !(detail && currentSpeech);
}

function displayMode(mode) {
  workspaceMode = mode;
  for (const name of ["live","file","sim","library"]) {
    $(name+"Mode").setAttribute("aria-pressed", String(name === mode));
    $(name+"Panel").hidden = name !== mode;
  }
  $("setupColumn").hidden = mode === "library";
  $("sharedStatus").hidden = true;
  syncResult();
}

async function switchMode(mode) {
  if (busy() || !signedIn) return false;
  const change = ++workspaceRevision;
  if (meetingNote.dirty() && !await meetingNote.flush()) {
    if (change === workspaceRevision) message("請先儲存會議筆記，再切換頁籤。");
    return false;
  }
  if (change !== workspaceRevision || busy() || !signedIn) return false;
  stopTurnAudio(false);
  if (mode !== "file") $("preview").pause();
  if (mode !== workspaceMode && mode !== "library" && workspaceMode !== "library") resetDriveLabel();
  workspaceMeetings.library = null;
  displayMode(mode);
  namingControls();
  updateSoundOption();
  if (mode === "library") {
    // Rebuild actions that were disabled when the last list arrived during recording.
    library.redraw();
  } else if (mode === "sim") updateSimControls();
  const target = workspaceMeetings[mode];
  if (target) $("speechPanel").after($("notesPanel"));
  if (target && (target.id !== speechId || !speechVersion)) void watchSpeech(target, false);
  return true;
}
for (const mode of ["live","file","sim","library"]) {
  $(mode+"Mode").onclick = () => switchMode(mode);
}
$("allRecordings").onclick = async () => {
  if (await switchMode("library")) library.jump("libraryTitle");
};

function fileMessage(text, kind = "") {
  $("fileStatus").textContent = text;
  $("fileStatus").className = kind;
}

function clearFile() {
  const preview = $("preview");
  preview.pause();
  preview.removeAttribute("src");
  preview.load();
  if (selected) {
    URL.revokeObjectURL(selected.url);
    resetDriveLabel();
  }
  selected = null;
  $("audioFile").value = "";
  $("fileName").textContent = $("fileSize").textContent = "";
  $("chosen").hidden = $("previewHint").hidden = $("fileProgress").hidden = true;
  $("fileProgress").value = 0;
  $("pickFile").hidden = $("formats").hidden = false;
  $("uploadFile").textContent = "開始上傳";
  fileMessage("");
  updateModes();
}

function fileSize(bytes) {
  return bytes < 1024 * 1024 ? Math.ceil(bytes / 1024) + " KB" : (bytes / 1024 ** 2).toFixed(1) + " MB";
}

function newKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
}

function selectRecording(files) {
  if (!signedIn || busy() || $("filePanel").hidden || !files.length) return;
  const file = files[0];
  const count = files.length;
  clearFile();
  if (count !== 1) return fileMessage("一次請選擇一份錄音。", "error");
  if (!/\.(m4a|mp3|wav|aac|flac|ogg|opus|webm)$/i.test(file.name)) {
    return fileMessage("不支援此副檔名，請選擇上方列出的錄音格式。", "error");
  }
  if (!file.size || file.size > MAX_FILE) {
    return fileMessage(file.size ? "單檔上限 1 GB，請選擇較小的錄音。" : "這是空白檔案，請重新選擇。", "error");
  }
  selected = {file, url:URL.createObjectURL(file), key:newKey(), offset:0};
  $("fileName").textContent = file.name;
  $("fileSize").textContent = fileSize(file.size);
  $("chosen").hidden = false;
  $("pickFile").hidden = $("formats").hidden = true;
  $("preview").src = selected.url;
  fileMessage("已選擇檔案，可先試聽。");
  updateModes();
}

$("preview").onerror = () => {
  if (selected) $("previewHint").hidden = false;
};
$("pickFile").onclick = () => $("audioFile").click();
$("audioFile").onchange = event => selectRecording(event.target.files);
$("removeFile").onclick = clearFile;
$("pickFile").ondragover = event => {
  event.preventDefault();
  if (!$("pickFile").disabled) $("pickFile").classList.add("drag");
};
$("pickFile").ondragleave = () => $("pickFile").classList.remove("drag");
$("pickFile").ondrop = event => {
  event.preventDefault();
  $("pickFile").classList.remove("drag");
  if (!$("pickFile").disabled) selectRecording(event.dataTransfer.files);
};

$("uploadFile").onclick = async () => {
  if (!signedIn || signingIn || busy() || !selected) return;
  const plan = preflightPlan();
  if (plan === false) return;
  const job = selected;
  const {file, key} = job;
  const controller = new AbortController();
  sending = controller;
  controls();
  $("preview").pause();
  $("fileProgress").hidden = false;
  $("uploadFile").textContent = "上傳中…";
  try {
    while (job.offset < file.size) {
      const end = Math.min(file.size, job.offset + BLOCK);
      const pct = Math.floor(100 * job.offset / file.size);
      fileMessage("已上傳 " + pct + "%，請保持頁面開啟。" + (end === file.size ? "傳完後將檢查音檔。" : ""));
      const path = `/api/uploads/${key}?offset=${job.offset}&size=${file.size}`;
      const r = await api(path, {
        method:"PUT", signal:controller.signal,
        headers:{...(end === file.size ? nameHeader() : {}), "X-ShengXu-Filename":encodeURIComponent(file.name), "Content-Type":"application/octet-stream"},
        body:file.slice(job.offset, end)
      });
      const result = await r.json();
      if (controller !== sending) return;
      if (result.id !== key || !Number.isInteger(result.received) || result.received < end ||
          result.received > file.size || result.complete !== (result.received === file.size)) {
        throw Error("未能確認進度，請重試。");
      }
      job.offset = result.received;
      $("fileProgress").value = Math.floor(100 * job.offset / file.size);
    }
    clearFile();
    try {
      if (plan) await putPlan(key,plan,0);
      resetPrePlan();
      fileMessage("上傳完成，已加入錄音清單。可在清單查看備份狀態。", "success");
    } catch { fileMessage("音檔已上傳，會議資料未儲存。請從錄音清單開啟該場錄音補填。","error"); }
    try { await refresh(); }
    catch { if (controller === sending) fileMessage("上傳完成。清單更新失敗，請按「重新整理」。", "success"); }
  } catch (error) {
    if (controller !== sending) return;
    if (error.status===507) {
      void refreshStorage();
      $("uploadFile").textContent = "重試上傳";
      fileMessage(error.message,"error");
    } else if ([400, 409, 413, 415, 422].includes(error.status)) {
      clearFile();
      fileMessage(error.message + "。請重新選擇檔案。", "error");
    } else {
      if (error.status === 410) {
        job.offset = 0;
        $("fileProgress").value = 0;
      }
      $("uploadFile").textContent = "重試上傳";
      fileMessage((error instanceof TypeError ? "網路或檔案讀取中斷。" : error.message + "。") +
        "請保留此分頁，確認連線後重試。", "error");
    }
  } finally {
    if (controller === sending) {
      sending = null;
      controls();
    }
  }
};

function saveTab(key) {
  tabKey = key || "";
  try {
    if (tabKey) sessionStorage.setItem("sx-tab", tabKey);
    else sessionStorage.removeItem("sx-tab");
  } catch { /* Keep the temporary key in memory only. */ }
}

function controls() {
  const blocked = busy();
  updateModes();
  updateLiveControls(blocked);
  $("preFields").querySelectorAll("input,textarea,button").forEach(el=>el.disabled=blocked || !signedIn);
  $("retrySettings").disabled = !signedIn || blocked || signingIn;
  updateSoundOption();
  $("logout").disabled = blocked || signingIn;
  $("keep").disabled = blocked || signingIn;
  $("start").disabled = !signedIn || blocked || signingIn || !recordingReady();
  $("driveConnect").disabled = !signedIn || blocked || signingIn;
  for (const id of ["driveRefresh", "refresh", "retry"]) $(id).disabled = !signedIn;
}

function resetLogin(text = "") {
  epoch++;
  listVersion++;
  clearTimeout(listTimer);
  soundReady=false;
  clearSimulation();
  resetPrePlan();
  closeStopRecording();
  withRecordingProtection("stop");
  withRecordingQuality("stop");
  stopStreaming();
  pendingMarks.clear();
  resetSpeech();
  sending?.abort();
  sending = null;
  clearFile();
  $("sharedStatus").hidden = true;
  $("sharedStatus").textContent = "";
  signedIn = remembered = persistent = false;
  accountOwner=accountUsername="";
  resetAccounts();
  resetDriveLabel();
  $("username").value="";
  clearTimeout(expiryTimer);
  saveTab("");
  $("signIn").hidden = false;
  $("signedIn").hidden = true;
  $("backup").hidden = true;
  $("upgrade").hidden = true;
  $("upgrade").open = false;
  $("confirmToken").value = "";
  $("token").value = "";
  $("remember").checked = false;
  $("sessionMessage").textContent = text;
  $("signedIn").open = false;
  $("driveConnect").textContent = "連接 Google Drive";
  $("driveStatus").textContent = "";
  $("driveOptions").open = false;
  workspaceRevision++;
  workspaceMeetings.live = workspaceMeetings.sim = workspaceMeetings.library = null;
  displayMode("live");
  library.clear();
  $("meetings").textContent = "登入後顯示紀錄";
  resetReplacement();
  portal.firstPage();
  controls();
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  headers.set("X-ShengXu-Session", tabKey || "device");
  if (accountOwner) headers.set("X-ShengXu-Owner",accountOwner);
  const current = epoch;
  const r = await fetch(path, {...options, headers, credentials:"same-origin", cache:"no-store"});
  if (epoch !== current) throw Error("登入狀態已變更");
  if (!r.ok) {
    const info = await r.json().catch(() => ({}));
    if (r.status === 401 && !["/api/session","/api/login"].includes(path.split("?")[0])) {
      resetLogin("連線已過期，請重新登入。");
    }
    const error = Error(typeof info.detail === "string" ? info.detail : "請稍後再試（" + r.status + "）");
    error.status = r.status;
    throw error;
  }
  return r;
}

function watchExpiry(expires) {
  clearTimeout(expiryTimer);
  if (persistent) return;
  const remaining = expires * 1000 - Date.now();
  if (remaining <= 0) return resetLogin("連線已過期，請重新登入。");
  // Browser timers cannot represent a full 30 days.
  expiryTimer = setTimeout(() => watchExpiry(expires), Math.min(remaining, 86400000));
}

async function enter(session) {
  if (signedIn && accountOwner!==session.owner) {
    resetLogin("其他分頁已切換帳號，請重新登入。");
    return;
  }
  if (!session.owner || !session.username) throw Error("登入資料不完整，請重新整理。");
  if (accountOwner!==session.owner) dbPromise=openRecordingQueue(session.owner);
  accountOwner=session.owner;
  accountUsername=session.username;
  signedIn = true;
  remembered = session.remembered;
  persistent = session.persistent === true;
  lastCheck = Date.now();
  $("token").value = "";
  $("confirmToken").value = "";
  $("signIn").hidden = true;
  $("signedIn").hidden = false;
  $("upgrade").open = false;
  $("upgrade").hidden = persistent || !deviceOption;
  const admin=accountOwner==="shengxu";
  $("backup").hidden = !admin;
  $("personalBackup").hidden = admin;
  $("register").hidden=true;
  $("register").reset();
  $("accountName").textContent=accountUsername;
  portal.workspace();
  if (admin) void loadAccounts();
  $("sessionMessage").textContent = "";
  $("logout").textContent = remembered ? "登出並忘記此裝置" : "登出";
  controls();
  watchExpiry(session.expires);
  if (!signedIn) return;
  const settings = speechSettings();
  try { await drain(); } catch { message("暫存片段讀取失敗，請確認瀏覽器允許網站儲存資料。"); }
  await settings;
  if (signedIn) await refresh().catch(e => message("無法讀取錄音清單：" + e.message));
}

async function restore() {
  if (signingIn || busy()) return;
  $("connect").disabled = true;
  try {
    let status = await (await api("/api/session")).json();
    if (!status.connected && tabKey) {
      saveTab("");
      status = await (await api("/api/session")).json();
    }
    if (status.connected) await enter(status);
    else resetLogin();
  } catch {
    if (!signedIn) { $("signIn").hidden = false; portal.firstPage(); }
    $("sessionMessage").textContent = "無法檢查連線，請確認網路後重新整理。";
  } finally { $("connect").disabled = false; }
}

function resetReplacement() {
  $("replacePassword").hidden = true;
  $("replacement").value = $("repeatReplacement").value = "";
  $("connect").textContent = "登入";
}

function checkNewPassword(field, repeat, temporary) {
  let message;
  if ((field.value.match(/[0-9]/g) || []).length < 6 || field.value.length > 256) {
    message = "密碼至少須含 6 個數字（0–9），可加英文字母或符號，最多 256 個字元。";
  } else if (field.value === temporary) {
    message = "新密碼不可與暫時密碼相同。";
  } else if (field.value !== repeat.value) {
    message = "兩次輸入的密碼不同。";
    field = repeat;
  } else {
    return true;
  }
  $("sessionMessage").textContent = message;
  field.focus();
  return false;
}

$("username").oninput = resetReplacement;
async function signIn(event) {
  event.preventDefault();
  const upgrade = event.currentTarget === $("keepSignedIn");
  if ($("connect").disabled || signingIn || busy() || signedIn !== upgrade) return;
  const input = upgrade ? $("confirmToken") : $("token");
  const changing = !upgrade && !$("replacePassword").hidden;
  if (changing && !checkNewPassword($("replacement"), $("repeatReplacement"), input.value)) return;
  const keep = deviceOption && (upgrade || $("remember").checked);
  signingIn = true;
  $("connect").disabled = true;
  controls();
  $("sessionMessage").textContent = "正在登入…";
  try {
    const username=upgrade ? accountUsername : $("username").value.trim();
    const result = await (await api("/api/login?persistent=" + keep, {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({username,password:input.value,newPassword:changing ? $("replacement").value : undefined})
    })).json();
    if (result.changeRequired) {
      $("replacePassword").hidden = false;
      $("connect").textContent = "設定新密碼並登入";
      $("sessionMessage").textContent = "";
      $("replacement").focus();
      return;
    }
    input.value = "";
    resetReplacement();
    saveTab(result.tab);
    if (keep) {
      const status = await (await api("/api/session")).json();
      if (!status.connected || !status.persistent || status.owner!==result.owner) {
        resetLogin("瀏覽器未接受登入 Cookie。請允許 Cookie，或取消勾選後再登入。");
        return;
      }
      notices?.postMessage({login:result.owner});
    }
    await enter(result);
  } catch (e) {
    input.value = "";
    resetReplacement();
    $("sessionMessage").textContent = (upgrade ? "未變更登入方式，" : "登入失敗，") + e.message;
  }
  finally {
    signingIn = false;
    $("connect").disabled = false;
    controls();
  }
}
$("signIn").onsubmit = signIn;
$("keepSignedIn").onsubmit = signIn;
$("upgrade").ontoggle = () => {
  if (!$("upgrade").open) $("confirmToken").value = "";
};

$("logout").onclick = async () => {
  $("logout").disabled = true;
  try {
    if (meetingNote.dirty() && !await meetingNote.flush() &&
        !confirm("會議筆記尚未儲存。仍要登出並捨棄未儲存的內容嗎？")) {
      controls();
      return;
    }
    await api("/api/session", {method:"DELETE"});
    if (remembered) notices?.postMessage("forgot");
    resetLogin("已登出。");
  } catch {
    $("sessionMessage").textContent = "登出尚未完成，請確認網路後重試。";
    controls();
  }
};
if (notices) notices.onmessage = event => {
  if (remembered && event.data === "forgot") resetLogin("此裝置已登出。");
  if (event.data?.login && signedIn && remembered && event.data.login!==accountOwner)
    resetLogin("其他分頁已切換帳號，請重新登入。");
};
window.addEventListener("pageshow", event => {
  if (event.persisted && !timer) void restore();
});
// Refresh a returning browser's cookie without prompting for Google consent.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && persistent && !timer &&
      Date.now() - lastCheck > 86400000) void restore();
});
function message(t) {
  if ($("livePanel").hidden) {
    $("sharedStatus").textContent = t;
    $("sharedStatus").hidden = false;
  } else $("state").textContent = t;
}
function clock(){const n=Math.floor((Date.now()-started)/1000);$("timer").textContent=String(Math.floor(n/60)).padStart(2,"0")+":"+String(n%60).padStart(2,"0")}
async function drain() {
  if (!signedIn) return;
  const generation=epoch;
  if (draining) {
    await drainTask;
    if (generation===epoch) return drain();
    return;
  }
  const queue=dbPromise;
  const failed=new Set();
  let changed=false, completed=0, done, error="";
  draining=true;
  drainTask=new Promise(resolve=>{done=resolve});
  try {
    const parts=await all("parts",queue);
    for (const part of parts.sort((a,b)=>a.index-b.index)) {
      if (generation!==epoch) return;
      if (failed.has(part.id)) continue;
      try {
        await api('/api/meetings/'+part.id+'/parts/'+part.index+'?last='+!!part.last,
          {method:"PUT",body:part.blob});
        await del("parts",part.key,queue);
        changed=true;
      } catch (err) {
        if (generation!==epoch) return;
        failed.add(part.id);
        if (err.status===507) void refreshStorage();
        error="片段暫存在這台裝置，請勿清除網站資料。"+err.message;
        // Skip only this meeting unless the connection itself is unavailable.
        if (err instanceof TypeError) return;
      }
    }
    const sessions=await all("sessions",queue);
    const waiting=new Set((await all("parts",queue)).map(p=>p.id));
    for (const session of sessions) {
      if (generation!==epoch) return;
      if (!session.finished || failed.has(session.id) || waiting.has(session.id)) continue;
      try {
        await api('/api/meetings/'+session.id+'/finish',{
          method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({expected:session.expected,mime:session.mime})
        });
        await del("sessions",session.id,queue);
        changed=true;
        completed++;
      } catch (err) {
        failed.add(session.id);
        error="等待完成合併。"+err.message;
      }
    }
  } finally {
    draining=false;
    done();
    if (signedIn && generation===epoch) {
      if (error) message(error+" 恢復後按「重試待上傳片段」。");
      else if (completed) message("錄音上傳與合併完成。");
      if (changed) void refresh().catch(()=>{});
    }
  }
}

function warnWhileRecording(event) {
  event.preventDefault();
  event.returnValue="";
}

function withRecordingQuality(method,...args) {
  try {if(typeof recordingQuality!=="undefined") return recordingQuality[method](...args);} catch {}
}

function withRecordingProtection(method,...args) {
  try {if(typeof recordingProtection!=="undefined") return recordingProtection[method](...args);} catch {}
}

$("start").onclick = async () => {
  if (!signedIn || signingIn || busy() || $("livePanel").hidden || !recordingReady()) return;
  const plan = preflightPlan();
  if (plan === false) return;
  const local=localRecording(), summarize=!local || $("liveSummary").checked;
  const match=!local && soundRequested();
  const notices = [
    local ? "錄音會保存在聲緒，音訊分段交由地端 Mac 同步辨識文字與講者，並以本場聲音特徵維持講者編號；結束後傳送完整音檔校正全稿。" +
      (summarize ? "逐字稿、會議資料與標記也會交由地端 Ollama 整理摘要。" : "") :
      "音訊會送至 Deepgram 即時轉錄，會後再轉錄整場。有本場術語時會一併傳送篩選後的詞，術語提示另計費。逐字稿、會議筆記、標記、校正、備註及已填的主題、議程、上次紀錄、文件文字與術語會送至 Google Gemini 整理摘要。兩項服務都會使用額度。"
  ];
  if (match) notices.push(soundNotice, "聲音比對會暫存最近 3 分鐘的音訊。");
  notices.push("請確認已取得與會者同意，且內容不含病人資料、個資或機密。開始智慧錄音？");
  if (!confirm(notices.join("\n\n"))) return;
  starting = true;
  const generation = epoch;
  controls();
  let stream;
  const audio = openAudio();
  try{if(local && !await ensureLocalWarm())throw Error("地端模型暖機未完成，請稍後重試");if(!window.isSecureContext)throw Error("麥克風需要 HTTPS 安全連線");if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder)throw Error("瀏覽器不支援錄音");stream=await navigator.mediaDevices.getUserMedia({audio:true});
  if (meetingNote.dirty() && !await meetingNote.flush()) throw Error("請先儲存上一場會議的筆記。");
  if (generation !== epoch) throw Error("登入狀態已變更");
  const m = await (await api(`/api/meetings?transcribe=true&summarize=${summarize}&stream=${!!audio}&match=${match && !!audio}&provider=${local ? "local" : "cloud"}${local ? "&asr_model="+encodeURIComponent(selectedLocalAsr("liveAsr")) : ""}`, {method:"POST",headers:{...nameHeader(),"Content-Type":"application/json"},body:JSON.stringify(plan)})).json();
  resetPrePlan();
  resetDriveLabel();

  const recordingQueue=dbPromise;
  const id=m.id;
  const current=new MediaRecorder(stream);
  recorder=current;
  let sequence=0, writes=Promise.resolve(), saveError=null;
  await put("sessions",{id,finished:false,mime:current.mimeType},recordingQueue);
  if (generation!==epoch) throw Error("登入狀態已變更");
  current.ondataavailable=e=>{
    if (!e.data.size) return;
    const index=sequence++, last=current.state==="inactive";
    writes=writes.then(async()=>{
      await put("parts",{key:id+":"+index,id,index,last,blob:e.data},recordingQueue);
      if (generation===epoch) void drain().catch(()=>message("暫存片段讀取失敗，請保留此頁並重試。"));
    }).catch(err=>{
      saveError=err;
      message("儲存失敗，請勿關閉頁面。"+err.message);
    });
  };
  current.onerror=e=>message("錄音發生錯誤，請檢查麥克風。"+(e.error?.message||"未知原因"));
  current.onstop=async()=>{
    closeStopRecording();
    withRecordingProtection("stop");
    withRecordingQuality("stop");
    stopStreaming();
    stream.getTracks().forEach(t=>t.stop());
    clearInterval(timer);
    try {
      if (speechId === id && meetingNote.dirty()) await meetingNote.flush();
      await writes;
      if (saveError) throw saveError;
      if (!sequence) throw Error("沒有收到音訊片段");
      await put("sessions",{id,finished:true,expected:sequence,mime:current.mimeType},recordingQueue);
      if (generation===epoch) await drain();
      if (generation===epoch) await refresh();
    } catch(e) {
      message("錄音尚未完成，請保留本頁並檢查。"+e.message);
    } finally {
      window.removeEventListener("beforeunload",warnWhileRecording);
      timer=null;
      controls();
      $("stop").disabled=true;
      $("badge").textContent="已停止";
    }
  };
  current.start(300000);
  window.addEventListener("beforeunload",warnWhileRecording);
  started=Date.now();
  clock();
  timer=setInterval(clock,1000);
  controls();
  $("badge").textContent="錄音中";
  $("start").disabled=true;
  $("stop").disabled=false;
  message("錄音中，請保持頁面開啟。約每 5 分鐘保存片段。");
  void watchSpeech(m, false, "live");
  void startStreaming(m, stream, audio);
  withRecordingQuality("start",stream,audio);
  withRecordingProtection("start",current,stream,()=>checkLiveRecording(m.id,stream,current));
  } catch(e){withRecordingProtection("stop");withRecordingQuality("stop");if (audio) void audio.close();stream?.getTracks().forEach(t=>t.stop());message("無法開始："+e.message)}
  finally {starting = false; controls();}
};
let stopRequest=null;
function closeStopRecording() {
  stopRequest=null;
  const dialog=$("stopRecordingDialog");
  if (!dialog.hasAttribute("open")) return;
  if (typeof dialog.close==="function") dialog.close();
  else dialog.removeAttribute("open");
}
$("stop").onclick=event=>{
  event?.preventDefault();
  const current=recorder;
  if (!current || current.state==="inactive") return;
  stopRequest=current;
  const dialog=$("stopRecordingDialog");
  if (dialog.hasAttribute("open")) return;
  // A page dialog leaves PCM delivery and uploads running while the user decides.
  if (typeof dialog.showModal==="function") dialog.showModal();
  else {dialog.setAttribute("open","");$("keepRecording").focus();}
};
$("keepRecording").onclick=closeStopRecording;
$("stopRecordingDialog").addEventListener("cancel",()=>{stopRequest=null;});
$("stopRecordingDialog").addEventListener("close",()=>{stopRequest=null;});
$("confirmStopRecording").onclick=event=>{
  event?.preventDefault();
  const current=stopRequest;
  closeStopRecording();
  if (!current || recorder!==current || current.state==="inactive") return;
  $("stop").disabled=true;
  withRecordingProtection("stop");
  current.stop();
  message("正在儲存最後片段…");
};
$("retry").onclick=async()=>{await drain();if(signedIn)await refresh().catch(e=>message(e.message))};window.addEventListener("online",()=>drain());
function meetingRow(m) {
  const row = document.createElement("div");
  row.className = "item";
  row.dataset.id=m.id;
  const practice = m.source === "simulation";
  const imported = m.source === "upload" || practice;
  const badge = document.createElement("span");
  badge.className = imported ? "badge import" : "badge";
  badge.textContent = practice ? (m.model_provider === "local" ? "模擬 · 地端模型" : m.mode === "replay" ? "模擬 · 雲端版重播" : "模擬 · 雲端串流") : m.practice ? "練習音檔" : imported ? "上傳錄音檔" : "即時錄音";
  const title = document.createElement("strong");
  title.textContent = m.speech?.topic || (imported ? m.filename : "會議錄音");
  const info = document.createElement("div");
  const date = m.created_at ? new Date(m.created_at * 1000).toLocaleString("zh-TW") + " · " : "";
  const amount = imported ? fileSize(m.size) : Object.keys(m.parts).length + " 段";
  info.textContent = (imported && m.speech?.topic ? m.filename+" · " : "") + date + amount + " · " + (m.state === "complete" ? "已完成" : practice ? (m.state === "stopped" ? "提前結束" : "模擬中或未結束") : "錄音中或待補傳");
  const id = document.createElement("div");
  id.textContent = "會議編號 "+m.id;
  const meta=element("div","","recording-meta");
  const tools=element("div","","recording-tools");
  const extra=element("details","","recording-extra");
  extra.dataset.id=m.id;
  extra.append(element("summary","更多操作"),id);
  meta.append(badge,title,info);
  row.append(meta,tools);
  tools.append(extra);
  const canChoose = !busy() || simulationRun?.finished;
  if (!simulationRun || canChoose || simulationRun.meeting?.id === m.id) speechRow(m, meta, tools);
  if (practice && m.state === "simulating" && canChoose) {
    tools.prepend(smallButton("結束未完成的模擬",()=>closeInterrupted(m)));
  }
  if (m.state !== "complete") return row;
  if (canChoose) extra.append(smallButton("用此音檔模擬", () => chooseSaved(m.id)));
  if (practice) return row;
  const download = document.createElement("button");
  download.className = "small";
  download.textContent = "下載完整錄音";
  download.onclick = async () => {
    download.disabled = true;
    try {
      const blob = await (await api(`/api/meetings/${m.id}/audio`)).blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      const ext = m.mime.includes("mp4") ? ".m4a" : m.mime.includes("webm") ? ".webm" : ".audio";
      a.download = imported ? m.filename : "shengxu-" + m.id + ext;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (e) { message(e.message); }
    finally { download.disabled = false; }
  };
  extra.append(download);
  if (m.practice) {
    meta.append(element("div","練習音檔不自動備份。","hint"));
    return row;
  }
  if (!m.backup_allowed && m.drive?.status!=="uploaded") {
    meta.append(element("div","此錄音未納入雲端備份。","hint"));
    return row;
  }
  const dr = document.createElement("div");
  const status = {uploaded:"已上傳", uploading:"上傳中", failed:"上傳失敗", not_connected:"尚未連接", interrupted:"備份中斷，請重試"};
  dr.textContent = "雲端備份：" + (status[m.drive?.status] || (m.practice ? "練習音檔不自動備份" : "待處理"));
  dr.className="backup-line";
  if (["failed","not_connected","interrupted"].includes(m.drive?.status)) dr.classList.add("needs-attention");
  meta.append(dr);
  if (m.drive?.name) dr.append(" · "+m.drive.name);
  if (m.drive?.message) dr.append(" · "+m.drive.message);
  if (accountOwner==="shengxu" && m.drive?.url) {
    const link = document.createElement("a");
    link.href = m.drive.url;
    link.textContent = " 開啟 Drive";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    dr.append(link);
  } else if (m.drive?.status!=="uploaded") {
    const retry = document.createElement("button");
    retry.className = "small";
    retry.textContent = "上傳／重試 Drive";
    retry.onclick = async () => {
      retry.disabled = true;
      try {
        await api(`/api/meetings/${m.id}/drive-upload`, {method:"POST"});
        await refresh();
      } catch (e) { message(e.message); }
      finally { retry.disabled = false; }
    };
    dr.append(" ", retry);
  }
  return row;
}

async function refresh(rechecks = 5) {
  void refreshStorage();
  const version = ++listVersion;
  clearTimeout(listTimer);
  const list = await (await api("/api/meetings")).json();
  if (!signedIn || version !== listVersion) return;
  loadSimList(list);
  library.update(list);
  for (const mode of ["live","sim","library"]) {
    const previous = workspaceMeetings[mode];
    if (previous) workspaceMeetings[mode] = list.find(m => m.id === previous.id) || previous;
  }
  const shown = list.find(m => m.id === speechId);
  if (shown && speechVersion !== speechStamp(shown) && (!simulationRun || simulationRun.meeting?.id === shown.id)) void watchSpeech(shown, false);
  if ((shown?.stream && shown.state === "recording" && !isStreaming(shown.id) && Date.now()/1000 - shown.created_at < 28800) ||
      list.some(m => m.speech?.status === "working" || m.speech?.minutes?.status === "working") ||
      (rechecks > 0 && list.some(m => m.drive?.status === "uploading"))) {
    listTimer = setTimeout(() => {
      if (signedIn) refresh(rechecks - 1).catch(() => {});
    }, 5000);
  }
}
$("refresh").onclick=()=>refresh().catch(e=>message(e.message));


async function driveStatus() {
  if (!signedIn || accountOwner!=="shengxu" || !$("accountPanel").open) return;
  const version=epoch;
  $("driveStatus").textContent = "正在讀取備份狀態…";
  try {
    const r = await (await api("/api/drive/status")).json();
    if (version!==epoch || !signedIn) return;
    $("driveStatus").textContent = r.connected ? "已連接 " + r.account
      : (r.configured ? "尚未連接 Google Drive。" : "Google Drive 尚未完成系統設定。");
    $("driveConnect").textContent = r.connected ? "重新授權 Google Drive" : "連接 Google Drive";
  } catch {
    if (version===epoch && signedIn) $("driveStatus").textContent = "備份狀態讀取失敗，請稍後更新連線狀態。";
  }
}
$("driveRefresh").onclick = driveStatus;
$("driveConnect").onclick = async () => {
  if (!signedIn || accountOwner!=="shengxu" || !$("accountPanel").open || busy()) return;
  const version=epoch;
  try {
    const r = await (await api("/api/drive/connect", {method:"POST"})).json();
    if (version===epoch && signedIn && $("accountPanel").open) window.location.assign(r.url);
  } catch (e) {
    if (version===epoch && signedIn) $("driveStatus").textContent = "無法連接：" + e.message;
  }
};

let minutesReady = false;
let speechReady = false, speechId = "", speechVersion = "", currentSpeech = null, speechRequest = 0;
let localModelSettings = {configured:false,summary:false};

function localRecording() { return $("liveLocal").checked; }
const localWarmStates = new Map(), localWarmPromises = new Map();
function localWarmState(field) { return localWarmStates.get(selectedLocalAsr(field)); }
function isLocalWarming(field) { return localWarmPromises.has(selectedLocalAsr(field)); }
function ensureLocalWarm(field='liveAsr') {
  const ready=localAsrState(field), id=selectedLocalAsr(field);
  if (!signedIn || !ready.configured || ready.realtime===false) return Promise.resolve(false);
  if (localWarmPromises.has(id)) return localWarmPromises.get(id);
  const state=localWarmStates.get(id);
  if (state?.ready && Date.now()-state.at<60000) return Promise.resolve(true);
  const warming={ready:false};
  localWarmStates.set(id,warming);
  const pending=api('/api/local-models/warmup?asr_model='+encodeURIComponent(id),{method:'POST'}).then(()=>{
    warming.ready=true;
    warming.at=Date.now();
    return true;
  }).catch(()=>{
    warming.message='地端模型暖機未完成，請按重新讀取模型狀態重試。';
    return false;
  }).finally(()=>{
    if (localWarmPromises.get(id)===pending) localWarmPromises.delete(id);
    controls();
    if (typeof updateSimControls==='function') updateSimControls();
  });
  localWarmPromises.set(id,pending);
  return pending;
}
function recordingReady() {
  const ready=localAsrState("liveAsr");
  return localRecording() ? ready.configured && ready.realtime!==false && localWarmState("liveAsr")?.ready!==false && (!$("liveSummary").checked || ready.summary) : speechReady && minutesReady;
}
function updateLiveControls(blocked) {
  const local=localRecording();
  const ready=localAsrState("liveAsr");
  updateAsrSelect("liveAsr",local,blocked);
  $("liveCloud").disabled=$("liveLocal").disabled=!signedIn || blocked || signingIn;
  $("liveSummaryOption").hidden=!local;
  $("liveSummary").disabled=!signedIn || blocked || !localModelSettings.summary;
  $("smartSummary").textContent=local ? "新發言先出文字與暫定講者，持續說話時補完整句；停頓或換人後收段，會後校正全稿。" : "即時轉錄，約每 5 分鐘更新摘要，會後整理完整紀錄。";
  $("smartNotice").textContent=local ? "音訊交由地端模型處理。請保持 Mac 工作站及網路連線；顯示速度取決於模型與工作佇列。" :
    "請先取得與會者同意。轉錄與摘要會使用雲端額度，開啟備份後管理者可讀取音檔。";
  if (local) $("smartStatus").textContent=isLocalWarming("liveAsr") ? "正在暖機地端模型，完成後即可開始錄音…" : localWarmState("liveAsr")?.message || (ready.configured && ready.realtime===false ? (ready.message || "請先更新 Mac 工作站以啟用即時逐字稿。") : ready.message || "正在讀取地端模型狀態…");
  else {
    const missing=[!speechReady && "Deepgram 轉錄",!minutesReady && "Gemini 摘要"].filter(Boolean);
    $("smartStatus").textContent=missing.length ? "智慧錄音暫時無法開始，請聯絡管理者設定"+missing.join("及")+"。" : "";
  }
  $("retrySettings").hidden=!!recordingReady();
}
$("liveAsr").onchange=()=>{ if(localRecording()) void ensureLocalWarm(); controls(); };
$("liveCloud").onchange=$("liveLocal").onchange=()=>{ $("liveSummary").checked=false; if(localRecording()) void ensureLocalWarm(); controls(); };
$("liveSummary").onchange=controls;

function resetSpeech() {
  meetingNote.reset();
  clearPeople();
  speechRequest++;
  speechReady = minutesReady = false;
  localModelSettings = {configured:false,summary:false};
  localWarmStates.clear();
  localWarmPromises.clear();
  clearMinutes();
  resetMarks();
  resetVoicePanel();
  $("retrySettings").hidden = true;
  $("smartStatus").textContent = "";
  speechId = speechVersion = "";
  currentSpeech = null;
  $("speechPanel").hidden = true;
  for (const id of ["speechTitle","speechState","turns","nameFields","namesStatus"]) $(id).replaceChildren();
}

async function speechSettings() {
  const generation = epoch;
  speechReady = minutesReady = soundReady = false;
  localModelSettings = {configured:false,summary:false};
  $("retrySettings").hidden = true;
  $("smartStatus").textContent = "正在讀取智慧錄音設定…";
  controls();
  try {
    const settings = await (await api("/api/transcription")).json();
    if (generation !== epoch) return;
    speechReady = !!settings.configured;
    minutesReady = !!settings.gemini;
    soundReady=!!settings.voice_match;
    localModelSettings = settings.local || {configured:false,summary:false};
    refreshAsrSelectors();
    if (localRecording()) void ensureLocalWarm();
    if (typeof localSimulation==='function' && localSimulation()) void ensureLocalWarm('simAsr');
    const missing = [!speechReady && "Deepgram 轉錄", !minutesReady && "Gemini 摘要"].filter(Boolean);
    $("smartStatus").textContent = missing.length
      ? "智慧錄音暫時無法開始，請聯絡管理者設定" + missing.join("及") + "。" : "";
  } catch {
    if (generation === epoch) $("smartStatus").textContent = "無法讀取智慧錄音設定，請檢查網路後重試。";
  } finally {
    if (generation === epoch) {
      $("retrySettings").hidden = speechReady && minutesReady;
      controls();
    }
  }
}
$("retrySettings").onclick = () => {
  if (signedIn && !busy() && !$("retrySettings").hidden) void speechSettings();
};

const speechLabels = {idle:"等待音訊", working:"轉錄中…", preview:"會中暫稿", complete:"整場轉錄完成",
                      waiting:"等候可解碼的片段", failed:"轉錄失敗"};
const speechStamp = m => [m.id, m.state, m.speech?.status, m.speech?.updated, m.speech?.marks_version, m.speech?.minutes?.status, m.speech?.minutes?.updated].join("/");
const speechPath = id => "/api/meetings/" + id + "/transcription";

function speechRow(m, row, tools) {
  const state = m.speech?.status || "idle";
  const finished = m.state === "complete";
  if (!finished && !m.auto_transcribe && m.source !== "simulation") return;
  const status = document.createElement("div");
  if (m.state === "stopped") status.textContent = "僅保留已播進度與標記";
  else if (state !== "idle" || m.auto_transcribe) {
    status.textContent = finished && ["idle","preview","waiting"].includes(state)
      ? "整場轉錄尚未完成" : speechLabels[state];
    if (m.speech?.message && state !== "working") status.textContent += " · " + m.speech.message;
  }
  const notesStatus = m.speech?.minutes?.status;
  if (notesStatus === "working") status.textContent += " · 紀錄整理中";
  if (notesStatus === "complete") status.textContent += finished && state === "complete" ? " · 會議紀錄已完成" : " · 暫定摘要已更新";
  if (notesStatus === "failed") status.textContent += " · 紀錄待重試";
  status.className=state==="failed" || notesStatus==="failed" ? "needs-attention" : "transcript-status";
  row.append(status);
  if (finished || m.speech?.has_text || m.speech?.marks_version || state === "complete" || state === "working") {
    const view = document.createElement("button");
    view.className = "recording-open";
    view.textContent = !m.speech?.has_text && !["complete","working"].includes(state) ? "查看會議資料與標記" :
      notesStatus && notesStatus !== "idle" ? (state === "complete" ? "查看會議紀錄與逐字稿" : "查看暫定摘要與逐字稿") :
      (minutesReady && m.speech?.has_text && state === "complete" ? "查看逐字稿／產生會議紀錄" : "查看逐字稿");
    view.onclick = () => watchSpeech(m, true, "library");
    tools.insertBefore(view,tools.lastChild);
  }
  const local = m.model_provider === "local";
  if (!finished || m.mode === "local" || !(local ? localModelSettings.configured : speechReady) || ["working","complete"].includes(state)) return;
  function offer(summarize) {
    const start = document.createElement("button");
    start.textContent = (state === "failed" ? "重試" : "") + (summarize ? "轉錄並產生會議紀錄" : "轉錄整場錄音");
    if (!summarize) start.className = "small";
    start.onclick = async () => {
      const change = workspaceRevision, generation = epoch;
      const purpose = local ? "完整音訊交給 Mac 地端模型校正" + (summarize ? "，再交由地端 Ollama 整理摘要" : "") :
        "完整音訊和篩選後的本場術語送 Deepgram 轉錄" +
        (summarize ? "，再把逐字稿、會議筆記、會前資料、文件文字、術語及已對應的標記、校正、備註送 Google Gemini 摘要" : "");
      if (!confirm("確認與會者同意將" + purpose + "？" + (local ? "" : "會使用額度，術語提示另計費。") + "請勿傳送病人資料或機密內容。")) return;
      start.disabled = true;
      try {
        if (meetingNote.dirty() && !await meetingNote.flush()) throw Error("請先儲存會議筆記。");
        const speech = await (await api(speechPath(m.id) + "?summarize=" + summarize, {method:"POST"})).json();
        if (!signedIn || generation !== epoch) return;
        if (change === workspaceRevision && !workspaceMeetings.library) await watchSpeech({...m, speech}, true, "library");
        await refresh();
      } catch (err) { status.textContent = err.message; }
      finally { start.disabled = false; }
    };
    tools.insertBefore(start,tools.lastChild);
  }
  if (local ? localModelSettings.summary : minutesReady) offer(true);
  offer(false);
}

async function watchSpeech(m, scroll, source = null) {
  if (source && source !== workspaceMode) return;
  const change = workspaceRevision;
  if (simulationRun && simulationRun.meeting?.id !== m.id) return;
  const request = ++speechRequest;
  const same = speechId === m.id;
  if (!same) {
    if (meetingNote.dirty() && !await meetingNote.flush()) {
      if (request === speechRequest) $("speechState").textContent = "請先儲存會議筆記，再切換會議。";
      return;
    }
    if (request !== speechRequest || !signedIn || change !== workspaceRevision) return;
    meetingNote.reset();
    clearPeople();
    clearMinutes();
    resetMarks();
    resetVoicePanel();
    currentSpeech = null;
    $("turns").replaceChildren();
    $("speechActions").hidden = true;
    $("nameFields").replaceChildren();
  }
  if (source) workspaceMeetings[source] = m;
  speechId = m.id;
  speechVersion = speechStamp(m);
  $("speechPanel").hidden = false;
  $("speechTitle").textContent = m.filename || (m.created_at ? new Date(m.created_at * 1000).toLocaleString("zh-TW") : m.id);
  $("speechState").textContent = "正在讀取逐字稿…";
  syncResult();
  if (scroll) library.jump("recorderHome");

  try {
    const data = await (await api(speechPath(m.id))).json();
    if (request !== speechRequest || !signedIn) return;
    if (same && currentSpeech && !data.final && currentSpeech.turns.length > data.turns.length) {
      data.turns = currentSpeech.turns;
    }
    if (!data.final && isStreaming(m.id) && data.turns.length) data.status = "preview";
    if (same && currentSpeech?.final===data.final && currentSpeech.aliasRevision>data.aliasRevision) copyNames(data,currentSpeech);
    if (currentSpeech && !currentSpeech.final && data.final) { resetMarks(); resetVoicePanel(); }
    if (same && data.marks.version < markData.version && currentSpeech?.final===data.final) {
      data.voices=currentSpeech.voices;
      data.review=currentSpeech.review;
      data.checks=currentSpeech.checks;
    }
    adoptMarks(data.marks);
    currentSpeech = data;
    $("speechProvider").textContent = data.model_provider === "local" ? localAsrLabel(data.asr_model)+" · Community-1" : "Deepgram · Nova-3";
    meetingNote.sync(markData);
    if (planOf().topic) $("speechTitle").textContent=planOf().topic;
    renderMinutes(data.minutes, m);
    syncResult();
    if (scroll && change === workspaceRevision && !busy()) $("speechPanel").before($("notesPanel"));
    $("speechState").textContent = (speechLabels[data.status] || "") + " · " +
      (data.status !== "working" && data.message ? data.message : data.final
        ? (data.turns.length ? "點講者代號可命名，請核對發言內容。" : "未辨識到語音。")
        : m.state === "complete" && data.status === "working" ? "正在核對整場發言者，完成後自動更新。"
        : "暫稿的發言者編號僅供參考，會後以整場轉錄為準。");
    renderTurns();
    if (isStreaming(m.id)) showPartial();
    if (m.source === "simulation") refreshSimulationSpeech(m);
  } catch (err) {
    if (request === speechRequest) {
      speechVersion = "";
      $("speechState").textContent = "讀取失敗，請重新整理。" + err.message;
      if (scroll && change === workspaceRevision) library.jump("speechPanel");
    }
  }
}

function displayClock(at) {
  const seconds = Math.floor(at);
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map(t => String(t).padStart(2,"0")).join(":");
}

const speechText = () => currentSpeech.turns.map((t,i) => voiceLines(t,i).map(p=>p.label + "　" + p.text).join("\n")).join("\n");
$("downloadText").onclick = () => {
  const url = URL.createObjectURL(new Blob(["\uFEFF", speechText() + exportMarks()], {type:"text/plain;charset=utf-8"}));
  const a = document.createElement("a");
  a.href = url;
  a.download = (currentSpeech.final ? "逐字稿-" : "暫稿-") + speechId + ".txt";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
};

let notesDownload = "";
let detailedMinutes = false;
function summaryAvailable() {
  return currentSpeech?.model_provider === "local" ? localModelSettings.summary : minutesReady;
}
function clearMinutes(resetFormat = true) {
  if (resetFormat) detailedMinutes = false;
  $("minutesFormat").hidden = true;
  $("notesPanel").hidden = true;
  $("speechNotes").hidden = $("makeNotes").hidden = $("downloadNotes").hidden = true;
  $("notesBody").replaceChildren();
  $("notesMeeting").textContent = $("notesState").textContent = notesDownload = "";
}

function renderMinutes(result, meeting) {
  clearMinutes(false);
  if (!currentSpeech || !result) return;
  const ready = currentSpeech.final && currentSpeech.turns.length > 0;
  const working = result.status === "working";
  const failed = result.status === "failed";
  const notes = result.notes;
  const stale = !!notes && (result.stale || (result.version || 0) !== (markData.summary_version ?? markData.version));
  if (!ready && !notes && !failed && !working && !meeting?.auto_minutes) return;
  const local = currentSpeech.model_provider === "local";
  const available = summaryAvailable();
  if (!available && !notes && !failed && !working) return;
  $("notesPanel").hidden = false;
  $("notesProvider").textContent = local ? "地端 Ollama" : "Gemini";
  $("notesTitle").textContent = ready ? "會議紀錄" : "會中暫定重點";
  $("notesMeeting").textContent = (planOf().topic || $("speechTitle").textContent) + (planOf().attendees ? " · 出席 "+planOf().attendees+" 人" : "");
  $("makeNotes").hidden = !ready || !available || working || (!!notes && !stale && !failed);
  $("makeNotes").textContent = failed ? "重新產生會議紀錄" : stale ? "更新會議紀錄" : "產生會議紀錄";
  const action = $("speechNotes");
  action.hidden = $("makeNotes").hidden && !notes && !working;
  action.textContent = !$("makeNotes").hidden ? $("makeNotes").textContent
    : working ? "查看整理進度" : ready ? "產生會議紀錄" : "查看暫定摘要";
  $("notesState").textContent = working
    ? (ready ? "正在核對整場逐字稿…" : "更新暫定摘要中…") + (notes ? " 下方保留前一次結果。" : "")
    : failed ? result.message + (notes ? " 下方保留前一次結果。" : " 逐字稿已保留。")
    : stale ? (ready ? "筆記、會議資料或標記已變更。下方仍為舊版，請按「更新會議紀錄」。" : "已儲存的變更會納入下一次整理。")
    : notes ? (ready ? "可直接切換版本。點時間核對原始發言後再使用。" : "依已轉錄內容暫擬，會後將以整場逐字稿重新整理。")
    : ready ? (local ? "可由地端 Ollama 整理這份逐字稿。" : "可將這份逐字稿送 Google Gemini 整理，無須再次轉錄。")
    : currentSpeech.final ? "未辨識到語音，沒有送出會議紀錄請求。"
    : currentSpeech.status === "failed" ? "轉錄尚未完成，請先處理錄音。" : "等候可用的逐字稿。";
  if (!notes) return;

  renderMinutesBody(notes, ready);
}

function renderMinutesBody(notes, ready) {
  const full = ready && detailedMinutes;
  const edition = full ? "詳細版" : "摘要版";
  $("minutesFormat").hidden = !ready;
  $("minutesBrief").setAttribute("aria-pressed", String(!full));
  $("minutesFull").setAttribute("aria-pressed", String(full));
  $("minutesHint").textContent = full
    ? "包含討論脈絡與理由，可展開原文核對。下載檔保留時間，不附原文。"
    : "快速掌握決議、待辦和待確認事項。選詳細版可看討論過程。";
  $("downloadNotes").textContent = ready ? "下載" + edition + " TXT" : "下載暫定重點 TXT";
  const body = $("notesBody");
  body.replaceChildren();
  const lines = [$("notesTitle").textContent + (ready ? " · " + edition : ""), $("notesMeeting").textContent, "", notes.overview];
  const intro = document.createElement("p");
  intro.textContent = notes.overview;
  intro.className = "overview";
  body.append(intro);

  function section(title, items, empty) {
    if (!items.length && !empty) return;
    const h = document.createElement("h3");
    h.textContent = title;
    body.append(h);
    lines.push("", title);
    if (!items.length) {
      const msg = document.createElement("p");
      msg.className = "hint";
      msg.textContent = empty;
      body.append(msg);
      lines.push(empty);
      return;
    }
    const list = document.createElement("ul");
    for (const item of items) {
      const li = document.createElement("li");
      li.append(item.text);
      const action = item.owner !== undefined ? "負責人　" + item.owner + "　期限　" + item.due : "";
      if (action) {
        const task = document.createElement("div");
        task.className = "task";
        task.textContent = action;
        li.append(task);
      }
      const times = [];
      const evidence = full ? document.createElement("details") : null;
      if (evidence) {
        evidence.className = "evidence";
        const label = document.createElement("summary");
        label.textContent = "核對引用原文";
        evidence.append(label);
      }
      for (const ref of item.refs) {
        const turn = currentSpeech.turns[ref - 1];
        if (!turn) continue;
        const time = displayClock(turn.at);
        times.push(time);
        if (evidence) {
          const quote = document.createElement("p");
          quote.textContent = time + "　" + turn.text;
          evidence.append(quote);
        }
        const jump = document.createElement("button");
        jump.type = "button";
        jump.className = "small source-time";
        jump.textContent = time;
        jump.setAttribute("aria-label", "核對 " + time + " 的原始發言");
        jump.onclick = () => {
          const target = $("turn-" + ref);
          if (!target) return;
          target.focus({preventScroll:true});
          target.scrollIntoView({block:"center"});
        };
        li.append(jump);
      }
      if (evidence && times.length) li.append(evidence);
      lines.push("- " + item.text + " [" + times.join("、") + "]" + (action ? "\n  " + action : ""));
      list.append(li);
    }
    body.append(list);
  }
  if (!ready || full) section(ready ? "討論過程與理由" : "討論重點", notes.discussion);
  section("明確決議", notes.decisions, "尚未確認有正式決議。");
  section("待辦事項", notes.actions, "尚未確認有待辦事項。");
  section("下次追蹤", notes.followups || []);
  section("待確認事項", notes.questions);
  notesDownload = lines.join("\n");
  $("downloadNotes").hidden = false;
}

function chooseMinutesFormat(full) {
  if (!currentSpeech?.final || !currentSpeech.minutes?.notes || $("minutesFormat").hidden) return;
  detailedMinutes = full;
  renderMinutesBody(currentSpeech.minutes.notes, true);
}
$("minutesBrief").onclick = () => chooseMinutesFormat(false);
$("minutesFull").onclick = () => chooseMinutesFormat(true);

$("speechNotes").onclick = () => {
  if ($("makeNotes").hidden) {
    // Reuse the saved Gemini result for both editions, including when offline.
    if (currentSpeech?.final && currentSpeech.minutes?.notes) chooseMinutesFormat(detailedMinutes);
    library.jump("notesPanel");
    return;
  }
  $("makeNotes").click();
};

$("makeNotes").onclick = async () => {
  if (!signedIn || $("makeNotes").hidden || !currentSpeech?.final || !summaryAvailable()) return;
  const local = currentSpeech.model_provider === "local";
  if (!confirm(local ? "由地端 Ollama 整理逐字稿、會議資料與標記。開始產生會議紀錄？" :
      "確認與會者同意後，將整場逐字稿、會議筆記、會前資料、文件文字、術語、時間對應的標記、校正及備註送 Google Gemini 產生會議紀錄。會使用額度，請勿傳送病人資料或機密內容。")) return;
  const id = speechId, generation = epoch;
  $("speechNotes").disabled = $("makeNotes").disabled = true;
  try {
    if (meetingNote.dirty() && !await meetingNote.flush()) throw Error("會議筆記尚未儲存，請先重試儲存再產生紀錄。");
    if (generation !== epoch || speechId !== id) return;
    $("notesState").textContent = local ? "正在以地端 Ollama 產生會議紀錄…" : "正在請 Gemini 產生會議紀錄…";
    $("notesPanel").scrollIntoView({block:"start"});
    const result = await (await api("/api/meetings/" + id + "/minutes", {method:"POST"})).json();
    if (generation !== epoch || speechId !== id) return;
    currentSpeech.minutes = result;
    renderMinutes(result);
    await refresh();
  } catch (err) {
    if (generation === epoch && id === speechId) $("notesState").textContent = err.message;
  } finally { $("speechNotes").disabled = $("makeNotes").disabled = false; }
};

$("downloadNotes").onclick = () => {
  if (!notesDownload || !signedIn) return;
  const url = URL.createObjectURL(new Blob(["\uFEFF", notesDownload], {type:"text/plain;charset=utf-8"}));
  const a = document.createElement("a");
  a.href = url;
  a.download = (currentSpeech.final ? "會議紀錄-" + (detailedMinutes ? "詳細版-" : "摘要版-") : "暫定重點-") + speechId + ".txt";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
};
