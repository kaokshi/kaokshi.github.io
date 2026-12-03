// Owner model policy; no inference or publication.
// The catalogue lists candidate models. A model becomes selectable only after the
// live RouterAI snapshot verifies its price; nothing is assumed about a price.
import {STAGES} from "./production.mjs";
import {verifiedCatalogue} from "./model-prices.mjs";
import {claudyModel} from "./claudy-adapter.mjs";
import {anyProductionHold} from "./account.mjs";
export const POLICY_KEY="models:policy",ACK_KEY="models:executor-ack",HISTORY_PREFIX="models:history:";
export const REASONING_LEVELS=Object.freeze(["off","low","medium","high"]);
// Candidate models the owner may choose between. Availability and price come from the snapshot.
export const CANDIDATE_MODELS=Object.freeze([
 {id:"qwen/qwen3.6-plus",capability:"text",label:"Qwen 3.6 Plus"},
 {id:"google/gemini-3.5-flash",capability:"text",label:"Gemini 3.5 Flash"},
 {id:"anthropic/claude-haiku-5.5",capability:"text",label:"Claude Haiku 5.5"},
 {id:"anthropic/claude-sonnet-5.5",capability:"text",label:"Claude Sonnet 5.5"},
 {id:"anthropic/claude-opus-5.5",capability:"text",label:"Claude Opus 5.5"},
 {id:"deepseek/deepseek-v4-pro-0813",capability:"text",label:"DeepSeek V4 Pro"},
 {id:"bytedance-seed/seedream-5-0-flash",capability:"image",label:"Seedream 5.0 Flash"},
 {id:"openai/gpt-image-2.5-sunburst",capability:"image",label:"GPT Image 2.5 Sunburst"},
]);
const DEFAULT_REASONING=Object.freeze({plan:"off",draft:"low",edit:"low",visual_plan:"low",images:"off"});
export const ROLES=STAGES.filter(s=>s.model).map(s=>({id:s.id,role:s.role,capability:s.id==="images"?"image":"text",defaultModel:s.model,defaultReasoning:DEFAULT_REASONING[s.id]??"off",candidates:CANDIDATE_MODELS.filter(m=>m.capability===(s.id==="images"?"image":"text")).map(m=>m.id)}));
export const DEFAULT_MODELS=Object.freeze(Object.fromEntries(ROLES.map(r=>[r.id,r.defaultModel])));
export const DEFAULT_REASONING_POLICY=Object.freeze(Object.fromEntries(ROLES.map(r=>[r.id,r.defaultReasoning])));
export function defaultCatalogue(){
 const seen=new Map();
 for(const r of ROLES)for(const id of [r.defaultModel,...r.candidates]){
  const base=CANDIDATE_MODELS.find(m=>m.id===id);
  if(base&&!seen.has(id))seen.set(id,{id,capability:base.capability,label:base.label,available:true,priceVerified:false,priceSource:null,source:"telegram-control/model-settings.mjs#CANDIDATE_MODELS"});
 }
 return [...seen.values()];
}
// Target-provider metadata. Claudy execution is enabled only by the explicit
// ZEN_CLAUDY_EDITORIAL_ENABLED flag. Estimates never mark a RouterAI price as verified.
export function providerPlan(catalogue,claudyEnabled=false){
 return catalogue.map(m=>{
  const c=claudyModel(m.id);
  // A Claudy request settles from the editorial key monthly counter delta;
  // the rates below only size the reservation.
  if(c)return {id:m.id,targetProvider:"claudy",nativeModel:c.id,executionEnabled:claudyEnabled===true,rateStatus:"configured_estimate",inputRubPerMillion:c.input,outputRubPerMillion:c.output,settlementVerified:false,settlement:"claudy_monthly_counter_delta"};
  if(m.id.startsWith("anthropic/"))return {id:m.id,targetProvider:"claudy",executionEnabled:false,rateStatus:"not_configured",settlementVerified:false};
  return {id:m.id,targetProvider:"routerai",executionEnabled:false,rateStatus:m.priceVerified?"observed_routerai":"unverified",settlementVerified:false};
 });
}
export async function readCatalogue(storage,now=Date.now()){
 return verifiedCatalogue(defaultCatalogue(),await storage.get("models:verified-catalogue"),now);
}
// Per-role execution provider. Stored (and hashed) only when at least one role uses
// Claudy, so every existing revision keeps its hash. Mirrors validate_providers in
// src/editorial_zen_core.py.
export const PROVIDERS=Object.freeze(["routerai","claudy"]);
export function normalizeProviders(providers){
 if(providers===undefined||providers===null)return {ok:true,providers:null};
 if(typeof providers!=="object"||Array.isArray(providers)||Object.keys(providers).some(k=>!ROLES.some(r=>r.id===k)))return {ok:false,error:"invalid_providers"};
 const full=Object.fromEntries(ROLES.map(r=>[r.id,providers[r.id]??"routerai"]));
 if(Object.values(full).some(v=>!PROVIDERS.includes(v)))return {ok:false,error:"invalid_providers"};
 return {ok:true,providers:Object.values(full).includes("claudy")?full:null};
}
const canonical=(models,reasoning,providers)=>JSON.stringify(ROLES.map(r=>[r.id,models[r.id],reasoning?.[r.id]??"off",...(providers?[providers[r.id]]:[])]));
export async function policyHash(models,reasoning,providers=null){
 const d=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(canonical(models,reasoning,providers)));
 return [...new Uint8Array(d)].map(b=>b.toString(16).padStart(2,"0")).join("");
}
export async function initialPolicy(){return {revision:0,models:{...DEFAULT_MODELS},reasoning:{...DEFAULT_REASONING_POLICY},hash:await policyHash(DEFAULT_MODELS,DEFAULT_REASONING_POLICY),createdAt:null,action:"default",previousRevision:null,rollbackOf:null};}
const key=r=>HISTORY_PREFIX+String(r).padStart(12,"0");
const revisionOK=r=>Number.isSafeInteger(r)&&r>=0;
export function validateModels(models,catalogue=defaultCatalogue(),{providers=null,claudyEnabled=false}={}){
 if(!models||typeof models!=="object"||Array.isArray(models))return {ok:false,error:"invalid_models"};
 if(Object.keys(models).length!==ROLES.length||!ROLES.every(r=>Object.hasOwn(models,r.id)))return {ok:false,error:"invalid_roles"};
 if(models.edit===models.draft)return {ok:false,error:"editor_not_independent",role:"edit"};
 for(const r of ROLES){
  const id=models[r.id],m=catalogue.find(x=>x.id===id);
  if(typeof id!=="string")return {ok:false,error:"invalid_models",role:r.id};
  if(!m)return {ok:false,error:"unknown_model",role:r.id};
  if(m.capability!==r.capability)return {ok:false,error:"wrong_capability",role:r.id};
  if(!r.candidates.includes(id))return {ok:false,error:"model_not_allowed_for_role",role:r.id};
  if(providers?.[r.id]==="claudy"){
   // Claudy roles are sized by the adapter rates and settled from the editorial
   // key counter, not by the RouterAI snapshot. Execution needs the owner flag.
   if(claudyEnabled!==true)return {ok:false,error:"claudy_execution_disabled",role:r.id};
   if(r.capability!=="text"||!claudyModel(id))return {ok:false,error:"claudy_model_not_configured",role:r.id};
   continue;
  }
  if(m.available!==true)return {ok:false,error:"model_unavailable",role:r.id};
  if(id!==r.defaultModel&&m.priceVerified!==true)return {ok:false,error:"unknown_price",role:r.id};
 }
 return {ok:true,models:Object.fromEntries(ROLES.map(r=>[r.id,models[r.id]]))};
}
export function validateReasoning(reasoning){
 if(!reasoning||typeof reasoning!=="object"||Array.isArray(reasoning))return {ok:false,error:"invalid_reasoning"};
 if(Object.keys(reasoning).length!==ROLES.length||!ROLES.every(r=>Object.hasOwn(reasoning,r.id)))return {ok:false,error:"invalid_reasoning"};
 for(const r of ROLES){
  const level=reasoning[r.id];
  if(!REASONING_LEVELS.includes(level))return {ok:false,error:"invalid_reasoning",role:r.id};
  if(r.capability==="image"&&level!=="off")return {ok:false,error:"reasoning_not_supported",role:r.id};
 }
 return {ok:true,reasoning:Object.fromEntries(ROLES.map(r=>[r.id,reasoning[r.id]]))};
}
export async function entryHashOK(entry){
 const p=normalizeProviders(entry.providers);
 if(!p.ok||entry.providers!==undefined&&!p.providers)return false;
 return await policyHash(entry.models,entry.reasoning,p.providers)===entry.hash;
}
async function resolve(storage,spec){
 if(!revisionOK(spec?.revision)||typeof spec.hash!=="string")throw Error("executor_settings_history_mismatch");
 const entry=spec.revision===0?await initialPolicy():await storage.get(key(spec.revision));
 if(!entry||entry.revision!==spec.revision||entry.hash!==spec.hash||!entry.models||Object.keys(entry.models).length!==ROLES.length||ROLES.some(r=>typeof entry.models[r.id]!=="string")||!entry.reasoning||!await entryHashOK(entry))throw Error("executor_settings_history_mismatch");
 return entry;
}
async function guards(storage){
 if(await storage.get("agent:charge-hold")||await anyProductionHold(storage)||await storage.get("account:claudy-editorial-hold"))return "financial_hold";
 if((await storage.get("budget:executor-report"))?.budget?.unsettledRequest)return "in_flight_paid_request";
 return null;
}
export async function effectiveModels(storage){
 const ack=await storage.get(ACK_KEY);
 const e=await resolve(storage,ack||await initialPolicy());
 return {models:e.models,reasoning:e.reasoning,...(e.providers?{providers:e.providers}:{}),hash:e.hash,revision:e.revision,source:ack?"executor_ack":"defaults_executor_not_connected"};
}
export async function readModels(storage,catalogue,{claudyEnabled=false}={}){
 catalogue??=await readCatalogue(storage);
 const requested=await resolve(storage,await storage.get(POLICY_KEY)||await initialPolicy());
 const effective=await effectiveModels(storage);
 const history=[];
 for(let r=requested.revision;r>=1&&history.length<10&&r>requested.revision-10;r--){const h=await storage.get(key(r));if(h)history.push(h);}
 return {roles:ROLES,catalogue,providerPlan:providerPlan(catalogue,claudyEnabled),effectiveTransport:effective.providers?"mixed":"routerai",claudyExecutionEnabled:claudyEnabled===true,providers:PROVIDERS,reasoningLevels:REASONING_LEVELS,requested,effective,pendingSync:requested.revision!==effective.revision||requested.hash!==effective.hash,executorSync:effective.source==="executor_ack"?"acknowledged":"not_connected",history,executionEnabled:false,publicationAuthorized:false,rssEnabled:false,note:"Active orders keep their pinned revision."};
}
export async function writeModels(storage,data,now=Date.now(),catalogue,{claudyEnabled=false}={}){
 if(data?.confirm!==true)return {status:400,body:{error:"confirmation_required"}};
 if(!revisionOK(data.revision))return {status:400,body:{error:"invalid_revision"}};
 const result=await storage.transaction(async tx=>{
  const blocked=await guards(tx);if(blocked)return {status:423,body:{error:blocked}};
  const current=await resolve(tx,await tx.get(POLICY_KEY)||await initialPolicy());
  if(current.revision!==data.revision||current.revision===Number.MAX_SAFE_INTEGER)return {status:409,body:{error:"stale_revision"}};
  let target,reasoning=data.reasoning,rollbackOf=null,providers=data.providers===undefined?current.providers:data.providers;
  if(data.action==="set")target=data.models;
  else if(data.action==="rollback"){
   if(!revisionOK(data.targetRevision))return {status:400,body:{error:"invalid_rollback_target"}};
   const h=data.targetRevision===0?await initialPolicy():await tx.get(key(data.targetRevision));
   if(!h)return {status:404,body:{error:"unknown_revision"}};
   const prior=await resolve(tx,h);
   target=prior.models;reasoning=prior.reasoning;providers=prior.providers;rollbackOf=data.targetRevision;
  }else return {status:400,body:{error:"invalid_action"}};
  const pv=normalizeProviders(providers);
  if(!pv.ok)return {status:400,body:{error:pv.error,role:null}};
  if(pv.providers?.images==="claudy")return {status:400,body:{error:"claudy_model_not_configured",role:"images"}};
  const v=validateModels(target,catalogue??await readCatalogue(tx,now),{providers:pv.providers,claudyEnabled});
  if(!v.ok)return {status:400,body:{error:v.error,role:v.role??null}};
  const rv=validateReasoning(reasoning??current.reasoning);
  if(!rv.ok)return {status:400,body:{error:rv.error,role:rv.role??null}};
  const revision=current.revision+1;if(await tx.get(key(revision)))return {status:409,body:{error:"stale_revision"}};
  const updated={revision,models:v.models,reasoning:rv.reasoning,...(pv.providers?{providers:pv.providers}:{}),hash:await policyHash(v.models,rv.reasoning,pv.providers),createdAt:new Date(now).toISOString(),action:data.action,previousRevision:current.revision,previousHash:current.hash,rollbackOf,actor:"owner"};
  await tx.put(key(revision),updated);await tx.put(POLICY_KEY,updated);return null;
 });
 return result??{status:200,body:await readModels(storage,catalogue,{claudyEnabled})};
}
export async function acknowledgeExecutor(storage,ack,now=Date.now()){
 return storage.transaction(async tx=>{
  const blocked=await guards(tx);if(blocked)return {ok:false,error:blocked};
  const current=await resolve(tx,await tx.get(POLICY_KEY)||await initialPolicy());
  if(!revisionOK(ack?.revision)||ack.revision!==current.revision||ack.hash!==current.hash)return {ok:false,error:"executor_mismatch"};
  const prior=await tx.get(ACK_KEY);
  if(prior&&(prior.revision>ack.revision||prior.revision===ack.revision&&prior.hash!==ack.hash))return {ok:false,error:"stale_settings_ack"};
  await tx.put(ACK_KEY,{revision:ack.revision,hash:ack.hash,acknowledgedAt:new Date(now).toISOString()});return {ok:true};
 });
}
