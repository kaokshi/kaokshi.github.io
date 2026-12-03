// One durable production charge lane, shared with the existing owner chat hold.
// Call only inside the same Durable Object transaction as the control decision.
// A separate secret is enrolled only for a RouterAI account with its own balance.
export function chatBilling(env){
 const shared=env?.ROUTERAI_API_KEY;
 const dedicated=env?.ROUTERAI_CHAT_API_KEY;
 if(env?.ZEN_CHAT_BALANCE_VERIFIED==="true"&&dedicated)return {token:dedicated===shared?null:dedicated,independent:dedicated!==shared};
 return {token:shared,independent:false};
}
export function compareChatBalances(productionBefore, chat, productionAfter){
 const finite=value=>(
  typeof value==="number"||typeof value==="string"&&value.trim()!==""
 )&&Number.isFinite(Number(value))&&Number(value)>=0;
 if(![productionBefore,chat,productionAfter].every(finite))return "unavailable";
 if(Number(productionBefore)!==Number(productionAfter))return "production_changed";
 return Math.abs(Number(chat)-Number(productionBefore))>=0.01?"distinct":"same";
}
const LOCK="account:production-hold";
// Claudy editorial executor: a separate account and a dedicated key, so its own
// single-flight lock. The counter-delta settlement rule needs exactly one request
// on CLAUDY_EDITORIAL_API_KEY between the two /v1/me reads.
export const CLAUDY_EDITORIAL_LANE="claudy_editorial";
export const CLAUDY_EDITORIAL_LOCK="account:claudy-editorial-hold";
const CLAUDY_LAST_CLOSE="account:claudy-editorial-last-close";
// Same as CLAUDY_IN_FLIGHT_MS in claudy-chat.mjs: a released uncertain request
// may still be charged upstream, so the next baseline waits this long.
export const CLAUDY_EDITORIAL_IN_FLIGHT_MS=120000;
// Owner decision 2026-11-29: the three channels run in parallel on the RouterAI
// account, each under its own hold. RouterAI settles every request from its own
// usage.cost receipt, so parallel lanes do not blur attribution.
export const PRODUCTION_LANES=Object.freeze(["cinema","legends","science"]);
const laneLock=lane=>LOCK+":"+lane;
export async function anyProductionHold(store){
 if(await store.get(LOCK))return true;
 for(const lane of PRODUCTION_LANES)if(await store.get(laneLock(lane)))return true;
 return false;
}
const laneOK=d=>d.lane===undefined||d.lane===CLAUDY_EDITORIAL_LANE||PRODUCTION_LANES.includes(d.lane);
const valid=d=>typeof d?.operation==="string"&&/^[-a-zA-Z0-9:_/]{1,180}$/.test(d.operation)&&typeof d.id==="string"&&/^[-a-zA-Z0-9:]{1,120}$/.test(d.id)&&d.operation.startsWith(d.id+"/");
const fail=(status,error)=>({status,body:{error}});
export async function claimProduction(tx,d,now,{claudyEnabled=false}={}){
 if(!valid(d)||!laneOK(d))return fail(400,"invalid_account_operation");
 if(d.lane===CLAUDY_EDITORIAL_LANE){
  // Neither the RouterAI production hold nor a chat hold is on this account.
  if(claudyEnabled!==true)return fail(409,"claudy_editorial_disabled");
  if(await tx.get(CLAUDY_EDITORIAL_LOCK))return fail(409,"account_charge_hold");
  if(await tx.get("account:closed:"+d.operation))return fail(409,"account_operation_seen");
  const last=await tx.get(CLAUDY_LAST_CLOSE);
  if(last?.outcome==="bounded_uncertain"&&now-last.closedAt<CLAUDY_EDITORIAL_IN_FLIGHT_MS)return fail(409,"claudy_request_may_be_in_flight");
  await tx.put(CLAUDY_EDITORIAL_LOCK,{id:d.id,operation:d.operation,startedAt:now,lane:CLAUDY_EDITORIAL_LANE});
  return {status:200,body:{schema:"zen-core/account-v1",claimed:true,lane:CLAUDY_EDITORIAL_LANE}};
 }
 const chat=await tx.get("agent:charge-hold");
 // A chat hold on a different account (verified dedicated RouterAI chat, or the
 // separate Claudy account) does not block production on the shared RouterAI account.
 if(chat&&!["verified_dedicated_chat","claudy_chat"].includes(chat.billingLane))return fail(409,"account_charge_hold");
 const scoped=PRODUCTION_LANES.includes(d.lane);
 const lock=scoped?laneLock(d.lane):LOCK;
 const existing=await tx.get(lock);
 if(d.batch!==undefined){
  const operation=d.operation.slice(d.id.length+1);
  const scope=operation.match(/^(cinema|legends|science)\/[1-9]\/image-(0[0-7])-attempt-[1-5](?:-(?:qas|features-qas|scene-review|correction|retry-check|revised-brief|revised-brief-check)(?:-length-retry)?)?$/);
  if(!scoped||!scope||scope[1]!==d.lane||!/^[a-f0-9]{32}$/.test(d.batch))return fail(400,"invalid_image_batch");
  const article=d.operation.slice(0,d.operation.lastIndexOf("/"));
  if(await tx.get(LOCK)||existing&&(!Array.isArray(existing.members)||existing.batch!==d.batch
    ||existing.article!==article||existing.members.length>=3
    ||existing.members.some(m=>m.slot===scope[2])))return fail(409,"account_charge_hold");
  if(await tx.get("account:closed:"+d.operation))return fail(409,"account_operation_seen");
  const members=[...(existing?.members??[]),{id:d.id,operation:d.operation,startedAt:now,slot:scope[2]}];
  await tx.put(lock,{batch:d.batch,article,members});
 }else{
  if(scoped?await tx.get(LOCK)||existing:await anyProductionHold(tx))return fail(409,"account_charge_hold");
  if(await tx.get("account:closed:"+d.operation))return fail(409,"account_operation_seen");
  await tx.put(lock,{id:d.id,operation:d.operation,startedAt:now,...(d.lane?{lane:d.lane}:{})});
 }
 return {status:200,body:{schema:"zen-core/account-v1",claimed:true}};
}
export async function closeProduction(tx,d,now){
 if(!valid(d)||!laneOK(d)||!["settled","not_sent","bounded_uncertain"].includes(d.outcome))return fail(400,"invalid_account_outcome");
 const key="account:closed:"+d.operation,old=await tx.get(key);
 // A replayed close is idempotent by operation and outcome: a step first closed on the
 // shared hold may be replayed later from a channel lane (parallel runs, 2026-11-29).
 if(old)return old.outcome===d.outcome?{status:200,body:{closed:true,replay:true}}:fail(409,"account_outcome_conflict");
 const lock=d.lane===CLAUDY_EDITORIAL_LANE?CLAUDY_EDITORIAL_LOCK:d.lane?laneLock(d.lane):LOCK;
 const hold=await tx.get(lock);
 const member=Array.isArray(hold?.members)?hold.members.find(m=>m.operation===d.operation):hold;
 if(!member||member.operation!==d.operation||member.id!==d.id)return fail(409,"account_hold_mismatch");
 await tx.put(key,d.lane?{outcome:d.outcome,closedAt:now,lane:d.lane}:{outcome:d.outcome,closedAt:now});
 if(d.lane===CLAUDY_EDITORIAL_LANE)await tx.put(CLAUDY_LAST_CLOSE,{outcome:d.outcome,closedAt:now,operation:d.operation});
 const remaining=hold.members?.filter(m=>m.operation!==d.operation);
 if(remaining?.length)await tx.put(lock,{...hold,members:remaining});
 else await tx.delete(lock);
 return {status:200,body:{closed:true,replay:false}};
}

export async function accountStatus(tx,now,executionEnabled=false){
 const production=await tx.get(LOCK),chat=await tx.get("agent:charge-hold"),claudy=await tx.get(CLAUDY_EDITORIAL_LOCK);
 return {status:200,body:{schema:"zen-core/account-status-v1",observedAt:now,
 production:production?{id:production.id,operation:production.operation,startedAt:production.startedAt}:null,
 claudyEditorial:claudy?{id:claudy.id,operation:claudy.operation,startedAt:claudy.startedAt}:null,
 productionLanes:Object.fromEntries(await Promise.all(PRODUCTION_LANES.map(async lane=>{const lock=await tx.get(laneLock(lane));const h=lock?.members?.[0]??lock;return [lane,h?{id:h.id,operation:h.operation,startedAt:h.startedAt}:null];}))),
 chat:chat?{id:chat.id,startedAt:chat.startedAt,status:chat.status}:null,executionEnabled:executionEnabled===true}};
}
