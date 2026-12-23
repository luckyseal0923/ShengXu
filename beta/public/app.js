import {unlock,wav} from './vault.js';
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
let current, summaryTab=false, switching=false;
const formatTime=ms=>{
  const n=Math.floor(ms/1000);
  return [Math.floor(n/3600),Math.floor(n/60)%60,n%60].map(v=>String(v).padStart(2,'0')).join(':');
};
const label=date=>new Date(date).toLocaleString('zh-TW',{hour12:false});
const running=s=>s && !s.stopping;
const elapsed=s=>s.elapsed+(s.paused||s.stopping?0:performance.now()-s.started);
const active=s=>current===s && !s.closed;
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

function controls(){
  const s=current;
  const capturing=running(s);
  const blocked=switching || capturing || s?.busy || s?.repairing || s?.finishing;
  for(const id of ['history','rename','leave','source','asr','code','pass','localOnly']) $(id).disabled=!!blocked;
  $('session').hidden=!s;
  $('prior').hidden=!s?.prior;
  $('record').disabled=!!(switching || s?.busy || (!capturing && (s?.repairing || s?.finishing)));
  $('pause').hidden=!capturing;
  document.body.classList.toggle('active',!!capturing);
  $('record').className=capturing?'primary stop':'primary';
  if(capturing) $('record').textContent='■　結束錄音';
  else $('record').innerHTML=micLabel;
  $('editor').readOnly=!!(s?.busy||s?.repairing||s?.finishing);
  $('repair').hidden=!s || (!s.repairing && (capturing || s.finishing || s.done || !s.raw.length));
  $('retry').hidden=!!s?.repairing;
  $('cancel').hidden=!s?.repairing;
  $('retry').disabled=!!blocked;
  if(s && !s.repairing) $('progress').textContent=s.asr?'可用已保存的錄音重新補轉':'手動補轉才會送往地端辨識';
  update();
}
function showSave(s,text,bad=false){
  if(!active(s)) return;
  $('saved').textContent=text;
  $('saved').classList.toggle('warn',bad);
}
function snapshot(s){
  return {id:s.id,title:s.title,date:s.date,duration:Math.floor(elapsed(s)),type:s.type,
    audio:s.audio.length,pcm:s.raw.length,text:s.text,summary:s.summary,complete:s.done,
    finished:s.archived,recovered:s.recovered,asr:s.asr,prior:s.prior,lost:s.lost,jobs:s.jobs};
}
function persist(s){
  if(!active(s) || s.failed) return;
  const meta=snapshot(s), packets=[];
  for(const [kind,parts] of [['pcm',s.raw],['audio',s.audio]]){
    while(s.scheduled[kind]<parts.length){
      const index=s.scheduled[kind]++;
      packets.push({kind,index,data:parts[index]});
    }
  }
  s.pending++;
  s.writes=s.writes.then(async()=>{
    if(s.failed) return;
    await s.vault.write(meta,packets);
    if(!running(s) && !s.finishing && s.pending===1) showSave(s,'已加密保存於本機');
    else showSave(s,'本機已保存 · '+formatTime(meta.duration));
  }).catch(()=>{
    s.failed=true;
    showSave(s,'保存失敗 · 請勿離開，請先下載原音和文字',true);
    if(active(s)) alertUser('本機儲存空間不足或無法寫入。此後的內容可能無法復原，結束後請立即下載。');
  }).finally(()=>s.pending--);
}
function session(vault,release,meta){
  return {id:meta.id,title:meta.title,date:meta.date,asr:meta.asr,elapsed:meta.duration||0,
    type:meta.type,archived:!!meta.finished,recovered:!!meta.recovered,text:meta.text||'',summary:meta.summary||'',
    prior:meta.prior||'',lost:meta.lost||'',jobs:meta.jobs||0,done:!!meta.complete,
    raw:[],audio:[],tail:[],scheduled:{pcm:meta.pcm||0,audio:meta.audio||0},
    vault,release,writes:Promise.resolve(),pending:0,online:false,retries:0,attempt:0};
}
function showArchive(s){
  if(!active(s)) return;
  if(s.url) URL.revokeObjectURL(s.url);
  const original=s.audio.length && (s.archived || !s.raw.length);
  const file=original?new Blob(s.audio,{type:s.type}):wav(s.raw);
  if(!s.audio.length && !s.raw.length) return;
  s.url=URL.createObjectURL(file);
  $('audio').src=$('save').href=s.url;
  $('save').download='聲緒-'+s.date+(!original?'.wav':/mp4/.test(s.type)?'.m4a':/ogg/.test(s.type)?'.ogg':'.webm');
  $('listen').hidden=false;
}
function resetPanels(){
  for(const id of ['final','partial','answer','saved','state']) $(id).textContent='';
  $('editor').value='';
  for(const id of ['editor','live','answer','listen','repair','localOnly']) $(id).hidden=true;
  $('empty').hidden=$('summaryInfo').hidden=false;
  $('timer').textContent='00:00:00';
  $('job').textContent='錄音後產生摘要';
  $('jobHint').textContent='結束辨識並校對逐字稿後，即可交由地端模型整理。';
  $('mode').textContent='準備錄音';
  $('recordHint').textContent='開始後請保持頁面開啟';
  $('emptyTitle').textContent='準備好聽你說話';
  $('emptyHint').textContent='開始錄音後，即時字幕會顯示在這裡。';
  $('saved').classList.remove('warn');
  alertUser();
  select(false);
}
async function leave(){
  const s=current;
  if(s){
    await s.writes;
    if(s.failed && !confirm('有資料未能保存。離開將失去未保存的部分，確定已下載？')) return false;
    s.closed=true;
    detach(s);
    clearInterval(s.keep);
    await s.writes;
    s.release();
    $('audio').pause();
    $('audio').removeAttribute('src');
    $('audio').load();
    $('save').removeAttribute('href');
    if(s.url) URL.revokeObjectURL(s.url);
  }
  current=null;
  resetPanels();
  controls();
  return true;
}
function edit(s){
  if(!active(s) || running(s) || s.finishing) return;
  $('empty').hidden=$('live').hidden=true;
  $('editor').hidden=false;
  $('editor').value=s.text;
  $('mode').textContent=s.archived?'錄音結束':'已復原';
  $('recordHint').textContent='請另行下載重要錄音';
  $('state').textContent=s.done?'可校對逐字稿':'可手動補記';
  if(s.summary){
    $('summaryInfo').hidden=true;
    $('answer').hidden=false;
    $('answer').textContent=s.summary;
  }else{
    $('summaryInfo').hidden=false;
    $('job').textContent=s.done && s.online?'整理會議重點':'尚未產生摘要';
    $('jobHint').textContent=s.done?'原連線已結束，仍可校對並下載逐字稿。':'補轉完成後可產生摘要。';
  }
  controls();
}
function renderLive(s){
  $('empty').hidden=true;
  $('live').hidden=false;
  $('final').textContent=s.final;
  $('partial').textContent=s.partial;
  $('live').scrollTop=$('live').scrollHeight;
  update();
}
function detach(s){
  s.attempt++;
  s.online=false;
  clearTimeout(s.retry);
  clearTimeout(s.endTimer);
  clearTimeout(s.handshake);
  clearInterval(s.pump);
  s.socket?.close();
}
function abandon(s,hint){
  if(!active(s)) return;
  detach(s);
  s.repairing=false;
  s.cancelled=true;
  if(s.archived) s.finishing=false;
  $('state').textContent='等待補轉';
  alertUser(hint);
  persist(s);
  edit(s); controls();
}
function disconnected(s,code){
  if(!active(s)) return;
  detach(s);
  if(s.done){
    s.busy=false;
    edit(s);
    if(!s.summary) alertUser('摘要連線已結束，逐字稿和原音仍可查閱。');
    return;
  }
  if(!s.lost) s.lost=formatTime(elapsed(s));
  const hint=running(s)?(s.paused?'錄音已暫停':'原音持續錄製'):'已結束收音';
  $('state').textContent='字幕中斷';
  $('recordHint').textContent=s.lost+' 字幕中斷 · '+hint;
  if(code===4403 || s.retries>=6 || !s.secret){
    return abandon(s,code===4403?'試用碼不正確，請重新補轉。':'暫時無法補轉。'+hint+'，稍後可在歷史紀錄手動重試。');
  }
  s.repairing=true;
  const next=[1,2,4,8,16,30][s.retries++];
  $('progress').textContent='第 '+s.retries+' 次重連 · '+next+' 秒後重試';
  alertUser(s.lost+' 字幕連線中斷。'+hint+'，將從頭補轉並保留原稿直到完成。');
  controls();
  persist(s);
  s.retry=setTimeout(()=>replay(s),next*1000);
}
function sendEnd(s){
  if(s.ended || !s.online) return;
  s.ended=true;
  clearInterval(s.pump);
  if(s.socket.readyState!==WebSocket.OPEN) return disconnected(s);
  s.socket.send('{"type":"end"}');
  s.endTimer=setTimeout(()=>disconnected(s),18000);
}
function receive(s,msg){
  switch(msg.type){
    case 'partial':
    case 'final':
      if(msg.type==='final'){s.final+=msg.text+'\n';s.partial='';}
      else s.partial=msg.text;
      if(!s.repairing){
        s.text=s.final+s.partial;
        if(msg.type==='final') persist(s);
      }
      if(running(s) && (!s.repairing || s.caught)) renderLive(s);
      break;
    case 'done':
      if(!s.ended) return disconnected(s);
      clearTimeout(s.endTimer);
      if(s.repairing && !s.final.trim() && s.text.trim()) return abandon(s,'補轉沒有辨識到文字，已保留原稿。');
      if(s.repairing && s.text && s.text!==s.final) s.prior=s.text;
      s.text=s.final;
      s.done=true;
      s.lost='';
      s.repairing=false;
      if(s.archived || !s.rec) s.finishing=false;
      alertUser();
      persist(s);
      edit(s);
      break;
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
        $('answer').textContent=s.summary=msg.text;
        $('state').textContent='摘要已完成，請核對';
      }else{
        $('job').textContent='摘要產生失敗';
        $('state').textContent='摘要失敗';
      }
      persist(s); controls(); break;
    default: disconnected(s);
  }
  update();
}

function connect(s,repair){
  const token=++s.attempt;
  s.ended=false;
  s.final=s.partial='';
  s.caught=false;
  return new Promise((resolve,reject)=>{
    const ws=s.socket=new WebSocket('/api/beta/live');
    let ready=false;
    s.handshake=setTimeout(()=>ws.close(),10000);
    ws.onopen=()=>{if(token===s.attempt) ws.send(s.secret);};
    ws.onmessage=e=>{
      if(token!==s.attempt) return;
      const msg=JSON.parse(e.data);
      if(msg.type==='ready'){
        clearTimeout(s.handshake);
        ready=s.online=true;
        if(repair) ws.send('{"type":"catchup"}');
        resolve();
      }else if(active(s)) receive(s,msg);
    };
    ws.onclose=e=>{
      if(token!==s.attempt) return;
      clearTimeout(s.handshake);
      if(ready && !active(s)) s.online=false;
      else if(ready) disconnected(s,e.code);
      else{
        const error=new Error(({4403:'試用碼不正確。',4409:'此試用碼正在其他分頁使用。',4429:'即時字幕額滿。',4503:'地端模型離線。'})[e.code]||'無法連上即時字幕。');
        error.status=e.code;
        error.offerLocal=true;
        reject(error);
      }
    };
  });
}
async function replay(s){
  if(!active(s) || !s.repairing) return;
  clearTimeout(s.retry);
  $('progress').textContent='連接地端模型中…';
  try{await connect(s,true);}
  catch(e){return disconnected(s,e.status);}
  const token=s.attempt;
  let block=0,offset=0,bytes=null,sent=0,working=false;
  const valid=()=>active(s) && token===s.attempt && s.online;
  s.pump=setInterval(async()=>{
    if(!valid() || working) return;
    if(s.socket.readyState!==WebSocket.OPEN || s.socket.bufferedAmount>96000) return disconnected(s);
    if(block===s.raw.length){
      s.caught=true;
      if(s.pcmFinished){
        $('progress').textContent='已補送全部音訊，等待定稿';
        sendEnd(s);
      }else $('progress').textContent='已追上錄音 · 結束後合併定稿';
      return;
    }
    working=true;
    try{
      if(!bytes) bytes=await s.raw[block].arrayBuffer();
      if(!valid()) return;
      const frame=bytes.slice(offset,offset+6400);
      s.socket.send(frame);
      sent+=frame.byteLength;
      offset+=frame.byteLength;
      if(offset===bytes.byteLength){offset=0;block++;bytes=null;}
      $('progress').textContent='補轉中 · 已送出 '+formatTime(sent/32)+' / '+formatTime(s.pcmSize/32);
    }catch{if(valid()) disconnected(s);}
    finally{working=false;}
  },80);
}
function flushPCM(s){
  if(!s.tail.length) return;
  s.raw.push(new Blob(s.tail));
  s.tail=[];
  persist(s);
}
function input(s,buffer){
  if(!active(s) || s.pcmFinished) return;
  if(buffer===null){
    flushPCM(s);
    s.pcmFinished=true;
    s.ctx.close().catch(()=>{});
    if(s.online && !s.repairing) sendEnd(s);
    finalize(s);
    return;
  }
  if(s.paused) return;
  s.tail.push(buffer);
  s.pcmSize+=buffer.byteLength;
  if(s.tail.length===10) flushPCM(s);
  if(s.online && !s.repairing){
    if(s.socket.readyState!==WebSocket.OPEN || s.socket.bufferedAmount>96000) return disconnected(s);
    s.socket.send(buffer);
  }
}
function finalize(s){
  if(!active(s) || !s.pcmFinished || !s.recFinished || s.archived) return;
  clearTimeout(s.drain);
  s.archived=true;
  showArchive(s);
  persist(s);
  if(!s.online || s.done || s.repairing){
    s.finishing=false;
    edit(s);
  }
  if(!s.audio.length && !s.raw.length) alertUser('沒有取得音訊，請檢查麥克風。');
  else if(s.lost && !s.repairing) alertUser(s.lost+' 字幕中斷，錄音已結束，可手動補轉。');
}
function tick(s){
  $('timer').textContent=formatTime(elapsed(s));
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
  if(switching || running(current)) return;
  const asr=!onlyLocal && $('asr').checked;
  const field=$($('asr').checked?'code':'pass');
  const secret=field.value.trim();
  if(secret.length<8){
    alertUser('請先輸入試用碼，或取消勾選字幕並自訂至少 8 字的本機密碼。');
    field.focus();return;
  }
  switching=true;
  controls();
  alertUser();
  $('localOnly').hidden=true;
  let s,release,ctx,stream,prepared=false;
  try{
    ctx=new AudioContext();
    await ctx.resume();
    const vault=await unlock(secret);
    const id=crypto.randomUUID();
    release=await vault.acquire(id);
    const date=Date.now();
    s=session(vault,release,{id,date,asr,title:'錄音 '+label(date)});
    s.secret=asr?secret:'';
    s.pcmSize=0;
    s.ctx=ctx;
    await ctx.audioWorklet.addModule('/pcm.js');
    const device=$('source').value;
    stream=s.stream=await navigator.mediaDevices.getUserMedia({audio:device?{deviceId:{exact:device}}:true});
    devices().catch(()=>{});
    const src=ctx.createMediaStreamSource(stream);
    s.analyser=ctx.createAnalyser();
    s.analyser.fftSize=512;
    s.samples=new Float32Array(512);
    src.connect(s.analyser);
    s.rec=new MediaRecorder(stream);
    s.rec.ondataavailable=e=>{
      if(!active(s) || !e.data.size) return;
      s.type=e.data.type||s.rec.mimeType;
      s.audio.push(e.data);
      persist(s);
    };
    s.rec.onstop=()=>{
      if(!active(s)) return;
      s.recFinished=true;
      if(!s.stopping) stop(s);
      finalize(s);
    };
    s.rec.onerror=()=>{alertUser('錄音裝置異常，請檢查已保存的片段。');stop(s);};
    s.pcm=new AudioWorkletNode(ctx,'meeting-pcm');
    s.pcm.port.onmessage=e=>input(s,e.data);
    s.pcm.onprocessorerror=()=>{stop(s);alertUser('音訊處理中斷，請檢查原音。');};
    if(asr) await connect(s,false);
    if(!stream.active) throw new Error('麥克風未連線。');
    // Confirm storage works before discarding the previous view or starting capture.
    await vault.write({...snapshot(s),duration:0});
    prepared=true;
    if(!await leave()) return;
    if(asr && !s.online) throw new Error('字幕服務未就緒。');
    s.rec.start(1000);
    s.started=performance.now();
    src.connect(s.pcm).connect(ctx.destination);
    current=s;
    $('mode').textContent='錄音中';
    $('pause').textContent='暫停';
    $('sessionName').textContent=s.title;
    $('recordHint').textContent='請保持頁面開啟，避免鎖屏';
    $('state').textContent=asr?'即時辨識中':'僅錄音';
    $('emptyTitle').textContent=asr?'正在聆聽':'只錄製原音';
    $('emptyHint').textContent=asr?'辨識到語音後，文字會顯示在這裡。':'結束後可在本機歷史紀錄找到錄音。';
    showSave(s,'正在加密保存…');
    stream.getAudioTracks()[0].onended=()=>{
      if(active(s) && !s.stopping){stop(s);alertUser('麥克風已中斷，請檢查保存的原音。');}
    };
    s.interval=setInterval(()=>tick(s),100);
    s.keep=setInterval(()=>{
      if(s.paused && s.online && s.socket.readyState===WebSocket.OPEN) s.socket.send('{"type":"paused"}');
    },15000);
  }catch(e){
    if(e.offerLocal){
      $('localOnly').hidden=false;
      $('recordHint').textContent=e.message+' 尚未開始錄音。';
      alertUser(e.message+' 可改為只錄原音，使用同一組試用碼保存。');
    }else alertUser('未開始錄音。請檢查麥克風權限、瀏覽器支援與儲存空間。');
  }finally{
    if(!s || current!==s){
      if(s) detach(s);
      stream?.getTracks().forEach(t=>t.stop());
      ctx?.close().catch(()=>{});
      release?.();
      if(prepared) await s.vault.remove(s.id).catch(()=>{});
    }
    switching=false;
    controls();
  }
}
function stop(s){
  if(!active(s) || s.stopping) return;
  s.elapsed=elapsed(s);
  s.stopping=s.finishing=true;
  clearInterval(s.interval);
  clearInterval(s.keep);
  tick(s);draw();
  $('mode').textContent='錄音結束';
  $('recordHint').textContent='等待保存最後一段錄音';
  $('state').textContent='正在定稿';
  controls();
  if(s.rec.state!=='inactive') s.rec.stop();
  s.pcm.port.postMessage('finish');
  s.stream.getTracks().forEach(t=>t.stop());
  s.drain=setTimeout(()=>{
    if(!s.pcmFinished) input(s,null);
    if(!s.recFinished){
      s.recFinished=true;
      finalize(s);
      alertUser('裝置未回報錄音結束，請核對錄音尾段。');
    }
  },3000);
}

function libraryStatus(message,bad=false){
  $('libraryStatus').textContent=message;
  $('libraryStatus').classList.toggle('warn',bad);
}
let library,entries=[],credential='';
function action(text,fn,css=''){
  const button=document.createElement('button');
  button.textContent=text;
  button.className=css;
  button.onclick=async()=>{
    if(switching) return;
    button.disabled=true;
    try{await fn();}
    catch(e){libraryStatus(e.name==='Error'?e.message:'無法讀取或修改此筆紀錄，請保留資料後重試。',true);}
    finally{button.disabled=false;}
  };
  return button;
}
function showEntries(){
  const q=$('search').value.trim().toLowerCase();
  const list=entries.filter(r=>!q || [r.title,r.text,r.summary].join(' ').toLowerCase().includes(q));
  const interrupted=list.filter(r=>!r.finished && !r.recovered && !r.broken).length;
  libraryStatus(!entries.length?'這組密碼在本機沒有紀錄，請確認密碼與瀏覽器。':
    '共 '+list.length+' 筆'+(interrupted?' · '+interrupted+' 筆未正常結束，請點選復原':''));
  $('items').replaceChildren();
  $('search').hidden=!entries.length;
  for(const r of list){
    const row=document.createElement('div');
    row.className='entry';
    const info=document.createElement('div'), title=document.createElement('strong'), detail=document.createElement('div');
    title.textContent=r.broken?'無法解密的紀錄':r.title;
    detail.className='detail';
    const state=!r.finished && !r.recovered?'未正常結束':
      (r.recovered?'已復原 · ':'')+(r.complete?'已定稿':r.asr?'待補轉':'原音');
    detail.textContent=r.broken?'請保留原始資料':label(r.date)+' · '+formatTime(r.duration)+' · '+state;
    info.append(title,detail);
    row.append(info);
    if(!r.broken) row.append(action(r.finished||r.recovered?'開啟':'復原',()=>restore(r.id),'light'));
    row.append(action('刪除',async()=>{
      if(!confirm('永久刪除本機這場錄音、逐字稿和摘要？無法復原。')) return;
      await library.remove(r.id);
      entries=entries.filter(e=>e.id!==r.id);
      showEntries();
    },'remove'));
    $('items').append(row);
  }
}
$('history').onclick=async()=>{
  if(switching || running(current)) return;
  if(current && !await leave()) return;
  $('code').value=$('pass').value='';
  $('library').showModal();
  $('secret').focus();
};
$('closeLibrary').onclick=()=>$('library').close();
$('library').onclose=()=>{
  entries=[];
  library=null;
  credential=$('secret').value=$('search').value='';
  $('search').hidden=true;
  $('items').replaceChildren();
  libraryStatus('');
};
$('unlock').onsubmit=async e=>{
  e.preventDefault();
  if(switching) return;
  switching=true;
  entries=[];
  $('items').replaceChildren();
  libraryStatus('正在解鎖…');
  const input=$('secret').value.trim();
  try{
    const unlocked=await unlock(input);
    const list=await unlocked.list();
    if(!$('library').open) return;
    library=unlocked;
    entries=list;
    credential=input;
    $('secret').value=$('search').value='';
    showEntries();
  }catch{libraryStatus('無法開啟歷史紀錄。請確認密碼至少 8 字，且瀏覽器允許本機儲存。',true);}
  finally{switching=false;controls();}
};
$('search').oninput=showEntries;
async function restore(id){
  switching=true;
  const vault=library,auth=credential;
  let release;
  try{
    libraryStatus('正在檢查並復原音訊…');
    release=await vault.acquire(id);
    const meta=await vault.read(id);
    const s=session(vault,release,meta);
    s.stopping=s.pcmFinished=s.recFinished=true;
    s.secret=s.asr?auth:'';
    s.pcmSize=0;
    for await(const block of vault.load(id,'pcm',meta.pcm)){
      s.raw.push(block);
      s.pcmSize+=block.size;
    }
    for await(const block of vault.load(id,'audio',meta.audio)) s.audio.push(block);
    if(!$('library').open) return;
    if(!meta.finished && s.pcmSize) s.elapsed=s.pcmSize/32;
    current=s;
    release=null;
    $('library').close();
    resetPanels();
    $('sessionName').textContent=s.title;
    $('timer').textContent=formatTime(s.elapsed);
    showArchive(s);
    showSave(s,'已解鎖本機紀錄');
    edit(s);
    if(!s.audio.length && !s.raw.length) alertUser('錄音在第一段原音寫入前中斷，沒有可復原的音訊。');
    else if(!s.archived){
      s.recovered=true;
      persist(s);
      alertUser('已復原至最後成功寫入的片段。請下載核對，結尾可能不完整。');
    }
    else if(s.lost) alertUser('上次字幕於 '+s.lost+' 中斷，原稿已保留。');
  }finally{
    release?.();
    switching=false;
    controls();
  }
}
$('leave').onclick=async()=>{
  if(await leave()) $('code').value=$('pass').value='';
};
$('rename').onclick=()=>{
  const title=prompt('錄音名稱',current.title)?.trim();
  if(title){
    $('sessionName').textContent=current.title=title.slice(0,80);
    persist(current);
  }
};
$('retry').onclick=()=>{
  $('pilot').value=current.asr?current.secret:'';
  $('consent').showModal();
};
$('decline').onclick=()=>$('consent').close();
$('consent').onclose=()=>{$('pilot').value='';};
$('authorize').onsubmit=e=>{
  e.preventDefault();
  const s=current;
  s.secret=$('pilot').value.trim();
  $('consent').close();
  s.retries=0;
  s.repairing=true;
  s.cancelled=false;
  controls();
  alertUser('補轉完成前會保留目前逐字稿，請保持此頁開啟。');
  replay(s);
};
$('cancel').onclick=()=>abandon(current,'已停止補轉，保留原稿。稍後可從歷史紀錄重試。');
window.addEventListener('online',()=>{
  const s=current;
  if(s?.repairing && s.socket?.readyState===WebSocket.CLOSED && !s.online) replay(s);
});

$('record').onclick=()=>current&&!current.stopping?stop(current):start();
$('localOnly').onclick=()=>start(true);
$('pause').onclick=()=>{
  const s=current;
  if(s.paused){s.rec.resume();s.started=performance.now();}
  else{s.rec.pause();s.elapsed+=performance.now()-s.started;draw();}
  s.paused=!s.paused;
  if(s.paused) flushPCM(s);
  persist(s);
  $('pause').textContent=s.paused?'繼續':'暫停';
  $('mode').textContent=s.paused?'已暫停':'錄音中';
};
$('editor').oninput=()=>{
  current.text=$('editor').value;
  current.summary='';
  persist(current);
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
  if(!current?.online || current.busy) return;
  if(current.socket?.readyState!==WebSocket.OPEN) return disconnected(current);
  current.busy=true;
  current.jobs++;
  persist(current);
  controls();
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
function downloadText(content,name){
  const link=document.createElement('a');
  link.href=URL.createObjectURL(new Blob(['\uFEFF',content],{type:'text/plain;charset=utf-8'}));
  link.download='聲緒-'+name+'-'+Date.now()+'.txt';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),5000);
}
$('prior').onclick=()=>downloadText(current.prior,'補轉前原稿');
$('export').onclick=()=>downloadText(output(),summaryTab?'摘要':'逐字稿');
$('help').onclick=()=>$('guide').showModal();
$('asr').onchange=()=>{
  $('localOnly').hidden=true;
  $('access').hidden=!$('asr').checked;
  $('privateAccess').hidden=$('asr').checked;
  $('privacy').textContent=$('asr').checked?'用試用碼加密保存在此瀏覽器。音訊經 Beta 站轉送到 Mac mini，斷線後自動重連補轉。':'只錄原音，不會自動上傳。以本機密碼加密，請妥善保存密碼。';
  if(!current){$('recordHint').textContent='開始後請保持頁面開啟';alertUser();}
};
window.addEventListener('beforeunload',e=>{
  if(running(current)||current?.pending||current?.finishing||current?.busy||current?.repairing||current?.failed){
    e.preventDefault();e.returnValue=true;
  }
});
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden || !running(current)) return;
  flushPCM(current);
  if(current.rec.state==='recording') current.rec.requestData();
  persist(current);
});
window.addEventListener('pagehide',()=>{
  if(running(current)) stop(current);
});
async function health(){
  let online=false;
  try{online=(await (await fetch('/health')).json()).asr;}catch{}
  $('health').textContent=online?'地端已連線':'地端未連線';
  $('health').classList.toggle('online',online);
}
health(); setInterval(health,30000);
devices().catch(()=>{});
