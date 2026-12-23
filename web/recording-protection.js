"use strict";

// Optional screen protection. Its promises never gate recording or PCM delivery.
const recordingProtection=(()=>{
  let active=null;
  const field=id=>document.getElementById(id);
  function status(id,text,kind="neutral") {
    const el=field(id);if(!el) return;
    el.textContent=text;el.dataset.kind=kind;
  }
  function alive(c) {return active===c && c.recorder.state!=="inactive";}
  function visible() {return document.visibilityState==="visible";}
  function release(c) {
    c.version++;c.pending=null;
    const lock=c.lock;c.lock=null;
    if(lock) {try {void Promise.resolve(lock.release()).catch(()=>{});} catch {}}
  }
  function hold(c) {
    if(!alive(c) || !visible()) return Promise.resolve(false);
    if(c.lock && !c.lock.released) return Promise.resolve(true);
    if(c.pending) return c.pending;
    if(typeof navigator.wakeLock?.request!=="function") {
      status("screenWakeStatus","此瀏覽器不支援螢幕常亮，請手動延長自動鎖定時間。","warn");
      return Promise.resolve(false);
    }
    const version=++c.version;
    status("screenWakeStatus","正在啟用錄音時螢幕常亮…");
    let request;
    try {request=navigator.wakeLock.request("screen");}
    catch {status("screenWakeStatus","系統未允許螢幕常亮，請留意自動鎖定。","warn");return Promise.resolve(false);}
    const pending=Promise.resolve(request).then(lock=>{
      if(!alive(c) || !visible() || version!==c.version) {
        try {void Promise.resolve(lock.release()).catch(()=>{});} catch {}
        return false;
      }
      c.lock=lock;
      lock.addEventListener("release",()=>{
        if(!alive(c) || c.lock!==lock) return;
        c.lock=null;
        status("screenWakeStatus",visible() ? "螢幕常亮已被系統解除，請重新檢查。" :
          "頁面已離開前景，切回後會重新檢查。","warn");
      });
      status("screenWakeStatus","錄音時已保持螢幕常亮","good");
      return true;
    }).catch(()=>{
      if(alive(c) && version===c.version)
        status("screenWakeStatus","系統未允許螢幕常亮，請保持頁面開啟並留意自動鎖定。","warn");
      return false;
    }).finally(()=>{if(c.pending===pending) c.pending=null;});
    c.pending=pending;
    return pending;
  }
  function microphone(c) {
    const tracks=c.stream.getAudioTracks();
    if(!tracks.length || tracks.every(t=>t.readyState==="ended"))
      return {text:"麥克風已中斷，請結束這場錄音後重新開始。",kind:"bad"};
    if(c.recorder.state==="paused" || tracks.every(t=>t.muted || !t.enabled))
      return {text:"收音暫停或暫無訊號，請檢查麥克風與錄音狀態。",kind:"warn"};
    return {text:"麥克風已連接，正在確認音訊。",kind:"neutral"};
  }
  function check() {
    const c=active;if(!c || !alive(c)) {stop();return Promise.resolve();}
    if(!visible()) return Promise.resolve();
    void hold(c);
    if(c.checking) return c.checking;
    const version=c.checkVersion, input=microphone(c), button=field("checkRecording");
    status("recordingInputStatus",input.text,input.kind);
    status("recordingConnectionStatus","正在檢查即時連線…");
    if(button) button.disabled=true;
    const details=field("recordingCheckResult");if(details) details.hidden=false;
    // Invoke immediately: a retry tap can authorize AudioContext.resume().
    let request;
    try {request=c.probe();} catch {request=Promise.reject(Error("Check failed"));}
    let timeout,cancel;
    const pending=Promise.race([Promise.resolve(request),new Promise(resolve=>{
      cancel=()=>resolve(null);
      timeout=setTimeout(()=>resolve(null),4000);
    })]).then(result=>{
      if(!alive(c) || !visible() || version!==c.checkVersion) return;
      const current=microphone(c);
      status("recordingInputStatus",current.kind==="bad" || current.kind==="warn" ? current.text :
        result?.input?.text || "麥克風已連接，但尚未確認持續音訊，請重新檢查。",
        current.kind==="bad" || current.kind==="warn" ? current.kind : result?.input?.kind || "warn");
      status("recordingConnectionStatus",result?.connection?.text || "暫時無法確認即時連線，請重新檢查。",
        result?.connection?.kind || "warn");
    }).catch(()=>{
      if(alive(c) && version===c.checkVersion)
        status("recordingConnectionStatus","檢查尚未完成，請重新檢查即時連線。","warn");
    }).finally(()=>{
      clearTimeout(timeout);
      if(c.cancelCheck===cancel) c.cancelCheck=null;
      if(c.checking===pending) c.checking=null;
      if(active===c && version===c.checkVersion && button) button.disabled=false;
    });
    c.checking=pending;c.cancelCheck=cancel;
    return pending;
  }
  function start(recorder,stream,probe) {
    stop();
    if(recorder.state==="inactive") return;
    const c=active={recorder,stream,probe,version:0,checkVersion:0,listeners:[]};
    const panel=field("recordingProtection");if(panel) panel.hidden=false;
    const details=field("recordingCheckResult");if(details) details.hidden=true;
    const button=field("checkRecording");if(button) button.disabled=false;
    for(const track of stream.getAudioTracks()) for(const kind of ["mute","unmute","ended"]) {
      const listener=()=>{if(alive(c) && visible()) void check();};
      track.addEventListener(kind,listener);c.listeners.push([track,kind,listener]);
    }
    void hold(c);
  }
  function stop() {
    const c=active;active=null;
    if(c) {
      c.checkVersion++;c.cancelCheck?.();release(c);
      for(const [track,kind,listener] of c.listeners) track.removeEventListener(kind,listener);
      c.listeners=[];
    }
    const panel=field("recordingProtection");if(panel) panel.hidden=true;
  }
  document.addEventListener("visibilitychange",()=>{
    const c=active;if(!c) return;
    if(visible()) {if(alive(c)) void check();else stop();}
    else {
      c.checkVersion++;c.cancelCheck?.();c.checking=null;release(c);
      const button=field("checkRecording");if(button) button.disabled=false;
      status("screenWakeStatus","頁面已離開前景，切回後會重新檢查。","warn");
    }
  });
  window.addEventListener("pageshow",()=>{if(active && visible()) void check();});
  window.addEventListener("pagehide",event=>{
    if(event.persisted && active) {
      active.checkVersion++;active.cancelCheck?.();active.checking=null;release(active);
      const button=field("checkRecording");if(button) button.disabled=false;
    }
    else stop();
  });
  field("checkRecording")?.addEventListener("click",()=>void check());
  return {start,stop,check};
})();
