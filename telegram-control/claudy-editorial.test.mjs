// Synthetic tests for the Claudy editorial executor route: its own single-flight
// lock and the per-role provider pin. No network, keys or article content.
import {test} from "node:test";
import assert from "node:assert/strict";
import {claimProduction,closeProduction,accountStatus,CLAUDY_EDITORIAL_LOCK,CLAUDY_EDITORIAL_IN_FLIGHT_MS} from "./account.mjs";
import {DEFAULT_MODELS,DEFAULT_REASONING_POLICY,policyHash,normalizeProviders,validateModels,defaultCatalogue,readModels,writeModels} from "./model-settings.mjs";
import {requestedSettingsIn,settingsForPinIn,financialHoldIn} from "./settings-sync.mjs";

const now=1795536000000;
const lane="claudy_editorial";
const op={id:"agent:fixture",operation:"agent:fixture/legends/1/plan"};
function fixture(){
 const m=new Map();let tail=Promise.resolve();
 const s={get:async k=>m.get(k),put:async(k,v)=>m.set(k,v),delete:async k=>m.delete(k),
  list:async({prefix})=>new Map([...m].filter(([k])=>k.startsWith(prefix))),
  transaction:f=>{const p=tail.then(()=>f(s));tail=p.catch(()=>{});return p;}};
 return {s,m};
}
// Shared with tests/test_editorial_claudy_executor.py (hash parity with Python).
const SONNET="anthropic/claude-sonnet-5.5";
const MODELS={plan:SONNET,draft:SONNET,edit:"deepseek/deepseek-v4-pro-0813",visual_plan:SONNET,images:"bytedance-seed/seedream-5-0-flash"};
const REASONING={plan:"off",draft:"low",edit:"low",visual_plan:"low",images:"off"};
const ROUTES={plan:"claudy",draft:"claudy",edit:"routerai",visual_plan:"claudy",images:"routerai"};
const PROVIDER_HASH="ca5d5f358e7bae2ef9b08375149936b404159999f38cb9fe9a512567ed106511";

test("Claudy editorial lane is single flight, separate from RouterAI production and chat",async()=>{
 const {s}=fixture(),claim=d=>s.transaction(tx=>claimProduction(tx,d,now,{claudyEnabled:true}));
 await s.put("account:production-hold",{id:"agent:other",operation:"agent:other/science/1/plan",startedAt:now});
 await s.put("agent:charge-hold",{id:"chat",status:"unknown",billingLane:"routerai"});
 const [a,b]=await Promise.all([claim({...op,lane}),claim({...op,operation:op.id+"/legends/1/draft",lane})]);
 assert.deepEqual([a.status,b.status],[200,409]);
 assert.equal((await s.get(CLAUDY_EDITORIAL_LOCK)).operation,op.operation);
 // A RouterAI close cannot release the Claudy lock and vice versa.
 assert.equal((await closeProduction(s,{...op,outcome:"settled"},now)).status,409);
 assert.equal((await closeProduction(s,{...op,outcome:"settled",lane},now)).status,200);
 assert.equal((await closeProduction(s,{...op,outcome:"settled",lane},now)).body.replay,true);
 // A replayed close is idempotent and touches no lock.
 assert.equal((await closeProduction(s,{...op,outcome:"settled"},now)).body.replay,true);
 assert.equal(await s.get(CLAUDY_EDITORIAL_LOCK),undefined);
 assert.equal((await s.get("account:production-hold")).id,"agent:other");
 assert.equal((await claim({...op,lane})).body.error,"account_operation_seen");
});

test("Claudy lane needs the explicit flag and rejects unknown lanes",async()=>{
 const {s}=fixture();
 assert.equal((await claimProduction(s,{...op,lane},now)).body.error,"claudy_editorial_disabled");
 assert.equal((await claimProduction(s,{...op,lane:"other"},now,{claudyEnabled:true})).status,400);
 assert.equal(await s.get(CLAUDY_EDITORIAL_LOCK),undefined);
});

test("after an uncertain release the next Claudy baseline waits for in-flight completion",async()=>{
 const {s}=fixture(),second={...op,operation:op.id+"/legends/1/draft",lane};
 await claimProduction(s,{...op,lane},now,{claudyEnabled:true});
 await closeProduction(s,{...op,outcome:"bounded_uncertain",lane},now);
 assert.equal((await claimProduction(s,second,now+1000,{claudyEnabled:true})).body.error,"claudy_request_may_be_in_flight");
 assert.equal((await claimProduction(s,second,now+CLAUDY_EDITORIAL_IN_FLIGHT_MS,{claudyEnabled:true})).status,200);
});

test("account status and model-policy guards see the Claudy editorial hold",async()=>{
 const {s}=fixture();
 await claimProduction(s,{...op,lane},now,{claudyEnabled:true});
 const status=(await accountStatus(s,now)).body;
 assert.deepEqual(status.claudyEditorial,{id:op.id,operation:op.operation,startedAt:now});
 assert.equal(status.production,null);
 assert.equal(await financialHoldIn(s),"financial_hold");
});

test("provider pin keeps legacy hashes and matches the Python canonical form",async()=>{
 assert.equal(await policyHash(MODELS,REASONING,ROUTES),PROVIDER_HASH);
 assert.equal(await policyHash(DEFAULT_MODELS,DEFAULT_REASONING_POLICY),await policyHash(DEFAULT_MODELS,DEFAULT_REASONING_POLICY,null));
 assert.deepEqual(normalizeProviders({plan:"routerai"}),{ok:true,providers:null});
 assert.deepEqual(normalizeProviders({draft:"claudy"}).providers,{plan:"routerai",draft:"claudy",edit:"routerai",visual_plan:"routerai",images:"routerai"});
 assert.equal(normalizeProviders({draft:"openai"}).ok,false);
 assert.equal(normalizeProviders({unknown:"claudy"}).ok,false);
});

test("Claudy roles are selectable only behind the flag and only for configured Claude models",()=>{
 const catalogue=defaultCatalogue();
 const models={...DEFAULT_MODELS,plan:SONNET,visual_plan:SONNET};
 const providers={...normalizeProviders({plan:"claudy",visual_plan:"claudy"}).providers};
 assert.equal(validateModels(models,catalogue).error,"unknown_price");
 assert.equal(validateModels(models,catalogue,{providers}).error,"claudy_execution_disabled");
 assert.equal(validateModels(models,catalogue,{providers,claudyEnabled:true}).ok,true);
 assert.equal(validateModels({...models,plan:"anthropic/claude-haiku-5.5"},catalogue,{providers,claudyEnabled:true}).error,"claudy_model_not_configured");
 assert.equal(validateModels({...models,edit:SONNET,draft:SONNET},catalogue,{providers,claudyEnabled:true}).error,"editor_not_independent");
});

test("owner saves a Claudy route; the pinned order carries it and the history hash stays valid",async()=>{
 const {s}=fixture();
 const before=await readModels(s,defaultCatalogue(),{claudyEnabled:true});
 assert.equal(before.claudyExecutionEnabled,true);assert.equal(before.effectiveTransport,"routerai");
 const models={...DEFAULT_MODELS,plan:SONNET};
 const denied=await writeModels(s,{confirm:true,revision:0,action:"set",models,reasoning:DEFAULT_REASONING_POLICY,providers:{plan:"claudy"}},now,defaultCatalogue());
 assert.equal(denied.body.error,"claudy_execution_disabled");
 const saved=await writeModels(s,{confirm:true,revision:0,action:"set",models,reasoning:DEFAULT_REASONING_POLICY,providers:{plan:"claudy"}},now,defaultCatalogue(),{claudyEnabled:true});
 assert.equal(saved.status,200);
 assert.equal(saved.body.requested.providers.plan,"claudy");
 assert.equal(saved.body.requested.hash,await policyHash(models,DEFAULT_REASONING_POLICY,saved.body.requested.providers));
 const wire=await requestedSettingsIn(s);
 assert.deepEqual(wire.providers,saved.body.requested.providers);
 const pinned=await settingsForPinIn(s,{models:{revision:1,hash:saved.body.requested.hash}});
 assert.equal(pinned.providers.plan,"claudy");
 // Switching every role back to RouterAI drops the map and the RouterAI price gate applies again.
 const back=await writeModels(s,{confirm:true,revision:1,action:"set",models:DEFAULT_MODELS,reasoning:DEFAULT_REASONING_POLICY,providers:{plan:"routerai"}},now,defaultCatalogue(),{claudyEnabled:true});
 assert.equal(back.status,200);assert.equal(back.body.requested.providers,undefined);
 assert.equal(back.body.requested.hash,await policyHash(DEFAULT_MODELS,DEFAULT_REASONING_POLICY));
 assert.equal((await requestedSettingsIn(s)).providers,undefined);
 // Rolling back restores the Claudy route with the original hash.
 const rolled=await writeModels(s,{confirm:true,revision:2,action:"rollback",targetRevision:1},now,defaultCatalogue(),{claudyEnabled:true});
 assert.equal(rolled.body.requested.providers.plan,"claudy");
});

test("a tampered provider map breaks the history hash",async()=>{
 const {s}=fixture();
 const models={...DEFAULT_MODELS,plan:SONNET};
 await writeModels(s,{confirm:true,revision:0,action:"set",models,reasoning:DEFAULT_REASONING_POLICY,providers:{plan:"claudy"}},now,defaultCatalogue(),{claudyEnabled:true});
 const entry=await s.get("models:history:000000000001");
 await s.put("models:history:000000000001",{...entry,providers:{...entry.providers,plan:"routerai"}});
 await assert.rejects(()=>settingsForPinIn(s,{models:{revision:1,hash:entry.hash}}));
});

test("owner budget view is what the executor reads at run start",async()=>{
 const {ownerBudgetView,initialBudget}=await import("./budget.mjs");
 assert.deepEqual(ownerBudgetView(initialBudget()),{schema:"zen-core/budget-policy-v1",mainKop:30000,reserveKop:5000,version:0,ownerSaved:false});
 assert.equal(ownerBudgetView({mainKop:150000,reserveKop:5000,version:3,ownerSaved:true}).mainKop,150000);
 assert.equal(ownerBudgetView({mainKop:50,reserveKop:5000}),null);
});
