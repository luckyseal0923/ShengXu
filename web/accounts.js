"use strict";

// Applications and contacts are not part of a meeting or its recording queue.
let accountRequest=0;
function resetAccounts() {
  accountRequest++;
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
    $("username").value=data.username.trim();
    $("sessionMessage").textContent="申請已送出。請等待管理者核准，再用剛才設定的帳號與密碼登入。";
  } catch(err) {
    $("sessionMessage").textContent=err.message;
  } finally {
    $("sendApplication").disabled=$("backLogin").disabled=false;
  }
};

const accountStates={pending:"待審核",active:"已開通",disabled:"已停用",rejected:"未通過"};
const accountActions={approve:"核准開通",reject:"不核准",disable:"停用",enable:"重新啟用"};
function memberRow(member) {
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
  return row;
}
async function loadAccounts() {
  if (!signedIn || accountOwner!=="shengxu") return;
  const req=++accountRequest;
  const open=$("accountPanel").open;
  $("reviewInfo").textContent="讀取中…";
  try {
    const data=await (await api(open?"/api/accounts":"/api/accounts/pending")).json();
    if (req!==accountRequest || !signedIn || accountOwner!=="shengxu") return;
    const count=open ? data.filter(m=>m.status==="pending").length : data.count;
    $("pendingCount").textContent=count+" 筆待審核";
    $("reviewInfo").textContent=open && !data.length ? "目前沒有帳號申請。":"";
    $("accountRows").replaceChildren(...(open ? data.map(memberRow) : []));
  } catch(err) {
    if (req===accountRequest) $("reviewInfo").textContent="讀取失敗，請重新整理名單。";
  }
}
$("accountPanel").ontoggle=()=>{
  $("accountRows").replaceChildren();
  void loadAccounts();
};
$("reloadAccounts").onclick=()=>void loadAccounts();
