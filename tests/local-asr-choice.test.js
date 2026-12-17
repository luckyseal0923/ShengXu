const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const script=fs.readFileSync(path.join(__dirname,"../web/local-models.js"),"utf8");
function setup() {
  const fields={};
  const $=id=>fields[id]??={value:"",options:[],replaceChildren(){this.options=[];},add(option){this.options.push(option);}};
  const ctx={$,signedIn:true,signingIn:false,
    Option:class {constructor(text,value){this.text=text;this.value=value;}},
    localModelSettings:{asr_model:"frozenlab/qwen3-asr:1.7b",diarization_ready:true,streaming_ready:true,
      asr_models:[{id:"frozenlab/qwen3-asr:1.7b",label:"Qwen3-ASR"},{id:"MediaTek-Research/Breeze-ASR-26",
        label:"Breeze-ASR-26",description:"國台語混合",use_cases:["台語對話"],output_note:"輸出華語漢字"}]}};
  vm.createContext(ctx);vm.runInContext(script,ctx);return {ctx,$};
}
test("ASR choices preserve the default and explain the selected model",()=>{
  const {ctx,$}=setup();ctx.refreshAsrSelectors();
  assert.equal($("simAsr").value,"frozenlab/qwen3-asr:1.7b");
  $("simAsr").value="MediaTek-Research/Breeze-ASR-26";
  ctx.updateAsrSelect("simAsr",true,false);
  assert.equal(ctx.localAsrState("simAsr").configured,true);
  assert.match($("simAsrHint").textContent,/國台語混合.*台語對話.*華語漢字/);
  ctx.refreshAsrSelectors();assert.equal($("simAsr").value,"MediaTek-Research/Breeze-ASR-26");
});
test("revoked or offline models remain visibly selected and cannot silently fall back",()=>{
  const {ctx,$}=setup();$("simAsr").value="MediaTek-Research/Breeze-ASR-26";
  ctx.localModelSettings.asr_models=ctx.localModelSettings.asr_models.slice(0,1);
  ctx.refreshAsrSelectors();assert.equal($("simAsr").value,"MediaTek-Research/Breeze-ASR-26");
  assert.equal(ctx.localAsrState("simAsr").configured,false);
  assert.equal($("simAsr").options.at(-1).disabled,true);
});
