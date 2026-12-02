import test from "node:test";
import assert from "node:assert/strict";
import worker from "./worker.mjs";
import {mcpBridge} from "./mcp-staging.mjs";
import {CoreHandler} from "./core.mjs";

const URL="https://fixture.invalid/internal/zen-core/mcp";
const secret="a".repeat(64); // synthetic fixture, not a credential
const enabled={ZEN_CORE_MCP_STAGING_ENABLED:"true",ZEN_CORE_MCP_STAGING_SECRET:secret};
const req=(method,params={},options={})=>new Request(URL,{method:"POST",headers:{"Content-Type":"application/json","Authorization":"Bearer "+secret,...options.headers},body:JSON.stringify({jsonrpc:"2.0",id:1,method,params}),...options, ...(options.headers?{headers:{"Content-Type":"application/json","Authorization":"Bearer "+secret,...options.headers}}:{})});

test("MCP is disabled by default and rejects wrong credentials or browser origin",async()=>{
 assert.equal((await worker.fetch(req("tools/list"),{})).status,404);
 assert.equal((await mcpBridge(req("tools/list",{},{headers:{Authorization:"Bearer "+"b".repeat(64)}}),enabled)).status,401);
 assert.equal((await mcpBridge(req("tools/list",{},{headers:{Origin:"https://other.invalid"}}),enabled)).status,403);
 assert.equal((await mcpBridge(req("tools/list"),{...enabled,ZEN_CORE_MCP_STAGING_SECRET:""})).status,404);
});
test("MCP handshake and tools are read-only; mutations never call storage",async()=>{
 let calls=0;
 const env={...enabled,REVIEW_JOURNAL:{idFromName:()=>{calls++;return "fixture"},get:()=>{throw Error("unexpected access")}}};
 const hello=await (await mcpBridge(req("initialize",{protocolVersion:"2025-11-25"}),env)).json();
 assert.equal(hello.result.protocolVersion,"2025-11-25");
 const listed=await (await mcpBridge(req("tools/list"),env)).json();
 assert.deepEqual(listed.result.tools.map(x=>x.name),["get_status","get_jobs","get_budget"]);
 assert.ok(listed.result.tools.every(x=>x.annotations.readOnlyHint===true));
 for(const name of ["start","resume","stop","publish","get_results","../../core/account"]){
  const res=await (await mcpBridge(req("tools/call",{name,arguments:{}}),env)).json();assert.equal(res.error.code,-32602);
 }
 const injection=await (await mcpBridge(req("tools/call",{name:"get_status",arguments:{path:"/core/account"}}),env)).json();
 assert.equal(injection.error.code,-32602);assert.equal(calls,0);
});
test("MCP invokes only fixed internal read-only routes",async()=>{
 const calls=[];
 const env={...enabled,REVIEW_JOURNAL:{idFromName:x=>x,get:()=>({fetch:async(url,init)=>{calls.push([url,init.method]);return Response.json({fixture:true})}})}};
 for(const name of ["get_status","get_jobs","get_budget"]){
  const res=await (await mcpBridge(req("tools/call",{name}),env)).json();assert.deepEqual(JSON.parse(res.result.content[0].text),{fixture:true});
 }
 assert.deepEqual(calls,["get_status","get_jobs","get_budget"].map(x=>["https://core.internal/core/mcp/"+x,"GET"]));
});
test("MCP job projection does not leak instructions or claim readiness without a receipt",async()=>{
 const job={id:"agent:fixture",createdAt:"fixture",status:"blocked_prelaunch",plan:{items:[{channel:"science",count:1}],instructions:"PRIVATE_FIXTURE"},settingsPin:{hidden:"PRIVATE_FIXTURE"}};
 const s={list:async()=>new Map([["index",job.id]]),get:async()=>job};
 const core=new CoreHandler({storage:s},{});
 const res=await (await core.fetch(new Request("https://core.internal/core/mcp/get_jobs"))).json();
 assert.equal(res.jobs[0].articles,null);
 assert.equal(res.jobs[0].reportObservedAt,null);
 assert.equal(JSON.stringify(res).includes("PRIVATE_FIXTURE"),false);
 assert.equal(res.publicationAuthorized,false);
});
test("MCP rejects oversized bodies and does not execute notifications",async()=>{
 const body=JSON.stringify({jsonrpc:"2.0",id:1,method:"tools/list",params:{junk:"x".repeat(17000)}});
 const r=await mcpBridge(new Request(URL,{method:"POST",headers:{Authorization:"Bearer "+secret,"Content-Type":"application/json"},body}),enabled);
 assert.equal(r.status,400);
 const n=await mcpBridge(new Request(URL,{method:"POST",headers:{Authorization:"Bearer "+secret,"Content-Type":"application/json"},body:JSON.stringify({jsonrpc:"2.0",method:"tools/call",params:{name:"get_status"}})}),enabled);
 assert.equal(n.status,202);
});
