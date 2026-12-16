"use strict";

// Public routes share the same shell. Private data always comes from authenticated APIs.
const portal = (() => {
  let destination = location.pathname === "/admin" ? "/admin" : "/";
  let members = [];
  const stats = {pending:"statPending", active:"statActive", disabled:"statDisabled"};
  const titles = {login:"登入", register:"註冊", admin:"管理後台", work:"語音會議紀錄"};

  function screen(view) {
    document.body.dataset.screen = view;
    document.title = titles[view] + "｜聲緒 ShengXu";
    const path = view === "work" ? "/" : "/" + view;
    if (location.pathname !== path) history.replaceState(null,"",path);
  }

  function wipeDirectory() {
    members = [];
    $("accountRows").replaceChildren();
    $("accountFilter").value = "all";
    $("accountSearch").value = "";
    $("resultCount").textContent = "";
    for (const id of [...Object.values(stats),"statUsed"]) $(id).textContent = "—";
  }

  function guest(register) {
    $("openAdmin").hidden = $("exitAdmin").hidden = true;
    $("signedIn").open = false;
    wipeDirectory();
    screen(register ? "register" : "login");
  }

  function firstPage() {
    const signup = location.pathname === "/register";
    if (signup) showRegistration(true);
    else guest(false);
  }

  function workspace() {
    const admin = accountOwner === "shengxu";
    const managing = admin && destination === "/admin";
    if (!admin) destination = "/";
    $("openAdmin").hidden = !admin || managing;
    $("exitAdmin").hidden = !managing;
    $("accountPanel").hidden = !managing;
    $("accountPanel").open = managing;
    $("signedIn").open = false;
    if (!managing) wipeDirectory();
    screen(managing ? "admin" : "work");
  }

  $("openAdmin").onclick = event => {
    event.preventDefault();
    if (!signedIn || accountOwner !== "shengxu") return;
    if (busy()) {
      alert("請等錄音、模擬或上傳結束後，再開啟管理後台。");
      return;
    }
    destination = "/admin";
    workspace();
    $("adminHeading").focus();
    window.scrollTo(0,0);
  };
  $("exitAdmin").onclick = event => {
    event.preventDefault();
    destination = "/";
    workspace();
    $("openAdmin").focus();
    window.scrollTo(0,0);
  };

  function directory(data, usage) {
    if (!signedIn || accountOwner !== "shengxu" || !$("accountPanel").open) return;
    members = [...data, {name:accountUsername, id:"shengxu", status:"admin", profile:{fullName:"管理者"}}]
      .map(member => ({member, usage:usage[member.id]}));
    for (const [state,id] of Object.entries(stats)) {
      $(id).textContent = String(data.filter(m => m.status === state).length);
    }
    $("statUsed").textContent = storageSize(Object.values(usage).reduce((total,s) => total+s.used,0));
    filterAccounts();
  }

  function filterAccounts() {
    if (!signedIn || accountOwner !== "shengxu" || !$("accountPanel").open) return;
    const query = $("accountSearch").value.trim().toLowerCase();
    const state = $("accountFilter").value;
    const found = members.filter(({member:m}) => {
      if (state !== "all" && state !== m.status) return false;
      return [m.name,m.profile.fullName,m.profile.department,m.profile.organization]
        .some(value => value && value.toLowerCase().includes(query));
    });
    for (const button of document.querySelectorAll("[data-filter]")) {
      button.setAttribute("aria-pressed",String(state === button.dataset.filter));
    }
    $("resultCount").textContent = found.length+" 筆";
    $("accountRows").replaceChildren(...found.map(accountCard));
    if (!found.length) $("accountRows").append(element("p","沒有符合條件的帳號。","account-empty"));
  }

  function accountCard({member:m, usage:s}) {
    const self = m.status === "admin";
    const card = element("details","","account-entry");
    const line = element("summary","","admin-columns");
    const identity = element("div","","account-identity");
    const name = element("div");
    name.append(element("strong",m.profile.fullName),element("small",m.name));
    const icon = element("span",Array.from(m.profile.fullName)[0],"account-initial");
    icon.setAttribute("aria-hidden","true");
    identity.append(icon,name);
    const department = element("div","","account-unit");
    department.append(element("span",m.profile.department || "平台管理"),element("small",m.profile.organization || ""));
    const space = element("div","","account-usage");
    const paintSpace = info => {
      space.replaceChildren();
      if (!info || m.status === "rejected") {
        space.textContent = "—";
        return;
      }
      const bar = element("progress");
      bar.max = info.limit;
      bar.value = Math.min(info.limit, info.used + info.reserved);
      bar.setAttribute("aria-label",m.name+" 的已用與預留容量");
      space.append(element("small",storageSize(info.used)+" / "+info.gb+" GB"),bar);
    };
    paintSpace(s);
    const status = element("span", self ? "管理者" : accountStates[m.status],"account-state "+m.status);
    line.append(identity,department,space,status,element("span","管理","account-expand"));
    const inner = self ? element("article","","member-row") : memberRow(m,s);
    if (self && s) inner.append(quotaEditor(m.id,m.name,s));
    if (s && m.status !== "rejected") {
      const connected = s.backup_enabled ? "已同意自動備份" : "自動備份未開啟";
      inner.append(element("p",self ? "管理帳號 · 備份沿用指定的 Google Drive" : connected, "hint"));
    }
    inner.addEventListener("quota-saved", event => {
      Object.assign(s,event.detail);
      paintSpace(s);
    });
    card.append(line,inner);
    return card;
  }

  $("accountSearch").oninput = $("accountFilter").onchange = filterAccounts;
  document.querySelectorAll("[data-filter]").forEach(button => {
    button.onclick = () => {
      $("accountSearch").value = "";
      $("accountFilter").value = $("accountFilter").value === button.dataset.filter ? "all" : button.dataset.filter;
      filterAccounts();
    };
  });
  return {firstPage,guest,workspace,directory};
})();
