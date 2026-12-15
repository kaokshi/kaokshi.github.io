import test from "node:test";
import assert from "node:assert/strict";
import {createHash, createHmac} from "node:crypto";
import worker from "./worker.mjs";
import {AnalyticsHandler, STUDIO_CHANNELS} from "./studio-analytics.mjs";
import {sealStudioState} from "./studio-auth.mjs";

const date = "2026-12-11";
const nextDate = "2026-12-12";
const firstObservation = Date.parse("2026-12-13T10:00:00Z");
const secret = "ab".repeat(32);
const ids = Object.fromEntries(STUDIO_CHANNELS.map((channel, i) => [channel, "abc"[i].repeat(24)]));

function report(channel, count = 10, end = date, start = end) {
 const stats = {impressions: count, opens: 2, reads_and_views: 1, watch_minutes: 0.5};
 return {channel, channelId: ids[channel], digest: createHash('sha256').update([channel,count,start,end].join('|')).digest('hex'),
  start, end, all: {...stats, subscriptions: 0, likes: 0, comments: 0}, dzen: stats};
}

async function connection() {
 let now = firstObservation;
 let data = new Map(), writes = 0;
 const store = {
  get: async k => structuredClone(data.get(k)),
  transaction: async apply => {
   const next = structuredClone(data);
   const answer = await apply({
    get: async k => structuredClone(next.get(k)),
    put: async (k, v) => {writes++; next.set(k, structuredClone(v));},
    delete: async k => {writes++; next.delete(k);}
   });
   data = next;
   return answer;
  }
 };
 const env = {TELEGRAM_OWNER_ID: "7", TELEGRAM_BOT_TOKEN: "synthetic",
  ZEN_STUDIO_ENROLL_SECRET: secret, ZEN_STUDIO_BRIDGE_SECRET: secret,
  ZEN_STUDIO_SYNC_ENABLED: "true"};
 const handler = new AnalyticsHandler({storage: store}, env, () => {throw Error("unexpected network");}, () => now);
 env.REVIEW_JOURNAL = {idFromName: x => x, get: x => {
  assert.equal(x, "zen-studio-analytics-v1");
  return {fetch: (url, opts) => handler.fetch(new Request(url, {...opts, duplex:"half"}))};
 }};
 const root = "https://studio-fixture.invalid";
 const send = async (action, input) => {
  const request = new Request(root + "/internal/zen-studio/" + action, {method: "POST",
   headers: {Authorization: "Bearer " + secret}, body: JSON.stringify(input)});
  const res = await worker.fetch(request, env);
  return {...await res.json(), status: res.status};
 };
 async function status() {
  const before = writes;
  const initData = new URLSearchParams({auth_date: String(Math.floor(Date.now()/1000)), user: '{"id":7,"is_bot":false}'});
  const message = [...initData].sort(([a],[b]) => a.localeCompare(b)).map(([k,v])=>k+"="+v).join("\n");
  const key = createHmac("sha256","WebAppData").update(env.TELEGRAM_BOT_TOKEN).digest();
  initData.set("hash", createHmac("sha256", key).update(message).digest("hex"));
  const request = new Request(root + "/api/analytics", {method:"POST",body:JSON.stringify({initData: initData.toString()})});
  const r = await worker.fetch(request, env);
  assert.equal(r.status, 200);
  assert.equal(writes, before, "the owner read must not rewrite history");
  return r.json();
 }
 async function collect(reports, mode = "hourly") {
  now += 60_000;
  const run = crypto.randomUUID();
  assert.ok((await send("claim", {mode, run})).envelope);
  assert.ok((await send("reserve", {run, day:new Date(now).toISOString().slice(0,10), usedMs:0})).ok);
  return send("finish", {run, closed:true, elapsedMs:5, error:null, channelIds:ids, reports});
 }
 const route = "https://dzen.ru/profile/editor/id/" + ids.science + "/publications-stat";
 const envelope = await sealStudioState({cookies:[{domain:'.dzen.ru',name:'test', value:'synthetic', httpOnly:true, secure:true, expires:-1}],origins:[]}, secret, route);
 assert.ok((await send("enroll",{envelope,generation:crypto.randomUUID()})).ok);
 assert.ok((await collect([report("science")], "science")).ok);
 assert.ok((await collect(STUDIO_CHANNELS.map(c=>report(c)), "all")).ok);
 return {status, collect, count:() => [...data.keys()].filter(k=>k.startsWith("history:")).length};
}

test("a replay of a superseded daily export cannot roll back numbers or renew their timestamp", async () => {
 const state = await connection();
 const historyCount = state.count();
 const older = report("science");
 const newer = report("science",25);
 assert.ok((await state.collect([newer],"science")).ok);
 const good = (await state.status()).channels.find(r=>r.channel==="science");
 assert.equal(good.daily[0].dzen.impressions,25);
 assert.ok((await state.collect([older],"science")).ok);
 const after = (await state.status()).channels.find(r=>r.channel==="science");
 assert.equal(after.daily[0].dzen.impressions,25);
 assert.deepEqual(after,good);
 assert.equal(state.count(),historyCount+1);
});

test("replaying the latest identical workbook refreshes collection, not the evidence timestamp", async () => {
 const state = await connection();
 const before = await state.status();
 assert.ok((await state.collect(STUDIO_CHANNELS.map(c=>report(c)))).ok);
 const after = await state.status();
 assert.ok(after.lastCollection>before.lastCollection);
 assert.deepEqual(after.channels,before.channels);
});

test("a conflicting replay cannot rewrite one channel or partially replace the others", async () => {
 const state = await connection();
 const before = await state.status();
 const count = state.count();
 assert.deepEqual((await state.collect([{...report("science"),end:nextDate,start:nextDate}],"science")).error,"workbook_invalid");
 const changed = report("science");
 changed.all = {...changed.all, impressions:31};
 changed.dzen = {...changed.dzen, impressions:31};
 assert.deepEqual((await state.collect(STUDIO_CHANNELS.map(c=>c==="science"?changed:report(c,99)))).error,"workbook_invalid");
 assert.deepEqual((await state.status()).channels,before.channels);
 assert.equal(state.count(),count);
});

test("a replay cannot clear another calendar day's explicit empty report or borrow metrics from it", async () => {
 const state = await connection();
 const missing = {channel:"science",empty:true,start:nextDate,end:nextDate};
 assert.ok((await state.collect(STUDIO_CHANNELS.map(c=>c==="science"?missing:report(c,12,nextDate)))).ok);
 assert.ok((await state.collect([report("science")],"science")).ok);
 const after = (await state.status()).channels.find(r=>r.channel==="science");
 assert.equal(after.emptyDate,nextDate);
 assert.equal(after.daily[0].end,date);
 assert.equal(after.daily[0].dzen.impressions,10);
});

test("a genuinely corrected workbook updates the same day and can end that day's empty state", async () => {
 const state = await connection();
 const missing = {channel:"science",empty:true,start:nextDate,end:nextDate};
 assert.ok((await state.collect(STUDIO_CHANNELS.map(c=>c==="science"?missing:report(c,12,nextDate)))).ok);
 assert.ok((await state.collect([report("science",22,nextDate)],"science")).ok);
 const row = (await state.status()).channels.find(r=>r.channel==="science");
 assert.equal(row.emptyDate,null);
 assert.deepEqual(row.daily.map(r=>[r.end,r.dzen.impressions]),[[nextDate,22],[date,10]]);
});

test("replaying an old export preserves a newer dated report beyond the recent export cache", async () => {
 const state = await connection();
 assert.ok((await state.collect([report("science",25)],"science")).ok);
 for(let i=1;i<=13;i++)
  assert.ok((await state.collect([report("science",50+i,nextDate)],"science")).ok);
 const before = (await state.status()).channels.find(r=>r.channel==="science");
 assert.ok(!before.history.some(r=>r.end===date), "original day aged out of recent exports");
 assert.ok((await state.collect([report("science")],"science")).ok);
 const after = (await state.status()).channels.find(r=>r.channel==="science");
 assert.deepEqual(after,before);
 assert.equal(after.daily.find(r=>r.end===date).dzen.impressions,25);
});
