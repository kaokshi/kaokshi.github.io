import {test} from "node:test";
import assert from "node:assert/strict";
import {AnalyticsHandler, DAILY_MS, RESERVATION_MS, STUDIO_CHANNELS, studioBridge} from "./studio-analytics.mjs";
import {openStudioState, sealStudioState} from "./studio-auth.mjs";
import {assertStudio, cloudSession, confirmReportMenu, dailyPeriodLabels, openPeriodControl,
                PERIOD_CONTROL, routeConfig, selectDailyPeriod, syncStudio, typeDailyRange} from "../scripts/zen_studio_sync.mjs";
import {miniApp} from "./miniapp.mjs";
import {HTML, CSS, JS} from "./ui.mjs";

const day = "2026-11-26";
const now = Date.parse(day + "T12:00:00Z");
const ids = Object.fromEntries(STUDIO_CHANNELS.map((channel, i) => [channel, "abc"[i].repeat(24)]));
const routes = Object.fromEntries(STUDIO_CHANNELS.map(channel => [channel,
 "https://dzen.ru/profile/editor/id/" + ids[channel] + "/publications-stat"]));
const key = "ab".repeat(32);
const mockSecret = "synthetic-cookie-secret";
// Ciphertext and session ids are random; escape them so a stray "+" or "." cannot break the pattern.
const escapeRe = value => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const raw = {cookies: [
 {domain: ".dzen.ru", name: "dzen", value: mockSecret, httpOnly: true, secure: true, expires: -1},
 {domain: "other.invalid", name: "other", value: "off-domain", httpOnly: true, secure: true, expires: -1},
], origins: [{origin: "https://dzen.ru", localStorage: []}, {origin: "https://other.invalid", localStorage: []}]};

class Storage {
 data = new Map();
 queue = Promise.resolve();
 async get(key) { return structuredClone(this.data.get(key)); }
 async transaction(update) {
  const result = this.queue.then(async () => {
   const data = structuredClone(this.data);
   const outcome = await update({get: async key => structuredClone(data.get(key)),
    put: async (key, value) => {
     if (key === this.failAt) throw Error("injected_write_failure");
     data.set(key, structuredClone(value));
    },
    delete: async key => data.delete(key)});
   this.data = data;
   return outcome;
  });
  this.queue = result.catch(() => {});
  return result;
 }
 history() { return [...this.data.keys()].filter(key => key.startsWith("history:")); }
}

function fixture() {
 const storage = new Storage();
 const sent = [];
 const requests = [];
 const env = {ZEN_STUDIO_SYNC_ENABLED: "true", ZEN_STUDIO_DISPATCH_TOKEN: "fixture-dispatch",
  TELEGRAM_OWNER_ID: "42", TELEGRAM_BOT_TOKEN: "fixture-telegram", ZEN_STUDIO_VAULT_KEY: key,
  DZEN_STUDIO_EXPORT_PATH: "/fixture/export", DZEN_STUDIO_EXPORT_LABEL: "Скачать XLSX"};
 for (const channel of STUDIO_CHANNELS) env["DZEN_" + channel.toUpperCase() + "_STATS_URL"] = routes[channel];
 const handler = new AnalyticsHandler({storage}, env, async (url, init) => {
  const body = JSON.parse(init.body);
  if (url.startsWith("https://api.telegram.org/")) {
   sent.push(body);
   return Response.json({ok: true});
  }
  requests.push({url, body});
  return new Response(null, {status: 204});
 }, () => now);
 const call = (verb, body) => handler.fetch(new Request("https://studio.internal/analytics/" + verb,
  body === undefined ? {} : {method: "POST", body: JSON.stringify(body)}));
 const body = async (verb, payload) => (await call(verb, payload)).json();
 return {env, handler, storage, sent, requests, call, body};
}

function report(channel, value = 3) {
 const metrics = {impressions: value, opens: 2, reads_and_views: 2, watch_minutes: 0.25};
 return {channel, channelId: ids[channel], digest: value.toString(16).padStart(64, "0"),
  start: "2026-11-20", end: day, dzen: metrics, all: {...metrics, comments: 0, subscriptions: 1, likes: 1}};
}

async function enroll(f) {
 const envelope = await sealStudioState(raw, key, routes.science);
 assert.deepEqual(await f.body("enroll", {envelope, generation: crypto.randomUUID()}), {ok: true});
 return envelope;
}

async function finish(f, mode, rows, extra = {}) {
 const run = crypto.randomUUID();
 const claim = await f.body("claim", {mode, run});
 assert.ok(claim.envelope, JSON.stringify(claim));
 assert.deepEqual(await f.body("reserve", {run, day, usedMs: 0}), {ok: true});
 return f.body("finish", {run, channelIds: ids, reports: rows, error: null, closed: true, elapsedMs: 2, ...extra});
}

test("AES-GCM seals only Dzen state and binds it to the approved original route", async () => {
 const first = await sealStudioState(raw, key, routes.science);
 const second = await sealStudioState(raw, key, routes.science);
 assert.notEqual(first.iv, second.iv);
 assert.doesNotMatch(JSON.stringify(first), /synthetic-cookie|off-domain/);
 assert.deepEqual(await openStudioState(first, key, routes.science), {cookies: [raw.cookies[0]], origins: [raw.origins[0]]});
 await assert.rejects(openStudioState(first, key, routes.cinema), /invalid_auth/);
 await assert.rejects(openStudioState(first, "bc".repeat(32), routes.science), /invalid_auth/);
 await assert.rejects(openStudioState({...first, ciphertext:
  (first.ciphertext[0] === "a" ? "b" : "a") + first.ciphertext.slice(1)}, key, routes.science), /invalid_auth/);
});

test("owner API and private runner API deny unauthorized requests before reading storage", async () => {
 const env = {ZEN_STUDIO_BRIDGE_SECRET: key, ZEN_STUDIO_ENROLL_SECRET: "bc".repeat(32),
  get REVIEW_JOURNAL() { throw Error("storage accessed"); }};
 const owner = new Request("https://example.invalid/api/analytics/refresh", {method: "POST", body: "{}"});
 assert.equal((await miniApp(owner, env)).status, 401);
 const runner = new Request("https://example.invalid/internal/zen-studio/enroll", {method: "POST",
  headers: {Authorization: "Bearer " + key}, body: "{}"});
 assert.equal((await studioBridge(runner, env)).status, 401);
});

test("three-channel acceptance gates hourly sync, stores history, and deduplicates replays", async () => {
 const f = fixture();
 const saved = await enroll(f);
 const denied = await f.body("claim", {mode: "all", run: crypto.randomUUID()});
 assert.equal(denied.error, "acceptance_required");
 assert.equal((await f.body("claim", {mode: "hourly", run: crypto.randomUUID()})).error, "acceptance_required");
 assert.equal((await f.body("claim", {mode: "all", run: crypto.randomUUID()})).error, "acceptance_required");
 assert.equal((await finish(f, "science", [report("science")])).ok, true);
 const full = STUDIO_CHANNELS.map(channel => report(channel));
 assert.equal((await finish(f, "all", full)).ok, true);
 assert.equal((await finish(f, "hourly", full)).ok, true);
 assert.equal(f.storage.history().length, 3);
 assert.equal((await finish(f, "hourly", STUDIO_CHANNELS.map(channel => report(channel, 6)))).ok, true);
 assert.equal(f.storage.history().length, 6);
 const status = await f.body("status");
 assert.equal(status.acceptedChannels, 3);
 assert.equal(status.channels[2].history.length, 2);
 assert.equal(status.channels[0].latest.dzen.impressions, 6);
 assert.ok(status.lastSuccess && status.manualAvailable);
 assert.doesNotMatch(JSON.stringify(status), new RegExp([mockSecret, saved.ciphertext.slice(0, 24), ids.science].map(escapeRe).join("|")));
 assert.equal((await f.call("refresh", {})).status, 202);
 assert.equal((await f.call("refresh", {})).status, 409);
 assert.deepEqual(f.requests[0].body, {ref: "main", inputs: {mode: "hourly"}});
});

test("bad channel binding and interrupted document writes preserve the last good result", async () => {
 const f = fixture();
 await enroll(f);
 assert.ok((await finish(f, "science", [report("science")])).ok);
 const full = STUDIO_CHANNELS.map(channel => report(channel));
 assert.ok((await finish(f, "all", full)).ok);
 const previous = await f.body("status");
 const mismatched = full.map(row => row.channel === "legends" ? {...row, channelId: ids.science} : row);
 assert.equal((await finish(f, "hourly", mismatched)).error, "workbook_invalid");
 assert.deepEqual((await f.body("status")).channels, previous.channels);
 const next = STUDIO_CHANNELS.map(channel => report(channel, 6));
 f.storage.failAt = "history:legends:" + next[1].digest;
 assert.equal((await finish(f, "hourly", next)).error, "studio_unavailable");
 assert.equal(f.storage.history().length, 3);
 assert.equal((await f.body("status")).lastSuccess, previous.lastSuccess);
 assert.deepEqual((await f.body("status")).channels, previous.channels);
});

test("budget exhaustion skips allocation, accounts for unconfirmed time, and keeps history", async () => {
 const f = fixture();
 await enroll(f);
 assert.ok((await finish(f, "science", [report("science")])).ok);
 const run = crypto.randomUUID();
 assert.ok((await f.body("claim", {mode: "science", run})).envelope);
 const exhausted = await f.body("reserve", {run, day, usedMs: DAILY_MS - RESERVATION_MS});
 assert.equal(exhausted.error, "quota_low");
 assert.equal((await f.body("finish", {run, error: "quota_low"})).error, "quota_low");
 assert.equal(f.storage.history().length, 1);
 assert.equal((await f.body("status")).quota.remainingMs, RESERVATION_MS - 2);
 assert.equal((await f.call("refresh", {})).status, 409);
});

test("the reservation of a timed-out lease is returned", async () => {
 // An interrupted run cannot be finished, so its reserved time must go back
 // to the day. Otherwise the daily limit is exhausted by reservations that
 // were never spent.
 const storage = new Storage();
 const env = {ZEN_STUDIO_SYNC_ENABLED: "true", ZEN_STUDIO_DISPATCH_TOKEN: "fixture-dispatch",
  TELEGRAM_OWNER_ID: "42", TELEGRAM_BOT_TOKEN: "fixture-telegram", ZEN_STUDIO_VAULT_KEY: key,
  DZEN_STUDIO_EXPORT_PATH: "/fixture/export", DZEN_STUDIO_EXPORT_LABEL: "Скачать XLSX"};
 for (const channel of STUDIO_CHANNELS) env["DZEN_" + channel.toUpperCase() + "_STATS_URL"] = routes[channel];
 let clock = now;
 const handler = new AnalyticsHandler({storage}, env, async () => Response.json({ok: true}), () => clock);
 const call = async (verb, payload) => (await handler.fetch(new Request("https://studio.internal/analytics/" + verb,
  payload === undefined ? {} : {method: "POST", body: JSON.stringify(payload)}))).json();
 const status = async () => (await handler.fetch(new Request("https://studio.internal/analytics/status"))).json();
 const f = {env, storage, body: call, status};
 await enroll(f);
 const run = crypto.randomUUID();
 assert.ok((await f.body("claim", {mode: "science", run})).envelope);
 const today = new Date(now).toISOString().slice(0, 10);
 assert.ok((await f.body("reserve", {run, day: today, usedMs: 0})).ok);
 assert.equal((await status()).quota.remainingMs, DAILY_MS - RESERVATION_MS);
 // The lease times out without a finish. The next claim returns the reserved
 // time, because it was never spent.
 clock = now + 200000;
 const next = crypto.randomUUID();
 assert.ok((await f.body("claim", {mode: "science", run: next})).envelope);
 assert.equal((await status()).quota.remainingMs, DAILY_MS);
 // The next reservation books the time again.
 assert.ok((await f.body("reserve", {run: next, day: today, usedMs: 0})).ok);
 assert.equal((await status()).quota.remainingMs, DAILY_MS - RESERVATION_MS);
});

test("expiry notifies once, challenge stops, and an uncertain close blocks the next lease", async () => {
 const f = fixture();
 await enroll(f);
 assert.equal((await finish(f, "science", [], {error: "auth_expired"})).error, "auth_expired");
 assert.equal((await f.body("status")).authorization, "expired");
 assert.equal((await f.body("claim", {mode: "science", run: crypto.randomUUID()})).error, "auth_missing");
 assert.equal(f.sent.length, 1);
 assert.equal(f.sent[0].chat_id, "42");
 await enroll(f);
 assert.equal((await finish(f, "science", [], {error: "challenge"})).error, "challenge");
 assert.equal(f.sent.length, 1);
 assert.equal((await f.body("status")).authorization, "challenge");
 await enroll(f);
 assert.equal((await finish(f, "science", [], {error: "session_failed", closed: false})).error, "closure_unconfirmed");
 assert.equal((await f.body("claim", {mode: "science", run: crypto.randomUUID()})).error, "closure_unconfirmed");
});

test("all cloud stages use the approved session and emit only safe diagnostics", async () => {
 const f = fixture();
 await enroll(f);
 const sid = crypto.randomUUID();
 const calls = [];
 let active = false;
 let clock = now;
 const client = {root: "https://fixture.invalid/devtools/browser",
  usage: async () => 35,
  active: async () => active ? [sid] : [],
  connect: async id => {
   assert.equal(id, sid);
   return {newContext: async options => {
    assert.equal(options.storageState.cookies[0].value, mockSecret);
    return {};
   }, close: async () => {}};
  },
  call: async (url, method) => {
   if (method === "POST") {
    assert.ok(url.endsWith("?keep_alive=10000"));
    active = true;
    calls.push("POST");
    return {sessionId: sid};
   }
   if (method === "DELETE") {
    active = false;
    calls.push("DELETE");
    return {status: "closing"};
   }
   throw Error("HTTP_404");
  }};
 const d = await syncStudio({mode: "science", env: f.env, request: f.body, client, now: () => ++clock,
  scan: async () => [report("science")]});
 assert.equal(d.status, "passed");
 assert.ok(d.closed);
 assert.deepEqual(calls, ["POST", "DELETE"]);
 assert.doesNotMatch(JSON.stringify(d), new RegExp([mockSecret, sid, ids.science].map(escapeRe).join("|")));
});

test("unknown allocation remains unconfirmed and never starts a second browser", async () => {
 const r = await cloudSession({client: {call: async () => { throw Error("HTTP_TIMEOUT"); }},
  scan: async () => {throw Error("unexpected");}});
 assert.equal(r.error, "closure_unconfirmed");
 assert.equal(r.allocated, false);
 assert.equal(r.attempted, true);
 assert.equal(r.closed, false);
});

test("route mismatch, login and CAPTCHA stop independently", async () => {
 const f = fixture();
 assert.deepEqual(Object.keys(routeConfig(f.env, "all").selected), STUDIO_CHANNELS);
 const location = (url, text) => ({url: () => url, locator: () => ({innerText: async () => text}),
  getByRole: () => ({or: () => ({filter: () => ({count: async () => 0})})})});
 const route = {url: routes.science};
 await assert.rejects(assertStudio(location(routes.cinema, "Статистика"), route), /channel_mismatch/);
 await assert.rejects(assertStudio(location("https://passport.yandex.ru/auth", "Вход"), route), /auth_expired/);
 await assert.rejects(assertStudio(location(routes.science, "подтвердите, что вы не робот"), route), /challenge/);
 await assertStudio(location(routes.science, "Статистика"), route);
 // Dzen adds view parameters after login; the same channel path still passes.
 await assertStudio(location(routes.science + "?statType=publications&publicationsSelectedField=impressions", "Статистика"), route);
 await assert.rejects(assertStudio(location(routes.cinema + "?statType=publications", "Статистика"), route), /channel_mismatch/);
 await assert.rejects(assertStudio(location(routes.science + "/other?statType=publications", "Статистика"), route), /channel_mismatch/);
});

test("statistics uses the existing themed app, owner endpoint and accessible controls", () => {
 assert.match(HTML, /data-tab="analytics"/);
 assert.match(HTML, /id="dzen-sync-status" role="status"/);
 assert.match(HTML, /id="dzen-sync-refresh" type="button" disabled/);
 assert.match(CSS, /\.analytics-metrics[^}]+var\(--txt\)/);
 assert.match(JS, /\/api\/analytics\/refresh/);
 assert.doesNotThrow(() => new Function(JS));
});

test("the period control is recognised by the window it shows", () => {
 assert.equal(PERIOD_CONTROL.test("30 дней"), true);
 assert.equal(PERIOD_CONTROL.test("7 дней"), true);
 assert.equal(PERIOD_CONTROL.test("1 день"), true);
 assert.equal(PERIOD_CONTROL.test("3 месяца"), true);
 // The export control and the report table must not be mistaken for it.
 assert.equal(PERIOD_CONTROL.test("Отчёт"), false);
 assert.equal(PERIOD_CONTROL.test("Данные в таблице за период по 3 декабря"), false);
 assert.equal(PERIOD_CONTROL.test("Всего за 30 дней"), false);
});

test("the daily range is typed into both date fields", async () => {
 const filled = [];
 const fields = [{placeholder: "с даты", ariaLabel: ""}, {placeholder: "по дату", ariaLabel: ""},
                 {placeholder: "Поиск публикаций", ariaLabel: ""}];
 const values = new Map();
 const page = {
  locator: () => ({filter: () => ({count: async () => fields.length,
   nth: i => ({getAttribute: async name => name === "placeholder" ? fields[i].placeholder : fields[i].ariaLabel,
               fill: async value => { filled.push([i, value]); values.set(i, value); },
               inputValue: async () => values.get(i) || ""})})}),
  getByRole: () => ({filter: () => ({count: async () => 0})})};
 assert.equal(await typeDailyRange(page, "2026-12-05"), true);
 // Only the two date fields are filled; the search field is left alone.
 assert.deepEqual(filled, [[0, "2026-12-05"], [1, "2026-12-05"]]);
 // Without a date field nothing is typed and the window is not changed.
 const none = {locator: () => ({filter: () => ({count: async () => 1,
   nth: () => ({getAttribute: async () => "Поиск публикаций", fill: async () => {},
               inputValue: async () => ""})})})};
 assert.equal(await typeDailyRange(none, "2026-12-05"), false);
});

test("the period control is opened before the day is chosen", async () => {
 const clicks = [];
 const control = {getByText: pattern => ({filter: () => ({
   count: async () => 1,
   first: () => ({click: async () => clicks.push(String(pattern))})})})};
 assert.equal(await openPeriodControl(control, {pause: async () => {}}), true);
 assert.equal(clicks.length, 1);
 // Two matching controls are ambiguous and are not clicked.
 const twice = {getByText: () => ({filter: () => ({
   count: async () => 2,
   first: () => ({click: async () => clicks.push("ambiguous")})})})};
 assert.equal(await openPeriodControl(twice, {pause: async () => {}}), false);
 assert.equal(clicks.length, 1);
});

test("the daily period is selected only when one visible option matches", async () => {
 // A stub of the page API: a label is visible only when it is listed, and a
 // label listed twice is ambiguous.
 const page = labels => {
  const clicks = [];
  return {clicks, getByText: text => ({filter: () => ({
    count: async () => labels.filter(label => label === text).length,
    first: () => ({click: async () => clicks.push(text)})})})};
 };
 const pause = async () => {};
 const single = page(["За день"]);
 assert.equal(await selectDailyPeriod(single, {pause}), true);
 assert.deepEqual(single.clicks, ["За день"]);
 // No daily option at all: the run fails closed instead of exporting a monthly
 // report and presenting it as a daily one.
 const none = page(["За месяц"]);
 assert.equal(await selectDailyPeriod(none, {pause}), false);
 assert.deepEqual(none.clicks, []);
 // An ambiguous label is not clicked either.
 const twice = page(["За день", "За день"]);
 assert.equal(await selectDailyPeriod(twice, {pause}), false);
 assert.deepEqual(twice.clicks, []);
 // The wording can be corrected through the environment without a code change.
 assert.deepEqual(dailyPeriodLabels({DZEN_STUDIO_DAILY_PERIOD_LABELS: "Сутки|День"}), ["Сутки", "День"]);
 assert.deepEqual(dailyPeriodLabels({DZEN_STUDIO_DAILY_PERIOD_LABELS: "  "}), dailyPeriodLabels({}));
});

test("Dzen report menu: confirm exactly one other same-label item, refuse ambiguity", async () => {
 const box = (x, y) => ({x, y, width: 80, height: 30});
 const page = items => {
  const clicks = [];
  return {clicks, getByText: () => ({filter: () => ({count: async () => items().length,
   nth: i => ({boundingBox: async () => items()[i], click: async () => clicks.push(i)})})})};
 };
 const control = {first: () => ({boundingBox: async () => ({x: 1160, y: 190, width: 110, height: 44})})};
 const pause = async () => {};
 let calls = 0;
 const menuPage = page(() => (++calls > 1 ? [box(1200, 200), box(1100, 565)] : [box(1200, 200)]));
 assert.equal(await confirmReportMenu(menuPage, "Отчёт", control, () => false, {pause}), true);
 assert.deepEqual(menuPage.clicks, [1]);
 const single = page(() => [box(1200, 200)]);
 assert.equal(await confirmReportMenu(single, "Отчёт", control, () => false, {pause, attempts: 3}), false);
 assert.deepEqual(single.clicks, []);
 let got = false;
 const done = page(() => [box(1200, 200), box(1100, 565)]);
 assert.equal(await confirmReportMenu(done, "Отчёт", control, () => got, {pause}), true);
 got = true;
 const finished = page(() => [box(1200, 200), box(1100, 565)]);
 assert.equal(await confirmReportMenu(finished, "Отчёт", control, () => got, {pause}), false);
 assert.deepEqual(finished.clicks, []);
 const ambiguous = page(() => [box(1200, 200), box(1100, 500), box(1100, 565)]);
 await assert.rejects(confirmReportMenu(ambiguous, "Отчёт", control, () => false, {pause}), /export_unverified/);
 assert.deepEqual(ambiguous.clicks, []);
});

test("the Studio watermark, not the runner date, sets the reporting day",async()=>{
 const {reportDate}=await import("../scripts/zen_studio_sync.mjs");
 const stamp=Date.parse("2026-12-13T21:15:00Z");
 assert.equal(reportDate("Данные в таблице за период по 11 декабря",stamp),"2026-12-11");
 assert.equal(reportDate("",stamp),"2026-12-13");
 assert.equal(reportDate("Данные в таблице за период по 31 декабря",Date.parse("2027-01-02T03:00:00Z")),"2026-12-31");
 assert.throws(()=>reportDate("Данные в таблице за период по 31 февраля",stamp));
});

test("daily snapshots collapse revisions without discarding other dates or importing period totals", async()=>{
 const f=fixture();
 await enroll(f);
 const save=async(date,n)=>finish(f,"science",[{...report("science",n),start:date,end:date}]);
 await save("2026-11-18",12);
 await save("2026-11-19",13);
 await save("2026-11-19",14);
 await finish(f,"science",[report("science",15)]);
 const result=(await f.body("status")).channels.find(row=>row.channel==="science");
 assert.deepEqual(result.daily.map(r=>[r.end,r.dzen.impressions]),[["2026-11-19",14],["2026-11-18",12]]);
 assert.equal(result.latest.dzen.impressions,15);
});

test("aggregate-only daily reports preserve missing Dzen metrics", async()=>{
 const f=fixture();
 await enroll(f);
 await finish(f,"science",[{...report("science",12),start:day,end:day,dzen:null}]);
 const row=(await f.body("status")).channels.find(c=>c.channel==="science").daily[0];
 assert.equal(row.dzen,null);
 assert.ok(Number.isFinite(row.all.opens));
});

test("empty daily export neither binds a channel nor erases previously verified data",async()=>{
 const f=fixture();
 await enroll(f);
 const empty={channel:"science",start:day,end:day,empty:true};
 assert.equal((await finish(f,"science",[empty])).ok,false);
 await finish(f,"science",[report("science")]);
 await finish(f,"all",STUDIO_CHANNELS.map(c=>report(c)));
 const rows=STUDIO_CHANNELS.map(c=>c==="science"?empty:{...report(c,7),start:day});
 assert.equal((await finish(f,"hourly",rows)).ok,true);
 const status=await f.body("status");
 assert.equal(status.channels.find(c=>c.channel==="science").emptyDate,day);
 assert.equal(status.channels.find(c=>c.channel==="science").latest.dzen.impressions,3);
 assert.equal(status.channels.filter(c=>c.daily.length).length,2);
 assert.equal((await finish(f,"hourly",rows.map(r=>r.empty?{...r,all:{}}:r))).ok,false);
});
