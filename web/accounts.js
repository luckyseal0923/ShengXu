"use strict";

// Applications and contacts are not part of a meeting or its recording queue.
let accountRequest=0;
function resetAccounts() {
  accountRequest++;
  storageVersion++;
  resetBackupChoice();
  $("myStorage").replaceChildren();
  $("accountName").textContent="";
  $("accountPanel").open=false;
  $("accountPanel").hidden=true;
  $("register").reset();
  $("register").hidden=true;
  $("accountRows").replaceChildren();
  $("reviewInfo").textContent=$("pendingCount").textContent="";
}
function showRegistration(open) {
  if (signedIn || signingIn) return;
  resetReplacement();
  portal.guest(open);
  $("signIn").hidden=open;
  $("register").hidden=!open;
  $("sessionMessage").textContent="";
  $("token").value="";
  if (!open) $("register").reset();
  (open ? $("register").elements.namedItem("fullName") : $("username")).focus();
}
$("showRegister").onclick=()=>showRegistration(true);
$("backLogin").onclick=()=>showRegistration(false);
$("register").onsubmit=async event=>{
  event.preventDefault();
  if (signedIn || $("sendApplication").disabled) return;
  const form=event.currentTarget;
  const data=Object.fromEntries(new FormData(form));
  if ((data.password.match(/[0-9]/g) || []).length < 6) {
    $("sessionMessage").textContent="密碼至少須含 6 個數字（0–9），可加英文字母或符號。";
    form.elements.namedItem("password").focus();
    return;
  }
  if (data.password!==data.repeat) {
    $("sessionMessage").textContent="兩次輸入的密碼不同。";
    form.elements.namedItem("repeat").focus();
    return;
  }
  delete data.repeat;
  $("sendApplication").disabled=$("backLogin").disabled=true;
  $("sessionMessage").textContent="正在送出申請…";
  try {
    await api("/api/register",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
    showRegistration(false);
    $("username").value=data.email.trim().toLowerCase();
    $("sessionMessage").textContent="申請已送出。管理者核准後，請用此 Email 和密碼登入。";
  } catch(err) {
    $("sessionMessage").textContent=err.message;
  } finally {
    $("sendApplication").disabled=$("backLogin").disabled=false;
  }
};

const accountStates={pending:"待審核",active:"已開通",disabled:"已停用",rejected:"未通過"};
const accountActions={approve:"核准開通",reject:"不核准",disable:"停用",enable:"重新啟用"};
let choiceVersion=0, backupEnabled=null;
function resetBackupChoice() {
  choiceVersion++;
  backupEnabled=null;
  $("personalBackup").hidden=true;
  $("choiceStatus").textContent="";
  $("chooseBackup").disabled=true;
  $("chooseBackup").textContent="讀取中…";
}
async function backupChoice(change=false) {
  if (!signedIn || accountOwner==="shengxu") return;
  const button=$("chooseBackup");
  if (change && (button.disabled || backupEnabled===null)) return;
  const version=++choiceVersion;
  button.disabled=true;
  $("choiceStatus").textContent=change ? "儲存中…" : "";
  try {
    const settings=change ? {method:"PUT",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({enabled:!backupEnabled,acknowledge_admin_access:!backupEnabled})} : {};
    const result=await (await api("/api/backup-choice",settings)).json();
    if (version!==choiceVersion) return;
    backupEnabled=result.enabled;
    button.textContent=backupEnabled ? "關閉自動備份" : "我同意並開啟自動備份";
    $("choiceStatus").textContent=backupEnabled ? "已開啟，僅備份同意後開始的新錄音與一般上傳。" : "已關閉。錄音仍會儲存在聲緒。";
    button.disabled=false;
    if (change) void refresh().catch(()=>{});
  } catch(err) {
    if (version!==choiceVersion) return;
    backupEnabled=null;
    button.textContent="重新讀取備份設定";
    button.disabled=false;
    $("choiceStatus").textContent="無法確認備份狀態，請重新讀取。";
  }
}
$("chooseBackup").onclick=()=>void backupChoice(backupEnabled!==null);
$("signedIn").addEventListener("toggle",()=>{
  if ($("signedIn").open) void backupChoice();
});

let storageVersion=0;
function storageSize(n) {
  if (!n) return "0 MB";
  return n>=1024**3 ? (n/1024**3).toFixed(2)+" GB" : fileSize(n);
}
function storageMeter(s, detail=false) {
  const meter=element("div","","storage-meter");
  const ratio=(s.used+s.reserved)/s.limit;
  const bar=element("progress");
  bar.max=s.limit;
  bar.value=Math.min(s.limit,s.used+s.reserved);
  bar.setAttribute("aria-label","已用及預留容量");
  const info=element("span","錄音空間 "+storageSize(s.used)+" / "+s.gb+" GB");
  const left=element("span",(s.reserved ? "預留 "+storageSize(s.reserved)+" · " : "")+
    (s.remaining ? "剩餘 "+storageSize(s.remaining) : "容量已滿"));
  meter.append(info,bar,left);
  if (detail) meter.append(element("span",s.count+" 筆錄音 · 已備份 "+storageSize(s.backed_up)));
  if (ratio>=0.9) {
    meter.classList.add("near-limit");
    if (!detail) meter.append(element("strong",s.remaining ?
      "空間即將用完，長時間錄音前請先申請調高額度。" :
      "請聯絡管理者調高額度，待補傳的錄音請保留在本裝置。"));
  }
  return meter;
}
async function refreshStorage() {
  if (!signedIn) return;
  const version=++storageVersion;
  try {
    const s=await (await api("/api/storage")).json();
    if (version===storageVersion) $("myStorage").replaceChildren(storageMeter(s));
  } catch {
    if (version===storageVersion) $("myStorage").textContent="無法讀取錄音容量，請重新整理。";
  }
}
function quotaEditor(id,name,s) {
  const box=element("div","","quota-editor");
  const label=element("label","上限（GB）");
  const n=element("input");
  n.type="number";
  n.min="1";
  n.max="100000";
  n.step="1";
  n.required=true;
  n.value=String(s.gb);
  n.setAttribute("aria-label",name+" 容量上限（GB）");
  label.append(n);
  const note=element("span","","hint");
  note.setAttribute("role","status");
  const save=smallButton("儲存上限",async()=>{
    if (!n.reportValidity()) return;
    n.disabled=save.disabled=true;
    try {
      const result=await (await api("/api/storage/accounts/"+id,{
        method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({gb:n.valueAsNumber})
      })).json();
      box.firstElementChild.replaceWith(storageMeter(result,true));
      box.dispatchEvent(new CustomEvent("quota-saved",{bubbles:true,detail:result}));
      note.textContent=result.remaining ? "已儲存" : "已儲存。容量已滿，原錄音仍會保留。";
      if (id===accountOwner) void refreshStorage();
    } catch(err) { note.textContent=err.message; }
    finally { n.disabled=save.disabled=false; }
  });
  box.append(storageMeter(s,true),label,save,note);
  return box;
}
function memberRow(member,stats) {
  const row=element("article","","member-row");
  const head=element("div","","member-head");
  head.append(element("strong",member.name),element("span",accountStates[member.status],"badge"),
    element("span",new Date(member.created*1000).toLocaleString("zh-TW")+" 申請","hint"));
  const contact=element("dl");
  for (const [key,label] of Object.entries({fullName:"姓名",phone:"電話",email:"Email",jobTitle:"職稱",organization:"服務機構",department:"服務單位"})) {
    contact.append(element("dt",label),element("dd",member.profile[key]));
  }
  const actions=element("div","","member-actions");
  const options={pending:["approve","reject"],active:["disable"],disabled:["enable"],rejected:[]};
  for (const action of options[member.status]) {
    const verb=accountActions[action];
    const b=smallButton(verb,()=>{
      const note=action==="disable" ? "所有登入將失效，已有錄音會保留。" :
        action==="reject" ? "這個帳號將無法登入。" : "開通後可使用平台的雲端額度。";
      const buttons=[...actions.children];
      const prompt=element("p","確定要"+verb+"「"+member.name+"」（"+member.profile.fullName+"）嗎？"+note,"hint");
      const cancel=smallButton("取消",()=>{
        actions.replaceChildren(...buttons);
        b.focus();
      });
      const submit=smallButton("確認"+verb,async()=>{
        submit.disabled=cancel.disabled=true;
        try {
          await api("/api/accounts/"+member.id+"/"+action,{method:"POST"});
          await loadAccounts();
        } catch(err) {
          prompt.textContent=err.message;
          submit.disabled=cancel.disabled=false;
        }
      });
      submit.classList.remove("small");
      actions.replaceChildren(prompt,cancel,submit);
      cancel.focus();
    });
    if (action==="approve" || action==="enable") b.classList.remove("small");
    actions.append(b);
  }
  row.append(head,contact,actions);
  if (stats && member.status!=="rejected") row.append(quotaEditor(member.id,member.name,stats));
  return row;
}
async function loadAccounts() {
  if (!signedIn || accountOwner!=="shengxu") return;
  const req=++accountRequest;
  const open=$("accountPanel").open;
  $("reviewInfo").textContent="讀取中…";
  try {
    const data=await (await api(open?"/api/accounts":"/api/accounts/pending")).json();
    const usage=open ? await (await api("/api/storage/accounts")).json() : null;
    if (req!==accountRequest || !signedIn || accountOwner!=="shengxu") return;
    const count=open ? data.filter(m=>m.status==="pending").length : data.count;
    $("pendingCount").textContent=count ? count+" 筆待審核" : "";
    $("reviewInfo").textContent=open && !data.length ? "目前沒有帳號申請。":"";
    if (open) portal.directory(data,usage);
    else $("accountRows").replaceChildren();
  } catch(err) {
    if (req===accountRequest) $("reviewInfo").textContent="讀取失敗，請重新整理名單。";
  }
}
$("accountPanel").ontoggle=()=>{
  $("accountRows").replaceChildren();
  void loadAccounts();
};
$("reloadAccounts").onclick=()=>void loadAccounts();
