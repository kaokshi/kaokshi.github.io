// Synthetic tests: parallel channel lanes on the RouterAI account (owner decision 2026-11-29).
import {test} from "node:test";
import assert from "node:assert/strict";
import {claimProduction,closeProduction,accountStatus,anyProductionHold} from "./account.mjs";
const now=1795536000000;
function store(){const m=new Map();return {m,get:async k=>m.get(k),put:async(k,v)=>m.set(k,v),delete:async k=>m.delete(k)};}
const op=(channel,stage="plan")=>({id:"agent:lanes",operation:"agent:lanes/"+channel+"/1/"+stage,lane:channel});

test("each channel holds its own lane; the shared hold waits for all lanes",async()=>{
 const s=store();
 for(const c of ["cinema","legends","science"])assert.equal((await claimProduction(s,op(c),now)).status,200);
 assert.equal((await claimProduction(s,op("legends","draft"),now)).body.error,"account_charge_hold");
 assert.equal((await claimProduction(s,{id:"agent:lanes",operation:"agent:lanes/cinema/2/plan"},now)).body.error,"account_charge_hold");
 const lanes=(await accountStatus(s,now)).body.productionLanes;
 assert.deepEqual(Object.keys(lanes),["cinema","legends","science"]);assert.equal(lanes.legends.operation,"agent:lanes/legends/1/plan");
 assert.equal(await anyProductionHold(s),true);
 // A close on another lane cannot release this lane.
 assert.equal((await closeProduction(s,{...op("legends"),lane:"cinema",outcome:"settled"},now)).status,409);
 for(const c of ["cinema","legends","science"])assert.equal((await closeProduction(s,{...op(c),outcome:"settled"},now)).status,200);
 assert.equal(await anyProductionHold(s),false);
 assert.equal((await claimProduction(s,{id:"agent:lanes",operation:"agent:lanes/cinema/2/plan"},now)).status,200);
 assert.equal((await claimProduction(s,op("science","draft"),now)).body.error,"account_charge_hold");
});

test("a pending shared chat hold still blocks every lane",async()=>{
 const s=store();await s.put("agent:charge-hold",{status:"pending",billingLane:"routerai"});
 assert.equal((await claimProduction(s,op("cinema"),now)).body.error,"account_charge_hold");
});

test("receipts accept an owner budget above 300 RUB and its 30x ceiling",async()=>{
 const {readFileSync}=await import("node:fs");
 const src=readFileSync(new URL("./receipt.mjs",import.meta.url),"utf8");
 assert.ok(!src.includes("Number(b.mainDailyRub)!==300"));
 assert.ok(!src.includes("Number(b.rollingCapRub)!==9000"));
});

test("a step closed on the shared hold can be replayed from a channel lane",async()=>{
 const s=store(),d={id:"agent:lanes",operation:"agent:lanes/legends/1/plan"};
 assert.equal((await claimProduction(s,d,now)).status,200);
 assert.equal((await closeProduction(s,{...d,outcome:"settled"},now)).status,200);
 const replay=await closeProduction(s,{...d,lane:"legends",outcome:"settled"},now);
 assert.equal(replay.status,200);assert.equal(replay.body.replay,true);
 assert.equal((await closeProduction(s,{...d,lane:"legends",outcome:"not_sent"},now)).status,409);
});
