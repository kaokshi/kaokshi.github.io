import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import {applyApprovedModels, pinnedTarget} from "./model-cutover.mjs";
import {policyHash} from "./model-settings.mjs";
// The pinned model set comes from config/zen_core.json, so the test follows
// the owner's configuration instead of a stale copy of it.
const target=pinnedTarget();
const prior={...target,draft:"anthropic/claude-sonnet-5.5"};
const reasoning={plan:"low",draft:"low",edit:"low",visual_plan:"low",images:"off"};
const now=1796130312000;
const fixture=async()=>({schema:"zen-core/model-cutover-v1",confirm:true,expectedRevision:4,expectedHash:await policyHash(prior,reasoning),issuedAt:now,expiresAt:now+60000,target});
test("pinned target matches the owner configuration",()=>{
 const config=JSON.parse(readFileSync(fileURLToPath(new URL("../config/zen_core.json",import.meta.url)),"utf8"));
 assert.deepEqual(target,config.future_order_models);
 assert.notEqual(target.draft,"anthropic/claude-sonnet-5.5");
});
test("approved cutover changes only the draft model and preserves reasoning, no repeat write",async()=>{
 const req=await fixture();let writes=0,old={revision:4,models:prior,reasoning,hash:req.expectedHash};
 const catalogue=Object.values(target).map(id=>({id,available:true,priceVerified:true}));
 const request=async(path,data)=>{
  if(path==="/api/core/models")return Response.json({requested:old,catalogue,publicationAuthorized:false,rssEnabled:false});
  assert.equal(path,"/api/core/models/settings");assert.equal(data.confirm,true);assert.equal(data.revision,4);
  assert.deepEqual(data.models,target);assert.deepEqual(data.reasoning,reasoning);writes++;
  old={revision:5,models:target,reasoning,hash:await policyHash(target,reasoning)};
  return Response.json({requested:old});
 };
 assert.equal(await applyApprovedModels(req,request,"synthetic",now),5);
 assert.equal(await applyApprovedModels(req,request,"synthetic",now),5);
 assert.equal(writes,1);
});
test("a target that differs from the owner configuration never writes",async()=>{
 const req=await fixture();
 let calls=0;
 const request=async(path)=>{calls++;return Response.json({requested:{revision:4,models:prior,reasoning,hash:req.expectedHash},catalogue:[],publicationAuthorized:false,rssEnabled:false});};
 await assert.rejects(applyApprovedModels({...req,target:{...target,plan:"qwen/qwen3.6-plus"}},request,"synthetic",now),/target_invalid/);
 assert.equal(calls,0);
});
test("stale, unavailable, or unconfirmed cutovers never write",async()=>{
 const req=await fixture();
 let calls=0;
 const request=async(path)=>{calls++;assert.equal(path,"/api/core/models");return Response.json({requested:{revision:4,models:prior,reasoning,hash:req.expectedHash},catalogue:[],publicationAuthorized:false,rssEnabled:false});};
 await assert.rejects(applyApprovedModels({...req,confirm:false},request,"synthetic",now),/request_invalid/);
 assert.equal(calls,0);
 await assert.rejects(applyApprovedModels(req,request,"synthetic",now),/catalogue_unverified/);
 assert.equal(calls,1);
 await assert.rejects(applyApprovedModels({...req,expectedHash:"a".repeat(64)},request,"synthetic",now),/policy_changed/);
 assert.equal(calls,2);
});
