// Only opaque IDs and sequence numbers are visible outside authenticated ciphertext.
const utf8 = new TextEncoder();
let opening;
function database(){
  if(!opening) opening=new Promise((resolve,reject)=>{
    const req=indexedDB.open('shengxu-beta-library',1);
    req.onupgradeneeded=()=>{
      for(const name of ['records','blocks']) req.result.createObjectStore(name);
    };
    req.onsuccess=()=>{
      req.result.onversionchange=()=>{req.result.close();opening=null;};
      resolve(req.result);
    };
    req.onerror=()=>reject(req.error);
  }).catch(error=>{opening=null;throw error;});
  return opening;
}
async function run(names,mode,action){
  const db=await database();
  return new Promise((resolve,reject)=>{
    const tx=db.transaction(names,mode);
    tx.onabort=()=>reject(tx.error||new Error('寫入未完成'));
    let result;
    try{result=action(...names.map(name=>tx.objectStore(name)));}
    catch(error){tx.abort();reject(error);return;}
    tx.oncomplete=()=>resolve(result?.result);
  });
}
function range(prefix){
  return IDBKeyRange.bound(prefix,[...prefix,[]]);
}
async function acquire(id){
  if(!navigator.locks) throw new Error('請使用支援分頁鎖定的新版本瀏覽器。');
  return new Promise((resolve,reject)=>{
    navigator.locks.request('sx2:'+id,{ifAvailable:true},lock=>{
      if(!lock){reject(new Error('這場錄音正在其他分頁使用，請先關閉該分頁。'));return;}
      return new Promise(release=>resolve(release));
    }).catch(reject);
  });
}
export async function unlock(secret){
  if(secret.length<8) throw new Error('請輸入試用碼，或至少 8 字的本機密碼。');
  const material=await crypto.subtle.importKey('raw',utf8.encode(secret),'PBKDF2',false,['deriveBits']);
  const bytes=await crypto.subtle.deriveBits({
    name:'PBKDF2',salt:utf8.encode('ShengXu-2 library / '+location.origin),
    hash:'SHA-256',iterations:600000
  },material,512);
  const owner=Array.from(new Uint8Array(bytes,32),v=>v.toString(16).padStart(2,'0')).join('');
  const key=await crypto.subtle.importKey('raw',bytes.slice(0,32),'AES-GCM',false,['encrypt','decrypt']);
  const alg=(path,iv)=>({name:'AES-GCM',iv,additionalData:utf8.encode(JSON.stringify(path))});
  async function seal(path,data){
    const iv=crypto.getRandomValues(new Uint8Array(12));
    return {iv,data:await crypto.subtle.encrypt(alg(path,iv),key,data)};
  }
  const open=(path,box)=>crypto.subtle.decrypt(alg(path,box.iv),key,box.data);
  async function decode(row){
    return JSON.parse(new TextDecoder().decode(await open([owner,row.id],row)));
  }
  async function read(id){
    const row=await run(['records'],'readonly',r=>r.get([owner,id]));
    if(!row) throw new Error('找不到這筆錄音，請重新開啟歷史紀錄。');
    return decode(row);
  }
  return {
    owner,acquire,read,
    async list(){
      const rows=await run(['records'],'readonly',r=>r.getAll(range([owner])));
      const items=await Promise.all(rows.map(row=>decode(row).catch(()=>({id:row.id,broken:true}))));
      return items.sort((a,b)=>b.date-a.date);
    },
    async write(meta,blocks=[]){
      const path=[owner,meta.id];
      const info={id:meta.id,...await seal(path,utf8.encode(JSON.stringify(meta)))};
      const payload=await Promise.all(blocks.map(async ({kind,index,data})=>{
        const address=[...path,kind,index];
        return [address,await seal(address,await data.arrayBuffer())];
      }));
      // Never commit a block count without the associated blocks.
      await run(['records','blocks'],'readwrite',(r,b)=>{
        for(const [address,packet] of payload) b.add(packet,address);
        r.put(info,path);
      });
    },
    async *load(id,kind,count){
      for(let offset=0;offset<count;offset+=20){
        const n=Math.min(20,count-offset);
        const rows=await run(['blocks'],'readonly',b=>b.getAll(
          IDBKeyRange.bound([owner,id,kind,offset],[owner,id,kind,offset+n-1])));
        if(rows.length!==n) throw new Error('錄音片段不完整，請保留紀錄。');
        for(let i=0;i<n;i++) yield new Blob([await open([owner,id,kind,offset+i],rows[i])]);
      }
    },
    async remove(id){
      const release=await acquire(id);
      try{
        await run(['records','blocks'],'readwrite',(r,b)=>{
          b.delete(range([owner,id]));
          r.delete([owner,id]);
        });
      }finally{release();}
    }
  };
}

export function wav(blocks){
  const bytes=blocks.reduce((sum,b)=>sum+b.size,0);
  const head=new DataView(new ArrayBuffer(44));
  function name(pos,label){new Uint8Array(head.buffer,pos,4).set(utf8.encode(label));}
  name(0,'RIFF');head.setUint32(4,36+bytes,true);
  name(8,'WAVE');name(12,'fmt ');head.setUint32(16,16,true);
  head.setUint16(20,1,true);head.setUint16(22,1,true);
  head.setUint32(24,16000,true);head.setUint32(28,32000,true);
  head.setUint16(32,2,true);head.setUint16(34,16,true);
  name(36,'data');head.setUint32(40,bytes,true);
  return new Blob([head,...blocks],{type:'audio/wav'});
}
