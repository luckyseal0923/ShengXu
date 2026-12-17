"use strict";
const DEFAULT_LOCAL_ASR="frozenlab/qwen3-asr:1.7b";
function selectedLocalAsr(field) {
  return $(field)?.value || localModelSettings.asr_model || DEFAULT_LOCAL_ASR;
}
function localAsrLabel(model) {
  return localModelSettings.asr_models?.find(m=>m.id===model)?.label || model || "地端語音辨識";
}
function localAsrState(field) {
  const data=localModelSettings;
  if (!Array.isArray(data.asr_models)) return data;
  const model=selectedLocalAsr(field), available=data.asr_models.some(m=>m.id===model);
  const configured=available && !!data.diarization_ready;
  const realtime=configured && !!data.streaming_ready;
  return {...data, configured, realtime, asr_model:model,
    message:configured ? "所選地端模型已就緒。" : "所選辨識模型或講者服務尚未就緒，請重新讀取狀態或聯絡管理者。"};
}
function updateAsrSelect(field, local, blocked) {
  $(field+"Field").hidden=!local;
  $(field).disabled=!signedIn || blocked || signingIn;
  const model=localModelSettings.asr_models?.find(m=>m.id===selectedLocalAsr(field));
  $(field+"Hint").textContent=model ? [model.description,
    model.use_cases?.length ? "適用情境："+model.use_cases.join("、")+"。" : "",model.output_note].filter(Boolean).join(" ") :
    "模型清單依 LocalGate 授權與 Mac 工作站連線狀態更新。";
}
function refreshAsrSelectors() {
  const models=localModelSettings.asr_models || [];
  for (const field of ["liveAsr","simAsr"]) {
    const box=$(field), selected=selectedLocalAsr(field);
    box.replaceChildren();
    for (const model of models) box.add(new Option(model.label || model.id,model.id));
    if (!models.some(m=>m.id===selected)) {
      const missing=new Option(localAsrLabel(selected)+"（未就緒或未授權）",selected);
      missing.disabled=true;box.add(missing);
    }
    box.value=selected;
  }
}
