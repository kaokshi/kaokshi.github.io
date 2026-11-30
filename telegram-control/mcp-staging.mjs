// Staging-only, stateless, read-only MCP transport. No production dispatch.
import {coreStub} from "./core.mjs";

const PATH="/internal/zen-core/mcp";
const versions=["2025-11-25","2025-06-18","2025-03-26"];
const headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"};
const schema={type:"object",properties:{},additionalProperties:false};
const definitions=[
 {name:"get_status",description:"Read ZEN CORE emergency gate and scheduling status.",inputSchema:schema,annotations:{readOnlyHint:true,destructiveHint:false,idempotentHint:true,openWorldHint:false}},
 {name:"get_jobs",description:"Read recent orders and latest recorded executor stage and image progress; no article contents.",inputSchema:schema,annotations:{readOnlyHint:true,destructiveHint:false,idempotentHint:true,openWorldHint:false}},
 {name:"get_budget",description:"Read current owner budget and confirmed ledger freshness; unknown balances remain unknown.",inputSchema:schema,annotations:{readOnlyHint:true,destructiveHint:false,idempotentHint:true,openWorldHint:false}}
];
const routes=new Map(definitions.map(x=>[x.name,"/core/mcp/"+x.name]));
const object=x=>x!==null&&typeof x==="object"&&!Array.isArray(x);
const json=(data,status=200,extra={})=>Response.json(data,{status,headers:{...headers,...extra}});
const error=(id,code,message,status=200)=>json({jsonrpc:"2.0",id,error:{code,message}},status);
const result=(id,value)=>json({jsonrpc:"2.0",id,result:value});
const encoder=new TextEncoder();
async function authorized(secret,header){
 if(typeof secret!=="string"||! /^[a-fA-F0-9]{64}$/.test(secret)||typeof header!=="string"||! /^Bearer [a-fA-F0-9]{64}$/.test(header))return false;
 const key=await crypto.subtle.importKey("raw",encoder.encode(secret),{name:"HMAC",hash:"SHA-256"},false,["sign"]);
 const a=new Uint8Array(await crypto.subtle.sign("HMAC",key,encoder.encode(header.slice(7))));
 const b=new Uint8Array(await crypto.subtle.sign("HMAC",key,encoder.encode(secret)));
 let diff=0;for(let i=0;i<a.length;i++)diff|=a[i]^b[i];return diff===0;
}
async function boundedJSON(request){
 const reader=request.body?.getReader();
 if(!reader)throw Error("empty");
 const decoder=new TextDecoder("utf-8",{fatal:true});let text="",size=0;
 try{for(;;){const {done,value}=await reader.read();if(done)break;size+=value.byteLength;if(size>16384){await reader.cancel();throw Error("large");}text+=decoder.decode(value,{stream:true});}text+=decoder.decode();return JSON.parse(text);}
 finally{reader.releaseLock();}
}
export async function mcpBridge(request,env){
 const url=new URL(request.url);if(url.pathname!==PATH)return null;
 // Independent staging secret; never reuse an intake or provider credential.
 if(env.ZEN_CORE_MCP_STAGING_ENABLED!=="true"||! /^[a-fA-F0-9]{64}$/.test(env.ZEN_CORE_MCP_STAGING_SECRET||""))return json({error:"not_enabled"},404);
 const origin=request.headers.get("Origin");
 if(origin!==null&&origin!==url.origin)return json({error:"origin_denied"},403);
 if(!await authorized(env.ZEN_CORE_MCP_STAGING_SECRET,request.headers.get("Authorization")))return json({error:"unauthorized"},401,{"WWW-Authenticate":'Bearer realm="zen-core-staging"'});
 if(request.method!=="POST")return json({error:"method_not_allowed"},405,{Allow:"POST"});
 if(request.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase()!=="application/json")return json({error:"unsupported_media_type"},415);
 let msg;try{msg=await boundedJSON(request);}catch{return error(null,-32700,"Invalid or oversized JSON",400);}
 const hasId=object(msg)&&Object.hasOwn(msg,"id");
 const validId=hasId&&(typeof msg.id==="string"||Number.isSafeInteger(msg.id));
 if(!object(msg)||msg.jsonrpc!=="2.0"||typeof msg.method!=="string"||(hasId&&!validId))return error(null,-32600,"Invalid request",400);
 const v=request.headers.get("MCP-Protocol-Version");
 if(v!==null&&!versions.includes(v))return error(validId?msg.id:null,-32600,"Unsupported protocol version",400);
 if(!hasId)return new Response(null,{status:202,headers}); // Never execute notifications.
 const id=msg.id;
 if(msg.method==="initialize"){
  const requested=msg.params?.protocolVersion;
  if(typeof requested!=="string")return error(id,-32602,"Invalid initialization parameters");
  return result(id,{protocolVersion:versions.includes(requested)?requested:versions[0],capabilities:{tools:{listChanged:false}},serverInfo:{name:"zen-core-readonly",version:"0.1.0"}});
 }
 if(msg.method==="ping")return result(id,{});
 if(msg.method==="tools/list")return result(id,{tools:definitions});
 if(msg.method!=="tools/call")return error(id,-32601,"Method not found");
 const name=msg.params?.name,args=msg.params?.arguments??{};
 if(!routes.has(name)||!object(args)||Object.keys(args).length)return error(id,-32602,"Unknown tool or invalid arguments");
 try{
  const stub=coreStub(env);if(!stub)throw Error("missing");
  const reply=await stub.fetch("https://core.internal"+routes.get(name),{method:"GET"});
  if(!reply.ok)throw Error("unavailable");
  const data=await reply.json();
  return result(id,{content:[{type:"text",text:JSON.stringify(data)}]});
 }catch{return result(id,{isError:true,content:[{type:"text",text:"ZEN CORE status unavailable; no action was taken."}]});}
}
