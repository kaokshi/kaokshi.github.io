import {developerView,developerAction} from "./developer.mjs";
import {opsState,opsView,updateOps,notifyTimer} from "./ops.mjs";
import {readBudget,writeBudget,ownerBudgetView,initialBudget} from "./budget.mjs";
import {readClaudyStatus,balanceMovement} from "./claudy-monitor.mjs";
import {claudyRoleKey} from "./claudy-role-keys.mjs";
import {saveJob,jobsView,cancelJob,productionReadiness,validateJob,STAGES} from "./production.mjs";
import {previewJob} from "./adapter.mjs";
import {intakeView,controlView,queueView,accountView} from "./intake.mjs";
import {recordReceipt} from "./receipt.mjs";
import {requestedSettingsIn,acknowledgeSettingsIn} from "./settings-sync.mjs";
import {defaultCatalogue,writeModels,readModels} from "./model-settings.mjs";
import {refreshCatalogue,verifiedCatalogue} from "./model-prices.mjs";
import {runProbe} from "./probe.mjs";
import {requestStage} from "./stage-intent.mjs";
import {notifyReceipt} from "./notifications.mjs";
import {readMemory,writeMemory} from "./memory.mjs";
import {readAgentSettings,writeAgentSettings,agentSettingsHistory,AGENT_MODELS,AGENT_REASONING,AGENT_PROVIDERS} from "./agent-settings.mjs";
import {chatBilling} from "./account.mjs";
import {diagnose} from "./diagnostics.mjs";
import {recoverTimer,recoverInterrupted} from "./recovery.mjs";
// ZEN CORE v0.1: persistent owner plan, deterministic cloud scheduler, dry-run only.
// No calls to RouterAI, editorial workflows, or publishing systems.
export const CHANNELS=["cinema","legends","science"];
const MIN=60000,DAY=86400000,MSK=3*60*MIN;
export const initial=()=>({version:0,timezone:"Europe/Moscow",paused:true,leadMinutes:360,channels:CHANNELS.map(channel=>({channel,enabled:false,times:[]})),updatedAt:null});
export function validateSchedule(value){
 if(!value||!Array.isArray(value.channels)||value.channels.length!==3||value.timezone!=="Europe/Moscow"||typeof value.paused!=="boolean"||!Number.isInteger(value.leadMinutes)||value.leadMinutes<60||value.leadMinutes>1440)return null;
 const rows=[];
 for(const id of CHANNELS){
  const matches=value.channels.filter(r=>r?.channel===id);if(matches.length!==1)return null;
  const r=matches[0];if(typeof r.enabled!=="boolean"||!Array.isArray(r.times)||r.times.length>10||r.times.some(t=>typeof t!=="string"||!/^([01]\d|2[0-3]):[0-5]\d$/.test(t))||new Set(r.times).size!==r.times.length||r.enabled&&!r.times.length)return null;
  rows.push({channel:id,enabled:r.enabled,times:[...r.times].sort()});
 }
 if(rows.reduce((sum,r)=>sum+(r.enabled?r.times.length:0),0)>30)return null;
 return {timezone:"Europe/Moscow",paused:value.paused,leadMinutes:value.leadMinutes,channels:rows};
}
export function slots(settings,now){
 if(settings.paused)return [];
 const day=Math.floor((now+MSK)/DAY)*DAY-MSK;
 const list=[];
 for(let offset=-1;offset<=3;offset++){
  const midnight=day+offset*DAY,date=new Date(midnight+MSK).toISOString().slice(0,10);
  for(const row of settings.channels){if(!row.enabled)continue;for(const time of row.times){
   const [h,m]=time.split(":").map(Number),release=midnight+(h*60+m)*MIN;
   const base=row.channel+":"+date+":"+time;
   list.push({id:base+":prepare",channel:row.channel,type:"prepare",at:release-settings.leadMinutes*MIN,releaseAt:release});
   list.push({id:base+":release",channel:row.channel,type:"release",at:release,releaseAt:release});
  }}
 }
 return list.sort((a,b)=>a.at-b.at||a.id.localeCompare(b.id));
}
export function nextSlots(settings,now){return slots(settings,now).filter(x=>x.at>now).slice(0,60);}
export class CoreHandler {
 constructor(ctx,env={}){this.storage=ctx.storage;this.env=env;}
 async claudyTelemetry(key,now){
  if(!key)return {current:await readClaudyStatus("",{now}),movement:null};
  if(this.claudyTelemetryFlight)return this.claudyTelemetryFlight;
  const work=async()=>{
   const storageKey="telemetry:claudy:chat:latest";
   const last=await this.storage.get(storageKey);
   if(Number.isFinite(last?.current?.observedAt)&&now-last.current.observedAt>=0&&now-last.current.observedAt<60000)return last;
   const current=await readClaudyStatus(key,{now});
   return this.storage.transaction(async tx=>{
    const previous=await tx.get(storageKey);
    if(Number.isFinite(previous?.current?.observedAt)&&previous.current.observedAt>=now)return previous;
    const next={current,movement:balanceMovement(previous?.current,current)};
    await tx.put(storageKey,next);return next;
   });
  };
  this.claudyTelemetryFlight=work().finally(()=>{this.claudyTelemetryFlight=null;});
  return this.claudyTelemetryFlight;
 }
 async state(){return await this.storage.get("core:settings")||initial();}
 async view(now=Date.now()){
  const settings=await this.state(),events=await this.storage.list({prefix:"core:event:",reverse:true,limit:60}),orders=await this.storage.list({prefix:"core:order:",reverse:true,limit:30});
  return {settings,requestedMode:(await opsState(this.storage)).requestedMode,mode:"dry_run",productionEnabled:false,rssEnabled:false,next:nextSlots(settings,now),events:[...events.values()],orders:[...orders.values()],lastTick:await this.storage.get("core:lastTick")||null,alarmAt:await this.storage.getAlarm()};
 }
 async diagnostics(now=Date.now(),verifyConfig=false){
  const [ops,settings,alarmAt,budget,jobView,rows,readiness]=await Promise.all([opsState(this.storage),this.state(),this.storage.getAlarm(),readBudget(this.storage,now),jobsView(this.storage),this.storage.list({prefix:"agent:message:",reverse:true,limit:30}),verifyConfig?productionReadiness():null]);
  return diagnose({ops,settings,alarmAt,next:nextSlots(settings,now),budget,jobs:jobView.jobs,readiness,messages:[...rows.values()]},now);
 }
 async watchdog(now=Date.now()){
  const interrupted=await recoverInterrupted(this.storage,now);
  const timer=await recoverTimer(this.storage,initial,nextSlots,now);
  return {...timer,interrupted};
 }
 async scheduleAlarm(now){
  const next=(await opsState(this.storage)).stopped?null:nextSlots(await this.state(),now)[0];
  if(next)await this.storage.setAlarm(next.at);else await this.storage.deleteAlarm();
 }
 async alarm(now=Date.now()){
  const batch=await this.storage.transaction(async tx=>{
   const batch=[];
   const settings=await tx.get("core:settings")||initial();
   const last=await tx.get("core:cursor");
   if(!(await opsState(tx)).stopped&&!settings.paused&&typeof last==="number"){
    const start=Math.max(last,now-2*DAY);
    for(const slot of slots(settings,now).filter(x=>x.at>start&&x.at<=now)){
     const key="core:event:"+String(slot.at).padStart(15,"0")+":"+slot.id;
     if(await tx.get(key))continue;
     await tx.put(key,{...slot,recordedAt:now,status:"blocked_prelaunch",reason:slot.type==="prepare"?"production_not_connected":"rss_not_authorized"});
     batch.push(slot);
     if(slot.type==="prepare")await saveJob(tx,"scheduled:"+slot.id,{items:[{channel:slot.channel,count:1}],day:slot.id.split(":")[1],instructions:"По сохранённому расписанию"},now,"schedule",slot.releaseAt);
    }
   }
   await tx.put("core:cursor",now);await tx.put("core:lastTick",new Date(now).toISOString());return batch;
  });
  const old=await this.storage.list({prefix:"core:event:",limit:1000});
  for(const [key,event] of old)if(event.at<now-30*DAY)await this.storage.delete(key);
  await this.scheduleAlarm(now);
  await notifyTimer(this.storage,this.env,batch,now);
 }
 async fetch(request){
  const url=new URL(request.url),now=Date.now();
  // Only the authenticated staging bridge can reach these internal read-only routes.
  if(request.method==="GET"&&url.pathname==="/core/mcp/get_status"){
   const [ops,settings]=await Promise.all([opsState(this.storage),this.state()]);
   return Response.json({source:"zen_core_control",observedAt:now,requestedMode:ops.requestedMode,stopped:ops.stopped,schedulePaused:settings.paused,privateExecutionConfigured:this.env.ZEN_CORE_EXECUTION_ENABLED==="true",publicationAuthorized:false,rssEnabled:false,scope:"read_only"});
  }
  if(request.method==="GET"&&url.pathname==="/core/mcp/get_jobs"){
   const {jobs}=await jobsView(this.storage);
   return Response.json({source:"zen_core_job_records",observedAt:now,jobs:jobs.slice(0,10).map(j=>({
    id:j.id,createdAt:j.createdAt,status:j.status,items:j.plan.items.map(i=>({channel:i.channel,count:i.count})),
    reportObservedAt:j.executorReceipt?.observedAt??null,
    articles:j.executorReceipt?.articles?.map(a=>({id:a.id,stages:a.stages.map(s=>({id:s.id,status:s.status,...(s.reason?{reason:s.reason}:{})})),acceptedImageSlots:a.acceptedImageSlots??null,meteredRub:a.meteredRub}))??null
   })),publicationAuthorized:false,rssEnabled:false});
  }
  if(request.method==="GET"&&url.pathname==="/core/mcp/get_budget"){
   const b=await readBudget(this.storage,now),p=b.production;
   return Response.json({source:"zen_core_budget_records",observedAt:now,day:b.day,mainKop:b.policy.mainKop,reserveKop:b.policy.reserveKop,
    ledgerConnected:p.ledgerConnected,reportObservedAt:p.reported?.observedAt??null,mainSpentKop:p.mainSpentKop,reserveRemainingKop:p.reserveRemainingKop,meteredRub:p.meteredRub,
    rollingMeteredRub:p.rollingMeteredRub,policyMismatch:p.policyMismatch,productionHold:b.financialStatus.production.active,chatHold:b.financialStatus.chat.active,providerFinality:b.financialStatus.providerFinality});
  }
  if(request.method==="GET"&&url.pathname==="/core/developer")return Response.json(await developerView(this.storage));
  if(request.method==="GET"&&url.pathname==="/core")return Response.json(await this.view(now));
  if(request.method==="GET"&&url.pathname==="/core/diagnostics")return Response.json(await this.diagnostics(now,true));
  if(request.method==="GET"&&url.pathname==="/core/memory")return Response.json({memory:await readMemory(this.storage)});
  if(request.method==="GET"&&url.pathname==="/core/ops")return Response.json(await opsView(this.storage));
  if(request.method==="GET"&&url.pathname==="/core/agent/settings"){
   const settings=await readAgentSettings(this.storage);
   const configured={routerai:Boolean(chatBilling(this.env).token),claudy:Boolean(claudyRoleKey(this.env,"chat"))};
   return Response.json({settings,models:AGENT_MODELS,providers:AGENT_PROVIDERS.map(p=>({...p,configured:configured[p.id]})),reasoningLevels:AGENT_REASONING,history:await agentSettingsHistory(this.storage),executionEnabled:false,publicationAuthorized:false,rssEnabled:false});
  }

  if(request.method==="GET"&&url.pathname==="/core/budget"){
   const budget=await readBudget(this.storage,now);
   // Provider observation only; never mutates billing or charge-hold records.
   const key=claudyRoleKey(this.env,"chat");
   const {current:claudy,movement}=await this.claudyTelemetry(key,now);
   return Response.json({...budget,providers:{claudy:{...claudy,movement,credentialRole:"chat",balanceScope:"account",paidChatEnabled:Boolean(key)&&(await readAgentSettings(this.storage)).provider==="claudy",settlement:"monthly_counter_delta_single_flight"}}});
  }
  if(request.method==="GET"&&url.pathname=="/core/models"){await refreshCatalogue(this.storage,this.env,defaultCatalogue().map(m=>m.id));return Response.json(await readModels(this.storage,undefined,{claudyEnabled:this.env?.ZEN_CLAUDY_EDITORIAL_ENABLED==="true"}));}
  if(request.method==="GET"&&url.pathname==="/core/jobs"){
   const [jobs,readiness,budget,ops,settings]=await Promise.all([jobsView(this.storage),productionReadiness(),
    readBudget(this.storage,now),opsState(this.storage),this.state()]);
   // The executor takes the owner budget at run start; only a fresh report that ran on a different budget conflicts.
   const budgetConflict=budget.production.policyMismatch===true;
   const verified=budget.production.ledgerConnected===true;
   const reported=budget.production.reported?.budget;
   const canExecute=this.env?.ZEN_CORE_EXECUTION_ENABLED==="true"&&readiness.privateExecutionConfigured===true&&
    verified&&!budgetConflict&&!ops.stopped&&!reported?.unsettledRequest&&!reported?.overrun&&!reported?.rollingOverrun;
   return Response.json({...jobs,productionEnabled:canExecute,requestedMode:ops.requestedMode,
    opsVersion:ops.version,modeRevision:ops.modeRevision??0,stopped:ops.stopped,schedulePaused:settings.paused,
    readiness:{...readiness,dryRunAdapterAvailable:true,budgetConflict,ownerDailyRub:budget.policy.mainKop/100,
     sharedSpendGuardVerified:verified,canExecute}});
  }
  if(request.method!=="POST")return new Response("Not found",{status:404});
  const d=await request.json();
  if(url.pathname==="/core/developer/action"){const result=await developerAction(this.storage,d,now);return Response.json(result,{status:result.status??200});}
  if(url.pathname=="/core/models/settings"){await refreshCatalogue(this.storage,this.env,defaultCatalogue().map(m=>m.id),now);
   // The owner changes the requested model policy; existing orders keep their own pin.
   const r=await writeModels(this.storage,d,now,undefined,{claudyEnabled:this.env?.ZEN_CLAUDY_EDITORIAL_ENABLED==="true"});
   return Response.json(r.body,{status:r.status});
  }
  if(url.pathname==="/core/probe"){const r=await runProbe(this.storage,d,now);return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/watchdog")return Response.json(await this.watchdog(now));
  if(url.pathname==="/core/memory/settings"){const r=await writeMemory(this.storage,d,now);return Response.json(r.body,{status:r.status});}
  if(url.pathname=="/core/agent/settings"){const r=await writeAgentSettings(this.storage,d,now);return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/ops/settings"){const r=await updateOps(this.storage,d,now,initial);if(r.status===200)await this.scheduleAlarm(now);return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/budget/settings"){const r=await writeBudget(this.storage,d,now);return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/receipt"){const r=await recordReceipt(this.storage,d,now);if(r.receipt&&r.events?.length){try{await notifyReceipt(this.storage,this.env,r.receipt,r.events,now);}catch{}}return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/account"){const r=await accountView(this.storage,d,now,this.env?.ZEN_CORE_EXECUTION_ENABLED==="true",this.env?.ZEN_CLAUDY_EDITORIAL_ENABLED==="true");return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/queue"){const r=await queueView(this.storage,d.cursor??null);return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/control"){const r=await controlView(this.storage,d.id,now,this.env?.ZEN_CORE_EXECUTION_ENABLED==="true");return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/executor-settings"){
   const r=await this.storage.transaction(async tx=>{
    if(d.action==="read")return {status:200,body:{schema:"zen-core/settings-v1",settings:await requestedSettingsIn(tx),executionEnabled:false,publicationAuthorized:false,rssEnabled:false}};
    if(d.action==="budget"){const view=ownerBudgetView(await tx.get("budget:policy")||initialBudget());return view?{status:200,body:view}:{status:409,body:{error:"invalid_owner_budget"}};}
    if(d.action==="catalogue"){
     const snapshot=d.snapshot;
     if(!snapshot||snapshot.source!=="routerai:/models"||!Number.isSafeInteger(snapshot.observedAt)||snapshot.observedAt>now||now-snapshot.observedAt>300000||!Array.isArray(snapshot.data)||snapshot.data.length>16)return {status:400,body:{error:"invalid_catalogue_snapshot"}};
     const allowed=new Set(defaultCatalogue().map(m=>m.id));
     if(snapshot.data.some(row=>!row||!allowed.has(row.id)))return {status:400,body:{error:"invalid_catalogue_model"}};
     const old=await tx.get("models:verified-catalogue");
     if(old&&old.observedAt>snapshot.observedAt)return {status:409,body:{error:"stale_catalogue_snapshot"}};
     const checked=verifiedCatalogue(defaultCatalogue(),snapshot,now);
     await tx.put("models:verified-catalogue",snapshot);
     return {status:200,body:{ok:true,verified:checked.filter(m=>m.priceVerified).length}};
    }
    if(d.action==="ack"){const a=await acknowledgeSettingsIn(tx,d.report,now);return {status:a.ok?200:409,body:a};}
    return {status:400,body:{error:"invalid_settings_action"}};
   });return Response.json(r.body,{status:r.status});
  }
  if(url.pathname==="/core/intake"){const r=await intakeView(this.storage,d.id);return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/jobs/stage"){const r=await requestStage(this.storage,d,now);return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/jobs/preview"){if(d.confirm!==true)return Response.json({error:"invalid_confirmation"},{status:400});const r=await previewJob(this.storage,d.id,now,validateJob,STAGES);return Response.json(r.body,{status:r.status});}
  if(url.pathname==="/core/jobs/cancel"){if(d.confirm!==true)return Response.json({error:"invalid_confirmation"},{status:400});const job=await cancelJob(this.storage,d.id);return Response.json(job?{job}:{error:"job_missing"},{status:job?200:404});}
  if(url.pathname==="/core/schedule"){
   const schedule=validateSchedule(d.settings);
   if(!schedule||!Number.isInteger(d.version))return Response.json({error:"invalid_schedule"},{status:400});
   const result=await this.storage.transaction(async tx=>{
    const previous=await tx.get("core:settings")||initial();
    if(previous.version!==d.version||(!schedule.paused&&(await opsState(tx)).stopped))return null;
    const saved={...schedule,version:previous.version+1,updatedAt:new Date(now).toISOString()};
    await tx.put("core:settings",saved);await tx.put("core:cursor",now);return saved;
   });
   if(!result)return Response.json({error:"stale_settings"},{status:409});
   await this.scheduleAlarm(now);
   return Response.json(await this.view(now));
  }
  if(url.pathname==="/core/order"){
   if(typeof d.text!=="string"||!d.text.trim()||d.text.length>2000||!/^[a-f0-9-]{36}$/.test(d.id||""))return Response.json({error:"invalid_order"},{status:400});
   const order=await this.storage.transaction(async tx=>{
    if((await opsState(tx)).stopped)return null;
    const key="core:orderid:"+d.id,old=await tx.get(key);
    if(old)return old.text===d.text.trim()?old:null;
    const entry={id:d.id,text:d.text.trim(),at:new Date(now).toISOString(),status:"queued_for_future_agent",executed:false};
    await tx.put(key,entry);await tx.put("core:order:"+String(now).padStart(15,"0")+":"+d.id,entry);return entry;
   });
   return Response.json(order?{order}:{error:"id_conflict"},{status:order?200:409});
  }
  return new Response("Not found",{status:404});
 }
}
export function coreStub(env){return env.REVIEW_JOURNAL?.get(env.REVIEW_JOURNAL.idFromName("zen-core-scheduler-v1"));}
export async function rssStatus(){
 const base="https://raw.githubusercontent.com/kaokshi/kaokshi.github.io/main/config/";
 const get=async file=>{const r=await fetch(base+file,{redirect:"manual",signal:AbortSignal.timeout(5000)});if(!r.ok)throw Error();return r.json();};
 let flags=null;
 try{const [site,policy]=await Promise.all([get("site.json"),get("ai_revision_policy.json")]);const p=policy.future_rss_delivery;flags={publication:site.publication_enabled===true,launched:p.project_launched===true,active:p.currently_active===true,channels:Array.isArray(site.auto_release_active_channels)?site.auto_release_active_channels.filter(x=>CHANNELS.includes(x)):[]};}catch{}
 const feeds=await Promise.all(CHANNELS.map(async channel=>{
  const url="https://kaokshi.github.io/feeds/"+channel+".xml";
  try{const r=await fetch(url,{method:"HEAD",redirect:"manual",signal:AbortSignal.timeout(5000)});return {channel,url,http:r.status,available:r.ok};}catch{return {channel,url,http:null,available:false};}
 }));
 return {flags,feeds,checkedAt:new Date().toISOString(),zenIngestionVerified:false,deliveryEnabled:false};
}
