const $ = id => document.getElementById(id);
const icons = {
  mic:'M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0z M5 11a7 7 0 0 0 14 0 M12 18v4 M9 22h6',
  file:'M5 2h10l4 4v16H5z M14 2v5h5 M9 12h6 M9 16h4',
  star:'M10 4Q11 13 19 13 11 14 10 22 9 14 1 13 9 12 10 4z M19 2v6 M16 5h6',
  info:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 11v6 M12 7v.5',
  shield:'M12 2L4 5v6q0 7 8 11 8-4 8-11V5z M8 12l3 3 5-6',
  download:'M12 3v12 M7 10l5 5 5-5 M4 16v5h16v-5',
  copy:'M8 8h12v13H8z M4 15V3h11',
};
for(const el of document.querySelectorAll('[data-icon]')){
  el.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" aria-hidden="true"><path d="'+icons[el.dataset.icon]+'"/></svg>';
}
const micLabel = $('record').innerHTML;
const wave = $('wave').getContext('2d');
let current, summaryTab = false, dirty = false;
function draw(volume=0){
  wave.clearRect(0,0,720,160);
  wave.fillStyle = '#8ce7c8';
  for(let i=0;i<90;i++){
    const height=4+Math.pow(Math.sin(i/90*Math.PI),2)*(volume?Math.random()*Math.min(151,volume*540):Math.abs(Math.sin(i*.36)*Math.cos(i*.08))*76);
    wave.globalAlpha = .36+height/185;
    wave.beginPath(); wave.roundRect(i*8+1,80-height/2,4,height,3); wave.fill();
  }
}
draw();
function alertUser(text=''){
  $('alert').hidden=!text;
  $('alert').textContent=text;
}
function select(summary){
  summaryTab=summary;
  $('summaryPanel').hidden=!summary;
  $('textPanel').hidden=summary;
  for(const id of ['showText','showSummary']){
    const active=summary===(id==='showSummary');
    $(id).classList.toggle('selected',active);
    $(id).setAttribute('aria-pressed',String(active));
  }
  update();
}
function output(){
  if(summaryTab) return $('answer').textContent;
  if(!$('editor').hidden) return $('editor').value;
  return $('final').textContent + $('partial').textContent;
}
function update(){
  const content=output().trim();
  $('count').textContent=Array.from(content).length+' 字';
  $('export').disabled=$('copy').disabled=!content;
  const n=Array.from($('editor').value.trim()).length;
  const exhausted=current?.jobs>=3;
  $('generate').disabled=!current?.done || !current?.online || current.busy || !n || n>8000 || exhausted;
  if(current?.done && !current.busy && current.online){
    $('jobHint').textContent=exhausted?'本場三次摘要已用完，請匯出文字。':
      n>8000 ? '超過 8,000 字，請先匯出全文，再縮短逐字稿。' :
      n>4000 ? '將依逐字稿順序分段整理，請保持此頁開啟。' :
      n ? '以目前校對的文字產生摘要，請保持此頁開啟。' : '請先在逐字稿輸入內容。';
  }
}
function lock(value){
  for(const id of ['asr','code','source']) $(id).disabled=value;
}
function reset(){
  for(const id of ['final','partial','answer']) $(id).textContent='';
  $('editor').value='';
  for(const id of ['editor','live','answer','listen']) $(id).hidden=true;
  $('empty').hidden=$('summaryInfo').hidden=false;
  $('job').textContent='錄音後產生摘要';
  $('jobHint').textContent='結束辨識並校對逐字稿後，即可交由地端模型整理。';
  $('emptyTitle').textContent=current.online?'正在聆聽':'只錄製原音';
  $('emptyHint').textContent=current.online?'辨識到語音後，文字會顯示在這裡。':'即時字幕已關閉，結束後可下載錄音。';
  $('timer').textContent='00:00:00';
  $('state').textContent=current.online?'即時辨識中':'僅錄音';
  $('pause').hidden=false;
  $('pause').textContent='暫停';
  $('record').className='primary stop';
  $('record').textContent='■　結束錄音';
  $('record').disabled=false;
  $('mode').textContent='錄音中';
  $('recordHint').textContent='請勿關閉分頁或鎖定螢幕';
  document.body.classList.add('active');
  select(false);
}
function enableNew(){
  lock(false);
  $('record').className='primary';
  $('record').innerHTML=micLabel;
  $('record').disabled=false;
  document.body.classList.remove('active');
  update();
}
function edit(s){
  if(current!==s || s.editing) return;
  s.editing=true;
  clearTimeout(s.timeout);
  $('editor').value=$('final').textContent + $('partial').textContent +
    (s.lostAt ? '\n【'+s.lostAt+' 字幕中斷，請對照原音補記】' : '');
  $('empty').hidden=$('live').hidden=true;
  $('editor').hidden=false;
  $('state').textContent=s.done?'可校對逐字稿':'可手動補記';
  $('job').textContent=s.done?'整理會議重點':'此場未完成即時辨識';
  if(!s.done) $('jobHint').textContent='可下載原音和現有文字，這場無法產生摘要。';
  enableNew();
}
function offline(s){
  if(!s.online || current!==s) return;
  s.online=false;
  s.socket.close();
  if(!s.done){
    if(!s.stopping) tick(s);
    s.lostAt=$('timer').textContent;
  }
  if(s.stopping && !s.done) edit(s);
  if(s.done){
    $('job').textContent='摘要連線已結束';
    $('jobHint').textContent='逐字稿仍在此頁，請先匯出保存。';
    if(s.busy){ s.busy=false; $('editor').readOnly=false; enableNew(); }
    if(!$('answer').textContent) alertUser('與地端的連線已結束。可下載原音與逐字稿。');
  }else{
    $('state').textContent='字幕中斷';
    const hint=s.stopping?'字幕未完整定稿，請下載原音核對。':
      s.paused?'字幕已斷線，錄音目前暫停。繼續後只錄原音。':'字幕已斷線，原音仍在本機錄製。結束後請下載保存。';
    alertUser(s.lostAt+' '+hint);
    $('recordHint').textContent=hint;
  }
  update();
}
function event(s,msg){
  if(current!==s || !s.online) return;
  switch(msg.type){
    case 'partial':
    case 'final':
      $('empty').hidden=true;
      $('live').hidden=false;
      if(msg.type==='final'){
        $('final').textContent+=msg.text+'\n';
        $('partial').textContent='';
      }else $('partial').textContent=msg.text;
      $('live').scrollTop=$('live').scrollHeight;
      break;
    case 'done': s.done=true; edit(s); break;
    case 'queued':
    case 'running':
      $('job').textContent=(msg.type==='queued'?'等待中':'處理中')+
        (msg.total>1?' · 第 '+msg.part+' / '+msg.total+' 段':'');
      break;
    case 'completed':
    case 'failed':
      s.busy=false;
      $('editor').readOnly=false;
      if(msg.type==='completed'){
        $('summaryInfo').hidden=true;
        $('answer').hidden=false;
        $('answer').textContent=msg.text;
        $('state').textContent='摘要已完成，請核對';
      }else{
        $('job').textContent='摘要產生失敗';
        $('state').textContent='摘要失敗';
      }
      enableNew(); break;
    default: offline(s);
  }
  update();
}
function connect(s){
  return new Promise((resolve,reject)=>{
    const ws=s.socket=new WebSocket('/api/beta/live');
    const timer=setTimeout(()=>ws.close(),10000);
    ws.onopen=()=>ws.send($('code').value.trim());
    ws.onmessage=e=>{
      const msg=JSON.parse(e.data);
      if(msg.type==='ready'){
        clearTimeout(timer); s.online=true; resolve();
      }else event(s,msg);
    };
    ws.onclose=e=>{
      clearTimeout(timer);
      if(s.online) offline(s);
      else {
        const error=new Error(({4403:'試用碼不正確。',4409:'此試用碼已有一場即時字幕。',4429:'即時字幕額滿。',4503:'地端模型目前離線。'})[e.code] || '無法連上即時字幕。');
        error.offerLocal=true;
        reject(error);
      }
    };
  });
}
function tick(s){
  const seconds=Math.floor((s.elapsed+(s.paused?0:performance.now()-s.started))/1000);
  $('timer').textContent=[Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(n=>String(n).padStart(2,'0')).join(':');
  if(!s.paused){
    s.analyser.getFloatTimeDomainData(s.samples);
    draw(Math.max(.01,...s.samples));
  }
}
async function devices(){
  const choices=await navigator.mediaDevices.enumerateDevices();
  const source=$('source'), prev=source.value;
  source.length=1;
  for(const d of choices.filter(d=>d.kind==='audioinput'&&d.deviceId&&d.deviceId!=='default')){
    source.add(new Option(d.label||'麥克風 '+source.length,d.deviceId));
  }
  if([...source.options].some(o=>o.value===prev)) source.value=prev;
}
async function start(onlyLocal=false){
  alertUser();
  const asr=!onlyLocal && $('asr').checked;
  if(asr && !$('code').value.trim()){
    alertUser('請輸入試用碼。只想錄音時可取消勾選即時字幕。');
    $('code').focus(); return;
  }
  if(dirty && !confirm('開始新錄音將清除此頁上一場的原音和文字。已下載保存，確定繼續？')) return;
  $('localOnly').hidden=true;
  const s={parts:[],elapsed:0,online:false,jobs:0};
  $('record').disabled=true;
  lock(true);
  try{
    s.ctx=new AudioContext();
    await s.ctx.resume();
    const device=$('source').value;
    s.stream=await navigator.mediaDevices.getUserMedia({audio:device?{deviceId:{exact:device}}:true});
    devices().catch(()=>{});
    const src=s.ctx.createMediaStreamSource(s.stream);
    s.analyser=s.ctx.createAnalyser();
    s.analyser.fftSize=512;
    s.samples=new Float32Array(512);
    src.connect(s.analyser);
    s.rec=new MediaRecorder(s.stream);
    s.rec.ondataavailable=e=>{if(e.data.size) s.parts.push(e.data);};
    s.rec.onstop=()=>archive(s);
    s.rec.onerror=()=>{alertUser('錄音裝置異常，請檢查已錄製的檔案。');stop(s);};
    if(asr){
      await s.ctx.audioWorklet.addModule('/pcm.js');
      s.pcm=new AudioWorkletNode(s.ctx,'meeting-pcm');
      s.pcm.port.onmessage=e=>{
        if(!s.online || s.socket.readyState!==WebSocket.OPEN) return;
        if(e.data===null) {s.socket.send('{"type":"end"}'); s.ctx.close(); return;}
        if(s.socket.bufferedAmount>96000) return offline(s);
        if(!s.paused) s.socket.send(e.data);
      };
      await connect(s);
      src.connect(s.pcm).connect(s.ctx.destination);
    }
    if(!s.stream.active) throw new Error('麥克風未連線。');
    s.rec.start(1000);
    current?.socket?.close();
    if(current?.url) URL.revokeObjectURL(current.url);
    current=s;
    dirty=true;
    s.started=performance.now();
    reset();
    s.stream.getAudioTracks()[0].onended=()=>{if(!s.stopping){alertUser('麥克風已中斷，請下載已錄製的部分。');stop(s);}};
    s.interval=setInterval(()=>tick(s),100);
    s.keep=setInterval(()=>{
      if(s.paused && s.online && s.socket.readyState===WebSocket.OPEN) s.socket.send('{"type":"paused"}');
    },15000);
  }catch(e){
    s.socket?.close();
    s.stream?.getTracks().forEach(t=>t.stop());
    s.ctx?.close();
    enableNew();
    if(e.offerLocal){
      $('localOnly').hidden=false;
      $('recordHint').textContent=e.message+' 尚未開始錄音。';
      alertUser(e.message+' 可改為只錄原音，結束後請下載。');
    }else alertUser('無法啟動錄音，請確認麥克風權限及瀏覽器支援。');
  }
}
function stop(s){
  if(current!==s || s.stopping) return;
  s.stopping=true;
  clearInterval(s.interval);
  clearInterval(s.keep);
  tick(s); draw();
  $('pause').hidden=true;
  $('record').disabled=true;
  $('record').textContent='正在結束…';
  $('mode').textContent='錄音結束';
  $('recordHint').textContent='離開頁面前請下載原音';
  if(s.rec.state!=='inactive') s.rec.stop();
  s.stream.getTracks().forEach(t=>t.stop());
  if(s.online){
    $('state').textContent='正在定稿';
    s.pcm.port.postMessage('finish');
    s.timeout=setTimeout(()=>{offline(s);if(s.ctx.state!=='closed') s.ctx.close();},12000);
  }else{
    s.ctx.close();
    edit(s);
    if(s.lostAt) alertUser(s.lostAt+' 字幕中斷，錄音已結束。請下載原音核對。');
  }
}
function archive(s){
  if(s!==current) return;
  if(!s.stopping) stop(s);
  if(!s.parts.length) return alertUser('未取得錄音資料，請保留現有文字。');
  const blob=new Blob(s.parts,{type:s.rec.mimeType});
  s.url=URL.createObjectURL(blob);
  s.parts=[];
  $('audio').src=$('save').href=s.url;
  $('save').download='聲緒-'+Date.now()+(/mp4/.test(blob.type)?'.m4a':/ogg/.test(blob.type)?'.ogg':'.webm');
  $('listen').hidden=false;
}
$('record').onclick=()=>current&&!current.stopping?stop(current):start();
$('localOnly').onclick=()=>start(true);
$('pause').onclick=()=>{
  const s=current;
  if(s.paused){s.rec.resume();s.started=performance.now();}
  else{s.rec.pause();s.elapsed+=performance.now()-s.started;draw();}
  s.paused=!s.paused;
  $('pause').textContent=s.paused?'繼續':'暫停';
  $('mode').textContent=s.paused?'已暫停':'錄音中';
};
$('editor').oninput=()=>{
  if($('answer').textContent){
    $('answer').textContent='';
    $('answer').hidden=true;
    $('summaryInfo').hidden=false;
    $('job').textContent='逐字稿已修改，請重新產生摘要';
    $('state').textContent='已編輯';
  }
  update();
};
$('generate').onclick=()=>{
  if(current.socket.readyState!==WebSocket.OPEN) return offline(current);
  current.busy=true;
  current.jobs++;
  $('editor').readOnly=true;
  $('record').disabled=true;
  $('job').textContent='等待中';
  $('jobHint').textContent='完成前請勿離開頁面。';
  current.socket.send(JSON.stringify({type:'summary',text:$('editor').value.trim()}));
  update();
};
$('showText').onclick=()=>select(false);
$('showSummary').onclick=()=>select(true);
$('copy').onclick=async()=>{
  try{await navigator.clipboard.writeText(output());$('state').textContent='已複製';}
  catch{alertUser('瀏覽器未允許複製，請改用匯出。');}
};
$('export').onclick=()=>{
  const link=document.createElement('a');
  link.href=URL.createObjectURL(new Blob(['\uFEFF',output()],{type:'text/plain;charset=utf-8'}));
  link.download='聲緒-'+(summaryTab?'摘要':'逐字稿')+'-'+Date.now()+'.txt';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),5000);
};
$('help').onclick=()=>$('guide').showModal();
$('asr').onchange=()=>{
  $('localOnly').hidden=true;
  if(!current) $('recordHint').textContent='開始後請保持頁面開啟';
  $('access').hidden=!$('asr').checked;
  $('privacy').textContent=$('asr').checked?'音訊經 Beta 站轉送至 Mac mini 辨識。原音僅暫存在此分頁。':'只在本機錄音，沒有即時字幕及摘要。';
  if(!current) alertUser();
};
window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue=true;}});
async function health(){
  let online=false;
  try{online=(await (await fetch('/health')).json()).asr;}catch{}
  $('health').textContent=online?'地端已連線':'地端未連線';
  $('health').classList.toggle('online',online);
}
health(); setInterval(health,30000);
devices().catch(()=>{});
