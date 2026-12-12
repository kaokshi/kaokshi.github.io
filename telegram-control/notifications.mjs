// Notifications reflect validated executor reports, not independent verification.
// The caller has already persisted the report. No model or publishing calls.
import {opsState} from "./ops.mjs";
const labels={plan:"План",draft:"Черновик",edit:"Редактура",visual_plan:"План иллюстраций",images:"Иллюстрации",qa:"Проверки",package:"Сборка"};
export function reportEvents(old,next){
 const events=[];
 if(next.budget.unsettledRequest&&!old?.budget.unsettledRequest)events.push({id:"unsettled",label:"Есть несверенное списание. Требуется сверка."});
 if(Number(next.budget.mainRemainingRub)===0&&(!old||old.budget.day!==next.budget.day||Number(old.budget.mainRemainingRub)>0))events.push({id:"main-limit:"+next.budget.day,label:"Основной бюджет исчерпан по отчёту исполнителя."});
 if(Number(next.budget.reserveRemainingRub)===0&&(!old||old.budget.day!==next.budget.day||Number(old.budget.reserveRemainingRub)>0))events.push({id:"reserve-limit:"+next.budget.day,label:"Резерв исчерпан по отчёту исполнителя."});
 for(const a of next.articles){
  const prev=old?.articles.find(x=>x.id===a.id);
  const name=a.id.split("/").slice(-2).join(" / ");
  if(a.forecast?.contactSheetReview&&!prev?.forecast?.contactSheetReview)
   events.push({id:a.id+":visual",label:name+" · есть замечания к серии изображений"});
  if(a.forecast?.suggestedCoverSlot&&a.forecast.suggestedCoverSlot!==prev?.forecast?.suggestedCoverSlot)
   events.push({id:a.id+":cover",label:name+" · кандидат на обложку №"+(a.forecast.suggestedCoverSlot+1)});
  if(a.forecast?.unusualRequests>(prev?.forecast?.unusualRequests??0))
   events.push({id:a.id+":unusual",label:name+" · дорогих запросов "+a.forecast.unusualRequests+" · максимум "+a.forecast.largestUnusualRub+" ₽"});
  if(a.forecast?.highCost&&!prev?.forecast?.highCost)events.push({id:a.id+":cost",label:name+" · расходы превысили двойную медиану канала"});
  if(a.forecast?.blockedMinutes>=30&&!(prev?.forecast?.blockedMinutes>=30))events.push({id:a.id+":delay",label:name+" · остановка длится не менее 30 минут"});
  const passed=a.stages.filter(s=>s.status==="passed").length;
  for(const s of a.stages){
   const prior=prev?.stages.find(x=>x.id===s.id);
   if(!["failed","blocked","passed"].includes(s.status))continue;
   if(prior?.status===s.status&&prior.reason===s.reason)continue;
   const status={failed:"ошибка",blocked:"заблокировано",passed:"этап пройден"}[s.status];
   const reason=/^[a-z0-9_]{1,120}$/.test(s.reason||"")?" ("+s.reason+")":"";
   const cost=a.meteredRub!==undefined?" · учтено "+a.meteredRub+" ₽":"";
   events.push({id:a.id+":"+s.id+":"+s.status,label:name+" · "+labels[s.id]+" · "+status+reason+
    " · "+passed+"/"+a.stages.length+cost});
  }
 }
 // Keep failures visible when a batch produces more than 15 updates.
 events.sort((a,b)=>Number(a.id.endsWith(":passed"))-Number(b.id.endsWith(":passed")));
 return events;
}
export async function notifyReceipt(storage,env,receipt,events,now=Date.now()){
 if(!events.length||!env?.TELEGRAM_BOT_TOKEN||!/^[1-9]\d{0,15}$/.test(env.TELEGRAM_OWNER_ID||""))return;
 const key="ops:notification:"+String(receipt.observedAt).padStart(15,"0")+":receipt:"+receipt.jobId;
 const claim=await storage.transaction(async tx=>{
  if(!(await opsState(tx)).notifications||await tx.get(key))return false;
  await tx.put(key,{at:new Date(now).toISOString(),status:"sending",count:events.length,kind:"executor_report"});return true;
 });
 if(!claim)return;
 let status="unconfirmed";
 try{
  const text="ZEN CORE · отчёт исполнителя\n"+events.slice(0,15).map(e=>e.label.slice(0,235)).join("\n")+(events.length>15?"\nЕщё событий: "+(events.length-15):"")+"\nПубликация и RSS выключены.";
  const r=await fetch("https://api.telegram.org/bot"+env.TELEGRAM_BOT_TOKEN+"/sendMessage",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({chat_id:env.TELEGRAM_OWNER_ID,text,link_preview_options:{is_disabled:true}}),redirect:"manual",signal:AbortSignal.timeout(10000)});
  if(r.ok){
   const reply=await r.json(),msg=reply?.result;
   if(reply?.ok===true&&String(msg?.chat?.id)===env.TELEGRAM_OWNER_ID&&
      Number.isSafeInteger(msg?.message_id)&&msg.message_id>0)status="sent";
  }
 }catch{}
 await storage.put(key,{at:new Date(now).toISOString(),status,count:events.length,kind:"executor_report"});
}
