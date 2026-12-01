// Uses the existing guarded deployment's authenticated owner settings API.
import {policyHash} from "./model-settings.mjs";
const ROLES=["plan","draft","edit","visual_plan","images"];
const same=(a,b)=>a&&b&&Object.keys(a).length===ROLES.length&&ROLES.every(r=>a[r]===b[r]);
export async function applyApprovedModels(req, request, initData, now=Date.now()){
 if(req?.schema!=="zen-core/model-cutover-v1"||req.confirm!==true||!Number.isSafeInteger(req.expectedRevision)||
    req.expectedRevision<1||!/^[a-f0-9]{64}$/.test(req.expectedHash||"")||
    !Number.isSafeInteger(req.issuedAt)||!Number.isSafeInteger(req.expiresAt)||
    req.expiresAt-req.issuedAt>3600000||now<req.issuedAt-30000||now>req.expiresAt)throw Error("model_cutover_request_invalid");
 const target=req.target, prior={...target,draft:"anthropic/claude-sonnet-5.5"};
 if(!same(target,{"plan":"anthropic/claude-sonnet-5.5","draft":"google/gemini-3.5-flash","edit":"deepseek/deepseek-v4-pro-0813","visual_plan":"anthropic/claude-sonnet-5.5","images":"bytedance-seed/seedream-5-0-flash"}))throw Error("model_cutover_target_invalid");
 const view=await request("/api/core/models",{initData});
 if(!view.ok)throw Error("model_cutover_read_failed");
 const body=await view.json(), old=body.requested;
 if(!old||old.providers||body.publicationAuthorized!==false||body.rssEnabled!==false||
    await policyHash(prior,old.reasoning)!==req.expectedHash||
    await policyHash(old.models,old.reasoning)!==old.hash)throw Error("model_cutover_policy_changed");
 if(!Object.values(target).every(id=>body.catalogue?.some(m=>m.id===id&&m.available===true&&m.priceVerified===true)))throw Error("model_cutover_catalogue_unverified");
 const hash=await policyHash(target,old.reasoning);
 if(old.revision===req.expectedRevision+1&&old.hash===hash&&same(old.models,target))return old.revision;
 if(old.revision!==req.expectedRevision||old.hash!==req.expectedHash||!same(old.models,prior))throw Error("model_cutover_policy_changed");
 const response=await request("/api/core/models/settings",{initData,confirm:true,action:"set",revision:old.revision,models:target,reasoning:old.reasoning});
 if(!response.ok)throw Error("model_cutover_write_http_"+response.status);
 const updated=(await response.json()).requested;
 if(updated?.revision!==old.revision+1||updated.hash!==hash||!same(updated.models,target)||!same(updated.reasoning,old.reasoning)||updated.providers)throw Error("model_cutover_write_unverified");
 return updated.revision;
}
