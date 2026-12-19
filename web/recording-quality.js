"use strict";

// An independent observer. No work is inserted into the PCM/WebSocket handler.
const recordingQuality=(()=>{
  const levelLabels={quiet:"目前安靜",low:"聲音偏小",normal:"音量適中",loud:"音量過大",clipping:"可能爆音"};
  const noiseLabels={observing:"等待安靜片段",low:"估計較低",audible:"可聞背景聲",high:"背景聲偏高"};
  const echoLabels={unknown:"未判定",comparing:"正在比對",suspected:"疑似回音",uncertain:"暫無法確認","not-observed":"未見明顯回收音"};
  let active=null;
  const field=id=>document.getElementById(id);
  function text(id,value) {const el=field(id);if(el && el.textContent!==value) el.textContent=value;}
  function state(id,value,kind="neutral") {text(id,value);const el=field(id);if(el) el.dataset.kind=kind;}
  function detach(c) {
    try {c.source?.disconnect();c.analyser?.disconnect();} catch {}
    c.source=c.analyser=null;
    if(c.audio) c.audio.removeEventListener("statechange",c.contextChanged);
    if(c.own && c.audio && c.audio.state!=="closed") void c.audio.close().catch(()=>{});
  }
  function clearReference(c) {
    const p=c.reference;c.reference=null;
    if(p) {try {p.source.disconnect(p.analyser);p.analyser.disconnect();} catch {}}
    c.worker?.postMessage({kind:"reference-stop"});
    state("qualityEcho",echoLabels.unknown);
  }
  function release(c) {
    clearInterval(c.timer);c.timer=null;
    c.worker?.terminate();c.worker=null;
    clearReference(c);detach(c);
    for(const [track,kind,listener] of c.listeners) track.removeEventListener(kind,listener);
    c.listeners=[];
  }
  function unavailable(c,message,detectorFailure=true) {
    if(active!==c) return;
    release(c);
    state("qualityLevel","監測暫停");
    state("qualityNoise","未判定");state("qualityEcho","未判定");
    text("qualityHint",message+(detectorFailure ? "錄音與逐字稿照常處理。" : ""));
  }
  function attach(c,audio) {
    c.own=!audio || audio.state==="closed";
    c.audio=c.own ? new AudioContext() : audio;
    c.analyser=c.audio.createAnalyser();
    c.analyser.fftSize=Math.min(32768,2**Math.ceil(Math.log2(c.audio.sampleRate*.15)));
    c.analyser.smoothingTimeConstant=0;
    c.source=c.audio.createMediaStreamSource(c.stream);
    c.source.connect(c.analyser); // Unconnected analyser output never plays the mic.
    c.contextChanged=()=>{
      if(active!==c || !c.worker) return;
      if(c.audio.state==="closed") {
        try {detach(c);attach(c,null);c.worker.postMessage({kind:"reset"});}
        catch {unavailable(c,"品質參考暫時無法讀取。 ");}
      }
    };
    c.audio.addEventListener("statechange",c.contextChanged);
    if(c.own) void c.audio.resume().catch(()=>unavailable(c,"品質參考暫時無法啟動。 "));
  }
  function render(c,result) {
    const warn=result.level==="clipping" || result.level==="loud";
    state("qualityLevel",levelLabels[result.level],warn ? "bad" : result.level==="normal" ? "good" : "neutral");
    state("qualityNoise",noiseLabels[result.noise],result.noise==="high" ? "warn" : "neutral");
    state("qualityEcho",echoLabels[result.echo],result.echo==="suspected" ? "warn" : "neutral");
    const amount=Math.max(0,Math.min(1,(result.db+60)/60)), meter=field("qualityMeter");
    if(meter) {
      meter.setAttribute("aria-valuenow",String(Math.round(amount*100)));meter.setAttribute("aria-valuetext",levelLabels[result.level]);
      meter.dataset.kind=warn ? "bad" : result.level==="low" ? "warn" : "good";
    }
    const fill=field("qualityMeterFill");if(fill) fill.style.transform="scaleX("+amount+")";
    const hint=warn ? "聲音可能失真，請拉遠麥克風或降低輸入音量。" : result.echo==="suspected" ?
      "疑似收到喇叭播放聲，請降低喇叭音量或使用耳機，並回聽確認。" : result.noise==="high" ?
      "背景聲可能干擾人聲，請靠近麥克風或降低環境噪音。" : result.level==="low" ?
      "若正在說話，請靠近麥克風，使用自然音量。" : "品質提示僅供參考，原音持續保存。";
    text("qualityHint",hint);
  }
  function tick(c) {
    if(active!==c || !c.worker) return;
    const now=performance.now();
    if(document.visibilityState==="hidden") return;
    if(c.busy) {
      c.stats.skipped++;
      if(now-c.sentAt>1500) unavailable(c,"品質檢測回應較慢，已暫停監測。 ");
      return;
    }
    const tracks=c.stream.getAudioTracks();
    if(!tracks.length || tracks.every(t=>t.readyState==="ended")) {
      unavailable(c,"麥克風已中斷，請檢查麥克風與錄音狀態。",false);state("qualityLevel","麥克風已中斷","bad");return;
    }
    if(tracks.every(t=>t.muted || !t.enabled) || c.audio.state!=="running") {
      state("qualityLevel","暫無音訊");state("qualityNoise","未判定");state("qualityEcho","未判定");
      text("qualityHint","暫時沒有收到麥克風訊號，請檢查麥克風與錄音狀態。");return;
    }
    try {
      const samples=new Float32Array(c.analyser.fftSize);
      c.analyser.getFloatTimeDomainData(samples);
      const packet={id:++c.sequence,samples,rate:c.audio.sampleRate,
        at:c.audio.currentTime ?? now/1000}, transfer=[samples.buffer];
      if(now-c.spectrumAt>=500) {
        packet.frequencies=new Float32Array(c.analyser.frequencyBinCount);
        c.analyser.getFloatFrequencyData(packet.frequencies);
        transfer.push(packet.frequencies.buffer);c.spectrumAt=now;
      }
      const p=c.reference;
      if(p && p.audio.state==="running") {
        packet.reference=new Float32Array(p.analyser.fftSize);
        p.analyser.getFloatTimeDomainData(packet.reference);
        packet.referenceRate=p.audio.sampleRate;transfer.push(packet.reference.buffer);
      }
      c.worker.postMessage(packet,transfer);c.busy=true;c.sentAt=now;c.inflight=packet.id;
      const cost=performance.now()-now;
      c.stats.frames++;c.stats.mainMs+=cost;c.stats.maxMainMs=Math.max(c.stats.maxMainMs,cost);
    } catch {unavailable(c,"品質參考暫時無法讀取。 ");}
  }
  function start(stream,audio) {
    stop();
    const panel=field("recordingQuality");if(!panel) return;
    panel.hidden=false;
    const c=active={stream,listeners:[],spectrumAt:-Infinity,busy:false,sequence:0,
      stats:{frames:0,responses:0,skipped:0,mainMs:0,maxMainMs:0,workerMs:0,maxWorkerMs:0}};
    state("qualityLevel","正在讀取");state("qualityNoise","等待安靜片段");state("qualityEcho","未判定");
    text("qualityHint","正在觀察收音；請自然說話，不需要等待檢測完成。");
    try {
      c.worker=new Worker("/static/quality-worker.js?v=SX-261218-02");
      c.worker.onerror=event=>{event?.preventDefault?.();unavailable(c,"此瀏覽器暫時無法提供品質參考。 ");};
      c.worker.onmessage=event=>{
        if(active!==c || !c.worker || event.data.id!==c.inflight) return;
        c.busy=false;
        if(event.data.failed) return unavailable(c,"品質檢測暫時無法完成。 ");
        c.stats.responses++;c.stats.workerMs+=event.data.workerMs || 0;
        c.stats.echoEvidence=event.data.echoEvidence;
        c.stats.maxWorkerMs=Math.max(c.stats.maxWorkerMs,event.data.workerMs || 0);
        render(c,event.data);
      };
      attach(c,audio);
      for(const track of stream.getAudioTracks()) for(const kind of ["mute","unmute","ended"]) {
        const listener=()=>tick(c);track.addEventListener(kind,listener);c.listeners.push([track,kind,listener]);
      }
      c.timer=setInterval(()=>tick(c),125);
    } catch {unavailable(c,"此瀏覽器暫時無法提供品質參考。 ");}
  }
  function reference(source,audio) {
    const c=active;if(!c?.worker || audio!==c.audio) return ()=>{};
    try {
      clearReference(c);
      const analyser=audio.createAnalyser();
      analyser.fftSize=Math.min(32768,2**Math.ceil(Math.log2(audio.sampleRate*.15)));
      source.connect(analyser);
      const p=c.reference={source,audio,analyser};
      return ()=>{if(active===c && c.reference===p) clearReference(c);};
    } catch {return ()=>{};}
  }
  function stop() {
    const c=active;active=null;
    if(c) release(c);
    const panel=field("recordingQuality");if(panel) panel.hidden=true;
    const fill=field("qualityMeterFill");if(fill) fill.style.transform="scaleX(0)";
  }
  document.addEventListener("visibilitychange",()=>{
    if(!active) return;
    if(document.visibilityState==="hidden") {
      text("qualityHint","分頁在背景，品質畫面暫停更新；請保持螢幕開啟以穩定錄音。");
    } else {
      active.worker?.postMessage({kind:"reset"});active.spectrumAt=-Infinity;
      active.busy=false;active.inflight=null;
    }
  });
  window.addEventListener("pagehide",stop);
  return {start,stop,reference,stats:()=>active ? {...active.stats} : null};
})();
