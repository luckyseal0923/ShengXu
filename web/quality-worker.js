"use strict";

// Bounded, advisory measurements only. Never receives credentials or sends audio.
class RecordingQualityEstimate {
  constructor() {
    this.history=[];
    this.noise="observing";
    this.lastNoise=-Infinity;
    this.clearReference();
  }
  clearReference() {
    this.reference=new Float32Array(4096);
    this.stamps=new Float64Array(4096).fill(-1);
    this.echo="unknown";
    this.echoHits=0;
    this.echoEvidence=undefined;
    this.lastEcho=-Infinity;
    this.lastDelay=null;
    this.lastHit=this.lastSuspicion=-Infinity;
  }
  spectrum(values, rate, size) {
    if (!values) return null;
    let power=0, low=0, band=0, logarithms=0, count=0;
    for (let i=1;i<values.length;i++) {
      const hz=i*rate/size;
      if (hz>6000) break;
      if (hz<40) continue;
      const p=Math.pow(10,Math.max(-120,values[i])/10);
      power+=p;
      if (hz<180) low+=p;
      if (hz>=200) {band+=p;logarithms+=Math.log(Math.max(1e-12,p));count++;}
    }
    return {flat:count && band ? Math.exp(logarithms/count)/(band/count) : 0,
      rumble:power ? low/power : 0};
  }
  reduced(samples, rate) {
    const n=Math.floor(samples.length*2000/rate), out=new Float32Array(n);
    for (let i=0;i<n;i++) {
      const a=Math.floor(i*rate/2000), b=Math.min(samples.length,Math.floor((i+1)*rate/2000));
      let total=0;
      for (let j=a;j<b;j++) total+=samples[j];
      out[i]=total/Math.max(1,b-a);
    }
    return out;
  }
  compareEcho(mic, ref, rate, refRate, at) {
    const signal=this.reduced(ref,refRate), end=Math.round(at*2000);
    for (let i=0;i<signal.length;i++) {
      const stamp=end-signal.length+i, index=((stamp%4096)+4096)%4096;
      this.reference[index]=signal[i];this.stamps[index]=stamp;
    }
    if (at-this.lastEcho<1) return;
    this.lastEcho=at;
    const all=this.reduced(mic,rate), data=all.subarray(Math.max(0,all.length-256));
    if (data.length<128) {this.echo="comparing";return;}
    let mean=0, energy=0;
    for (const value of data) mean+=value;
    mean/=data.length;
    for (const value of data) energy+=(value-mean)**2;
    this.echoEvidence={microphonePower:energy/data.length,referencePower:signal.reduce((s,x)=>s+x*x,0)/signal.length};
    const scores=[];
    if (energy/data.length>1e-6) for (let delay=80;delay<=1000;delay++) {
      let sum=0, squared=0, cross=0, valid=0;
      for (let i=0;i<data.length;i++) {
        const stamp=end-data.length+i-delay, index=((stamp%4096)+4096)%4096;
        if (this.stamps[index]!==stamp) continue;
        const value=this.reference[index];
        sum+=value;squared+=value*value;cross+=(data[i]-mean)*value;valid++;
      }
      const referenceEnergy=squared-sum*sum/Math.max(1,valid);
      if (valid===data.length && referenceEnergy/valid>1e-6)
        scores.push({delay,score:Math.abs(cross)/Math.sqrt(energy*referenceEnergy)});
    }
    scores.sort((a,b)=>b.score-a.score);
    this.echoEvidence.lags=scores.length;
    if (!scores.length) {this.echo="comparing";return;}
    const best=scores[0], rival=scores.find(s=>Math.abs(s.delay-best.delay)>50)?.score || 0;
    Object.assign(this.echoEvidence,{correlation:best.score,margin:best.score-rival,delay:best.delay});
    // A steady tone has many matching delays. It is not evidence of echo.
    const convincing=best.score>.55 && best.score-rival>.12;
    if (convincing) {
      this.echoHits=this.lastDelay!==null && at-this.lastHit<=5 && Math.abs(this.lastDelay-best.delay)<=40 ? this.echoHits+1 : 1;
      this.lastDelay=best.delay;
      this.lastHit=at;
      if(this.echoHits>=2) this.lastSuspicion=at;
      this.echo=this.echoHits>=2 ? "suspected" : "comparing";
    } else {
      if(at-this.lastHit>5) {this.echoHits=0;this.lastDelay=null;}
      this.echo=at-this.lastSuspicion<=5 ? "suspected" : best.score<.35 ? "not-observed" : "uncertain";
    }
  }
  update(packet) {
    const {samples,rate,at,frequencies,reference,referenceRate}=packet;
    if (!(samples instanceof Float32Array) || samples.length>32768 || samples.length<128 ||
        !Number.isFinite(at) || !(rate>=8000 && rate<=192000)) throw Error("Invalid quality frame");
    let squared=0, clipped=0, peak=0;
    for (const value of samples) {
      if (!Number.isFinite(value)) throw Error("Invalid sample");
      squared+=value*value;peak=Math.max(peak,Math.abs(value));
      if (Math.abs(value)>=.995) clipped++;
    }
    const db=20*Math.log10(Math.max(1e-6,Math.sqrt(squared/samples.length)));
    const spectrum=this.spectrum(frequencies,rate,samples.length);
    this.history.push({at,db,clip:clipped/samples.length,spectrum});
    this.history=this.history.filter(row=>at-row.at<=12).slice(-100);
    const recent=this.history.filter(row=>at-row.at<=2), levels=recent.map(row=>row.db);
    const spread=Math.max(...levels)-Math.min(...levels);
    let level=db<-55 ? "quiet" : db<-38 ? "low" : "normal";
    if (db<-38 && spread<6) level="quiet";
    if (recent.filter(row=>row.db>-9).length>=3) level="loud";
    if (recent.filter(row=>row.clip>.002).length>=2) level="clipping";
    if (at-this.lastNoise>=3) {
      this.lastNoise=at;
      const candidates=this.history.filter(row=>at-row.at<=3 && (row.db<-55 || row.spectrum && (
        row.spectrum.flat>.28 || row.spectrum.rumble>.65) && spread<7 && recent.length>=12));
      if (candidates.length>=4) {
        const floors=candidates.map(row=>row.db).sort((a,b)=>a-b);
        const floor=floors[Math.floor((floors.length-1)*.5)];
        this.floor=floor;this.floorAt=at;
      }
      if (this.floor!==undefined && at-this.floorAt<=15) {
        const floor=this.floor;
        const speech=this.history.map(row=>row.db).sort((a,b)=>a-b);
        const upper=speech[Math.floor((speech.length-1)*.9)];
        this.noise=floor>-42 || upper-floor>4 && upper-floor<12 ? "high" : floor>-50 ? "audible" : "low";
      } else this.noise="observing";
    }
    if (reference && reference.length && reference.length<=32768 && referenceRate>=8000 && referenceRate<=192000)
      this.compareEcho(samples,reference,rate,referenceRate,at);
    else if (this.echo!=="unknown") this.clearReference();
    return {db,peak,level,noise:this.noise,echo:this.echo,echoEvidence:this.echoEvidence};
  }
}

if (typeof module!=="undefined") module.exports={RecordingQualityEstimate};
else {
  let estimate=new RecordingQualityEstimate();
  self.onmessage=event=>{
    if (event.data.kind==="reset") {estimate=new RecordingQualityEstimate();return;}
    if (event.data.kind==="reference-stop") {estimate.clearReference();return;}
    const began=performance.now();
    try {self.postMessage({...estimate.update(event.data),id:event.data.id,workerMs:performance.now()-began});}
    catch {self.postMessage({id:event.data.id,failed:true});}
  };
}
