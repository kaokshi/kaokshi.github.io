// Fixed private GitHub issue mailbox -> real, inert production intent. No fetch(), billing or publishing.
import {saveJob,validateJob} from "./production.mjs";
const OWNER=270664787, REPO=1467766813, NAME="kaokshi/zen-editorial-review";
const CHANNELS=["science","legends","cinema"], TTL=7*86400000, FRESH=15*60000;
const AUTH="dot:grant", uuid=/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
const pub=(status,body)=>Response.json(body,{status,headers:{"Cache-Control":"no-store"}});
const closed=(status=403)=>pub(status,{error:"not_admitted"});
const equalKeys=(a,ks)=>a!==null&&typeof a==="object"&&!Array.isArray(a)&&Object.keys(a).length===ks.length&&ks.every(k=>Object.hasOwn(a,k));
const number=x=>Number.isSafeInteger(x)&&x>0;
const bump=(g)=>Number.isSafeInteger(g?.version)?g.version+1:1;
const audit=(version,op,id)=>"dot:audit:"+version+":"+op+":"+id;
const status=(g,now)=>({version:g?.version||0,active:g?.state==="active"&&g.until>now,until:g?.until||null,jobs:g?.jobs?.length||0,used:g?.used||[0,0,0],channels:CHANNELS,limits:{days:7,orders:4,perOrder:9,perChannelPerOrder:3,perChannelTotal:10,generationRub:0},authority:"create_blocked_orders_only"});
// Reachable solely behind the existing signed Telegram owner mini-app allowlist.
export async function ownerGrant(s,d,now,configured){
 if(d.action==="status")return pub(200,{...status(await s.get(AUTH),now),configured});
 if(!["activate","revoke"].includes(d.action)||d.confirm!==true||!Number.isSafeInteger(d.version)||d.version<0)return closed(400);
 return s.transaction(async tx=>{
  const g=await tx.get(AUTH);
  if(d.version!==(g?.version||0))return closed(409);
  if(d.action==="activate"){
   if(!configured||g?.state==="active")return closed(409); // revoke expired grant first
   const v=bump(g), n={version:v,state:"active",since:now,until:now+TTL,jobs:[],used:[0,0,0]};
   await tx.put(AUTH,n);await tx.put(audit(v,"activate","owner"),{at:now,until:n.until});return pub(200,status(n,now));
  }
  if(g?.state!=="active")return closed(409);
  // Only still-unarmed orders are cancelled. Independent subsequent owner
  // preview is a separate authority; don't cancel owner's active production.
  let cancelled=0;
  for(const id of g.jobs){
   const key="production:job:"+id,j=await tx.get(key);
   if(j?.origin==="dot-delegated"&&j.delegation?.version===g.version&&j.status==="blocked_prelaunch"&&!j.executed&&!j.preview){
    await tx.put(key,{...j,status:"cancelled",cancelledAt:new Date(now).toISOString()});cancelled++;
   }
  }
  const n={...g,version:bump(g),state:"revoked"};await tx.put(AUTH,n);
  await tx.put(audit(n.version,"revoke","owner"),{at:now,cancelled});return pub(200,{...status(n,now),cancelled});
 });
}
function event(p){
 const i=p?.issue,repo=p?.repository;
 if(p?.action!=="opened"||repo?.id!==REPO||repo?.full_name!==NAME||repo?.private!==true||repo.owner?.id!==OWNER||
    p.sender?.type!=="User"||p.sender?.id!==OWNER||i?.user?.type!=="User"||i?.user?.id!==OWNER||
    i?.state!=="open"||i?.pull_request||i?.title!=="ZEN: create private order v1"||!number(i?.id)||!number(i?.number)||
    typeof i.body!=="string"||i.body.length>400||typeof i.created_at!=="string"||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(i.created_at))return null;
 let cmd;try{cmd=JSON.parse(i.body);}catch{return null;}
 if(i.body.replace(/[ \t\n\r]/g,"")!==JSON.stringify(cmd)||!equalKeys(cmd,["grant","request","science","legends","cinema"])||!number(cmd.grant)||typeof cmd.request!=="string"||!uuid.test(cmd.request))return null;
 const counts=CHANNELS.map(k=>cmd[k]);if(counts.some(n=>!Number.isInteger(n)||n<0||n>3)||!counts.some(n=>n>0))return null;
 const at=Date.parse(i.created_at);if(!Number.isFinite(at))return null;
 return {issue:i.id,issueNumber:i.number,at,grant:cmd.grant,request:cmd.request,counts};
}
async function rawBytes(req){
 const max=65536;
 if(Number(req.headers.get("content-length")||0)>max||!req.body)return null;
 const r=req.body.getReader(),chunks=[];let n=0;
 try{for(;;){const {done,value}=await r.read();if(done)break;n+=value.length;if(n>max){await r.cancel();return null;}chunks.push(value);}}
 finally{r.releaseLock();}
 const out=new Uint8Array(n);let off=0;for(const c of chunks){out.set(c,off);off+=c.length;}return out;
}
export async function authenticatedCommand(req,secret){
 if(!validSecret(secret))return {response:closed(503)};
 if(req.method!=="POST"||new URL(req.url).protocol!=="https:"||!(req.headers.get("content-type")||"").toLowerCase().startsWith("application/json"))return {response:closed(400)};
 const sig=req.headers.get("x-hub-signature-256")||"";
 if(!/^sha256=[a-f0-9]{64}$/.test(sig))return {response:closed(401)};
 const raw=await rawBytes(req);if(!raw)return {response:closed(413)};
 const key=await crypto.subtle.importKey("raw",new TextEncoder().encode(secret),{name:"HMAC",hash:"SHA-256"},false,["verify"]);
 const signature=Uint8Array.from(sig.slice(7).match(/../g),b=>parseInt(b,16));
 if(!await crypto.subtle.verify("HMAC",key,signature,raw))return {response:closed(401)};
 const type=req.headers.get("x-github-event");
 if(type==="ping")return {response:new Response(null,{status:204})};
 if(type!=="issues")return {response:closed(403)};
 let p;try{p=JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(raw));}catch{return {response:closed(400)};}
 const c=event(p);return c?{cmd:c}:{response:closed(422)};
}
export const validSecret=s=>typeof s==="string"&&/^[a-f0-9]{64}$/.test(s);
// Trusted DO entrypoint only. A GitHub delivery ID header is never used as identity.
// Full payload was HMAC verified before reaching this point. Only numeric counts
// are accepted from the issue: no external prompt, URLs, spend or publication controls.
export async function admit(s,c,now){
 return s.transaction(async tx=>{
  const g=await tx.get(AUTH);
  if(g?.state!=="active"||g.version!==c.grant||now>=g.until||now<g.since||c.at<g.since||c.at>now||g.until<=c.at)return closed();
  const issueKey="dot:issue:"+c.issue, reqKey="dot:request:"+c.request;
  const [byIssue,byRequest]=await Promise.all([tx.get(issueKey),tx.get(reqKey)]);
  const key=c.counts.join(",");
  if(byIssue||byRequest){
   const saved=byIssue||byRequest;
   // Same nonce in another issue cannot charge quota or generate a second job.
   if(saved.issue!==c.issue||saved.request!==c.request||saved.grant!==c.grant||saved.key!==key)return closed(409);
   return pub(200,{id:saved.id,replayed:true,execution:false,publication:false});
  }
  if(now-c.at>FRESH||g.jobs.length>=4||g.used.some((n,i)=>n+c.counts[i]>10)||(await tx.get("ops:state"))?.stopped===true)return closed(409);
  const items=CHANNELS.flatMap((channel,i)=>c.counts[i]?[{channel,count:c.counts[i]}]:[]);
  const plan=validateJob({items,day:null,instructions:"Подготовить новые частные черновики для проверки по штатным редакционным правилам. Публикация не разрешена."});
  if(!plan)return closed(400);
  // agent:UUID is the executor's opaque job-id format, not a proof of authority.
  // Requestor identity is the explicit stored origin; no Telegram signature or owner approval is fabricated.
  const id="agent:"+crypto.randomUUID();
  if(await tx.get("production:job:"+id))return closed(409);
  const j=await saveJob(tx,id,plan,now,"dot-delegated");
  if(!j||j.preview||j.executed||j.publicationAuthorized||j.status!=="blocked_prelaunch")throw Error("inert_order_required");
  const receipt={id,grant:c.grant,key,issue:c.issue,request:c.request};
  await tx.put("production:job:"+id,{...j,delegation:{version:c.grant,repositoryId:REPO,ownerActorId:OWNER,issueId:c.issue,issueNumber:c.issueNumber,scope:"create_only"}});
  await tx.put(AUTH,{...g,jobs:[...g.jobs,id],used:g.used.map((n,i)=>n+c.counts[i])});
  await tx.put(issueKey,receipt);await tx.put(reqKey,receipt);
  await tx.put(audit(g.version,"order",c.issue),{at:now,id,counts:c.counts});
  return pub(201,{id,replayed:false,execution:false,publication:false});
 });
}
