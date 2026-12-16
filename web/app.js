"use strict";
const $ = id => document.getElementById(id);
let recorder = null, active = null, sequence = 0, writes = Promise.resolve(), draining = false, drainTask = null, started = 0, timer = null;

const dbPromise = new Promise((resolve,reject) => { const r=indexedDB.open("shengxu",1); r.onupgradeneeded=()=>{r.result.createObjectStore("parts",{keyPath:"key"});r.result.createObjectStore("sessions",{keyPath:"id"})};r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error) });
async function dbop(store, mode, operation) { const db=await dbPromise; return new Promise((resolve,reject)=>{const tx=db.transaction(store,mode);let result;try{const r=operation(tx.objectStore(store));r.onsuccess=()=>result=r.result;r.onerror=()=>reject(r.error)}catch(e){reject(e)}tx.oncomplete=()=>resolve(result);tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error)}) }
const put=(s,v)=>dbop(s,"readwrite",o=>o.put(v)); const all=s=>dbop(s,"readonly",o=>o.getAll()); const del=(s,k)=>dbop(s,"readwrite",o=>o.delete(k));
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

function saveTab(key) {
  tabKey = key || "";
  try {
    if (tabKey) sessionStorage.setItem("sx-tab", tabKey);
    else sessionStorage.removeItem("sx-tab");
  } catch { /* Keep the temporary key in memory only. */ }
}

function controls() {
  const busy = !!timer;
  $("logout").disabled = busy || signingIn;
  $("keep").disabled = busy || signingIn;
  $("start").disabled = !signedIn || busy || signingIn;
  $("driveConnect").disabled = !signedIn || busy || signingIn;
  for (const id of ["driveRefresh", "refresh", "retry", "summarize"]) $(id).disabled = !signedIn;
}

function resetLogin(text = "") {
  epoch++;
  signedIn = remembered = persistent = false;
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
  $("sessionInfo").textContent = "";
  $("driveConnect").textContent = "連接 Google Drive";
  $("driveStatus").textContent = "連線後自動讀取備份狀態。";
  $("driveOptions").open = false;
  $("meetings").textContent = "連線後顯示紀錄";
  for (const id of ["meetingId", "transcript", "summary"]) $(id).value = "";
  controls();
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  headers.set("X-ShengXu-Session", tabKey || "device");
  const current = epoch;
  const r = await fetch(path, {...options, headers, credentials:"same-origin", cache:"no-store"});
  if (epoch !== current) throw Error("登入狀態已變更");
  if (!r.ok) {
    const info = await r.json().catch(() => ({}));
    if (r.status === 401 && path.split("?")[0] !== "/api/session") {
      resetLogin("連線已過期，請重新登入。");
    }
    throw Error(typeof info.detail === "string" ? info.detail : "請稍後再試（" + r.status + "）");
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
  $("backup").hidden = false;
  $("sessionMessage").textContent = "";
  $("sessionInfo").textContent = persistent ? "此瀏覽器已啟用永久登入"
    : remembered ? "登入有效至 " + new Date(session.expires * 1000).toLocaleDateString("zh-TW")
    : "僅限此分頁，最長 24 小時";
  $("logout").textContent = remembered ? "登出並忘記此裝置" : "登出";
  controls();
  watchExpiry(session.expires);
  if (!signedIn) return;
  await Promise.all([driveStatus(), (async () => {
    try { await drain(); } catch { message("暫存片段讀取失敗，請確認瀏覽器允許網站儲存資料。"); }
    if (signedIn) await refresh().catch(e => message("無法讀取錄音清單：" + e.message));
  })()]);
}

async function restore() {
  if (signingIn || timer) return;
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
    if (!signedIn) $("signIn").hidden = false;
    $("sessionMessage").textContent = "無法檢查連線，請確認網路後重新整理。";
  } finally { $("connect").disabled = false; }
}

async function signIn(event) {
  event.preventDefault();
  const upgrade = event.currentTarget === $("keepSignedIn");
  if ($("connect").disabled || signingIn || timer || signedIn !== upgrade) return;
  const input = upgrade ? $("confirmToken") : $("token");
  const keep = deviceOption && (upgrade || $("remember").checked);
  signingIn = true;
  $("connect").disabled = true;
  controls();
  $("sessionMessage").textContent = "正在連線…";
  try {
    const result = await (await api("/api/session?persistent=" + keep, {
      method:"POST", headers:{Authorization:"Bearer " + input.value}
    })).json();
    input.value = "";
    saveTab(result.tab);
    if (keep) {
      const status = await (await api("/api/session")).json();
      if (!status.connected || !status.persistent) {
        resetLogin("瀏覽器未接受登入 Cookie。請允許 Cookie，或取消勾選後再登入。");
        return;
      }
      notices?.postMessage("remembered");
    }
    await enter(result);
  } catch (e) {
    input.value = "";
    $("sessionMessage").textContent = (upgrade ? "未變更登入方式，" : "連線失敗，") + e.message;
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
    await api("/api/session", {method:"DELETE"});
    if (remembered) notices?.postMessage("forgot");
    resetLogin("已登出。Google Drive 備份設定仍保留。");
  } catch {
    $("sessionMessage").textContent = "登出尚未完成，請確認網路後重試。";
    controls();
  }
};
if (notices) notices.onmessage = event => {
  if (remembered && event.data === "forgot") resetLogin("此裝置已登出。");
  if (event.data === "remembered" && !tabKey && !timer) void restore();
};
window.addEventListener("pageshow", event => {
  if (event.persisted && !timer) void restore();
});
// Refresh a returning browser's cookie without prompting for Google consent.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && persistent && !timer &&
      Date.now() - lastCheck > 86400000) void restore();
});
function message(t){$("state").textContent=t}
function clock(){const n=Math.floor((Date.now()-started)/1000);$("timer").textContent=String(Math.floor(n/60)).padStart(2,"0")+":"+String(n%60).padStart(2,"0")}
async function drain(){if(!signedIn)return;if(draining){await drainTask;return drain()}draining=true;let done;drainTask=new Promise(r=>done=r);try{for(const p of (await all("parts")).sort((a,b)=>a.index-b.index)){try{await api(`/api/meetings/${p.id}/parts/${p.index}`,{method:"PUT",body:p.blob});await del("parts",p.key)}catch(e){message("片段已保存在手機，等待重試："+e.message);return}}for(const s of await all("sessions")){if(s.finished){const remain=(await all("parts")).filter(p=>p.id===s.id);if(remain.length)continue;try{await api(`/api/meetings/${s.id}/finish`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({expected:s.expected,mime:s.mime})});await del("sessions",s.id);message("錄音上傳與合併完成。") }catch(e){message("等待完成合併："+e.message)}}}}finally{draining=false;done()}}
$("start").onclick=async()=>{if(!signedIn)return;let stream;try{$("start").disabled=true;$("logout").disabled=true;if(!window.isSecureContext)throw Error("麥克風需要 HTTPS 安全連線");if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder)throw Error("瀏覽器不支援錄音");stream=await navigator.mediaDevices.getUserMedia({audio:true}); const m=await (await api("/api/meetings",{method:"POST"})).json();active=m.id;sequence=0;recorder=new MediaRecorder(stream);await put("sessions",{id:active,finished:false,mime:recorder.mimeType});recorder.ondataavailable=e=>{if(!e.data.size)return;const index=sequence++, id=active;writes=writes.then(()=>put("parts",{key:id+":"+index,id,index,blob:e.data})).then(()=>{void drain()}).catch(err=>{message("儲存失敗，請勿關閉頁面："+err.message);throw err})};recorder.onerror=e=>message("錄音發生錯誤，請檢查麥克風："+(e.error?.message||"未知原因"));recorder.onstop=async()=>{stream.getTracks().forEach(t=>t.stop());clearInterval(timer);try{await writes;if(sequence===0)throw Error("沒有收到音訊片段");await put("sessions",{id:active,finished:true,expected:sequence,mime:recorder.mimeType});await drain();await refresh()}catch(e){message("錄音尚未完成，請保留本頁並檢查："+e.message)}timer=null;controls();$("stop").disabled=true;$("badge").textContent="已停止"};recorder.start(300000);started=Date.now();clock();timer=setInterval(clock,1000);controls();$("badge").textContent="錄音中";$("start").disabled=true;$("stop").disabled=false;message("錄音中，請保持頁面開啟。每約 5 分鐘保存片段。") }catch(e){stream?.getTracks().forEach(t=>t.stop());controls();message("無法開始："+e.message)}};
$("stop").onclick=()=>{if(recorder&&recorder.state!=="inactive"){ $("stop").disabled=true;recorder.stop();message("正在儲存最後片段…") }};
$("retry").onclick=async()=>{await drain();if(signedIn)await refresh().catch(e=>message(e.message))};window.addEventListener("online",()=>drain());
async function refresh(){const list=await (await api("/api/meetings")).json();if(!signedIn)return;const box=$("meetings");box.replaceChildren();if(!list.length){box.textContent="目前沒有錄音";return}for(const m of list){const row=document.createElement("div");row.className="item";const t=document.createElement("div");t.textContent=`${m.id} · ${m.state==="complete"?"已完成":"錄音中或待補傳"} · ${Object.keys(m.parts).length} 段`;row.append(t);const choose=document.createElement("button");choose.className="small";choose.textContent="選擇此會議";choose.onclick=()=>{$("meetingId").value=m.id};row.append(choose);if(m.state==="complete"){const download=document.createElement("button");download.className="small";download.textContent="下載完整錄音";download.onclick=async()=>{try{const b=await (await api(`/api/meetings/${m.id}/audio`)).blob();const url=URL.createObjectURL(b);const a=document.createElement("a");a.href=url;a.download="shengxu-"+m.id+(m.mime.includes("mp4")?".m4a":m.mime.includes("webm")?".webm":".audio");a.click();setTimeout(()=>URL.revokeObjectURL(url),60000)}catch(e){message(e.message)}};row.append(download);const dr=document.createElement("span");dr.className="hint";dr.textContent=" 雲端備份："+({uploaded:"已上傳",uploading:"上傳中",failed:"上傳失敗",not_connected:"尚未連接"}[m.drive?.status]||"待處理");row.append(dr);if(m.drive?.url){const link=document.createElement("a");link.href=m.drive.url;link.textContent=" 開啟 Drive";link.target="_blank";link.rel="noopener noreferrer";row.append(link)}else{const retry=document.createElement("button");retry.className="small";retry.textContent="上傳／重試 Drive";retry.onclick=async()=>{try{await api(`/api/meetings/${m.id}/drive-upload`,{method:"POST"});await refresh()}catch(e){message(e.message)}};row.append(retry)}}box.append(row)}}
$("refresh").onclick=()=>refresh().catch(e=>message(e.message));
$("summarize").onclick=async()=>{try{$("summarize").disabled=true;message("本機 AI 正在整理，請稍候…");const r=await api(`/api/meetings/${encodeURIComponent($("meetingId").value)}/summary`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({model:$("model").value,transcript:$("transcript").value})});$("summary").value=(await r.json()).summary;message("整理完成，請人工核對。") }catch(e){message("整理失敗："+e.message)}finally{$("summarize").disabled=!signedIn}};


async function driveStatus() {
  try {
    const r = await (await api("/api/drive/status")).json();
    if (!signedIn) return;
    $("driveStatus").textContent = r.connected ? "已連接 " + r.account + "，錄音合併後自動備份。"
      : (r.configured ? "尚未連接 Google Drive。" : "Google Drive 尚未完成系統設定。");
    $("driveConnect").textContent = r.connected ? "重新授權 Google Drive" : "連接 Google Drive";
    $("driveOptions").open = !r.connected;
  } catch {
    if (signedIn) $("driveStatus").textContent = "備份狀態讀取失敗，請稍後更新連線狀態。";
  }
}
$("driveRefresh").onclick = driveStatus;
$("driveConnect").onclick = async () => {
  try {
    const r = await (await api("/api/drive/connect", {method:"POST"})).json();
    window.location.assign(r.url);
  } catch (e) { $("driveStatus").textContent = "無法連接：" + e.message; }
};
void restore();
