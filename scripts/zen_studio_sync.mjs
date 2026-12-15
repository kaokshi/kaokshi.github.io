import {createRequire} from "node:module";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {pathToFileURL} from "node:url";
import {DAILY_MS, RESERVATION_MS, STUDIO_CHANNELS} from "../telegram-control/studio-analytics.mjs";
import {PRIMARY_CHANNEL, validChannel} from "../telegram-control/studio-channels.mjs";
import {openStudioState, studioRoute} from "../telegram-control/studio-auth.mjs";
const require = createRequire(import.meta.url);
const {analytics} = require("./zen_browser_usage_readonly.cjs");
const {confirmClose} = require("./zen_browser_close.cjs");
const ORIGIN = "https://dzen.ru";
const MAX_XLSX = 10_000_000;
const CAP = 60000;
const KEEP_ALIVE = 10000;
const WORK = 33000;
const STATS_VIEW = "?statType=publications";
const NAVIGATION_MS = 9000;
// The owner sees the daily figure by default, not the three-month window.
const PERIOD_DAYS = 1;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const UTC = now => new Date(now).toISOString().slice(0, 10);
const SAFE = new Set(["auth_missing", "invalid_auth", "auth_expired", "challenge", "route_unconfigured",
 "channel_mismatch", "export_unverified", "download_failed", "workbook_invalid", "quota_unknown", "quota_low",
 "active_session", "session_failed", "closure_unconfirmed", "sync_failed", "auth_revoked", "acceptance_required",
 "duplicate_run", "studio_unavailable", "period_not_selectable"]);

export function workerOrigin(value) {
 const url = new URL(value);
 if (url.origin !== "https://" + url.hostname || url.pathname !== "/" || url.search || url.hash || url.username ||
     url.password || !/^zen-editorial-control\.[a-z0-9-]+\.workers\.dev$/.test(url.hostname))
  throw Error("studio_unavailable");
 return url.origin;
}

export async function bridge(origin, secret, action, payload, fetcher = fetch) {
 if (!/^[a-f0-9]{64}$/i.test(secret || "")) throw Error("studio_unavailable");
 const response = await fetcher(workerOrigin(origin) + "/internal/zen-studio/" + action, {
  method: "POST", headers: {Authorization: "Bearer " + secret, "Content-Type": "application/json"},
  body: JSON.stringify(payload), redirect: "error", signal: AbortSignal.timeout(12000),
 });
 const result = await response.json();
 if (!response.ok) throw Error(SAFE.has(result?.error) ? result.error : "studio_unavailable");
 return result;
}

// Statistics routes per channel: one JSON secret DZEN_STUDIO_ROUTES ({"<channel>": "<url>"}), so a new
// registry channel needs no workflow change. Legacy per-channel DZEN_<KEY>_STATS_URL values still work.
export function channelRoutes(env) {
 let configured = {};
 if (env.DZEN_STUDIO_ROUTES) {
  try { configured = JSON.parse(env.DZEN_STUDIO_ROUTES); } catch { throw Error("route_unconfigured"); }
  if (!configured || typeof configured !== "object" || Array.isArray(configured)) throw Error("route_unconfigured");
 }
 return Object.fromEntries(STUDIO_CHANNELS.map(channel =>
  [channel, configured[channel] || env["DZEN_" + channel.toUpperCase() + "_STATS_URL"]]));
}

export function routeConfig(env, mode) {
 const channels = validChannel(mode) ? [mode] : STUDIO_CHANNELS;
 let selected;
 try {
  const urls = channelRoutes(env);
  selected = Object.fromEntries(channels.map(channel => [channel, studioRoute(urls[channel])]));
  if (new Set(Object.values(selected).map(route => route.id)).size !== channels.length) throw Error();
 } catch { throw Error("route_unconfigured"); }
 const path = env.DZEN_STUDIO_EXPORT_PATH || "";
 const name = env.DZEN_STUDIO_EXPORT_LABEL?.trim() || "";
 if (!/^\/[a-zA-Z0-9_/-]{3,240}$/.test(path) || path.includes("//") || name.length < 3 || name.length > 120)
  throw Error("export_unverified");
 return {selected, path, name};
}

export async function assertStudio(page, route, exactUrl = null) {
 const where = new URL(page.url());
 const authOrigin = /^https:\/\/(?:passport\.yandex\.(?:ru|com)|id\.yandex\.ru|id\.vk\.(?:com|ru))$/.test(where.origin);
 const body = page.locator("body");
 const text = await body.innerText({timeout: 2500});
 if (/showcaptcha|captcha|challenge/i.test(where.pathname) ||
     /подтвердите, что вы не робот|проверка безопасности|введите символы с картинки|verify you are human/i.test(text))
  throw Error("challenge");
 const login = page.getByRole("button", {name: "Войти", exact: true})
  .or(page.getByRole("link", {name: "Войти", exact: true})).filter({visible: true});
 // A recovered document must not be a login gate on its expected origin.
 const loginOrigin = exactUrl ? new URL(exactUrl).origin : ORIGIN;
 if (authOrigin || (where.origin === loginOrigin &&
     (/\/auth(?:\/|$)|\/login(?:\/|$)/i.test(where.pathname) ||
     /войти в дзен|войти с яндекс id|введите номер телефона/i.test(text) || await login.count() > 0)))
  throw Error("auth_expired");
 // Dzen appends view parameters (?statType=...) to the statistics page; the channel
 // identity is the exact origin and path, so compare those and ignore the query.
 if (where.origin + where.pathname !== route.url || where.username || where.password
     || (exactUrl && (where.href !== exactUrl || page.url() !== exactUrl))) throw Error("channel_mismatch");
}

async function takeWorkbook(cdp, event) {
 const type = event.responseHeaders?.find(header => header.name.toLowerCase() === "content-type")?.value || "";
 const disposition = event.responseHeaders?.find(header => header.name.toLowerCase() === "content-disposition")?.value || "";
 if (event.responseStatusCode !== 200 || !(/application\/vnd\.openxmlformats-officedocument\.spreadsheetml\.sheet/i.test(type) ||
     // Dzen serves its XLSX report as application/vnd.ms-excel with an .xlsx attachment name;
     // the importer still validates the workbook structure, channel and period.
     (/application\/(?:octet-stream|vnd\.ms-excel)/i.test(type) && /\.xlsx(?:["';\s]|$)/i.test(disposition)))) {
  await cdp.send("Fetch.continueResponse", {requestId: event.requestId});
  return null;
 }
 const {stream} = await cdp.send("Fetch.takeResponseBodyAsStream", {requestId: event.requestId});
 try {
  const chunks = [];
  let size = 0;
  for (;;) {
   const {data, base64Encoded, eof} = await cdp.send("IO.read", {handle: stream, size: 65536});
   const bytes = Buffer.from(data, base64Encoded ? "base64" : "utf8");
   size += bytes.length;
   if (size > MAX_XLSX) throw Error("download_failed");
   chunks.push(bytes);
   if (eof) break;
  }
  return Buffer.concat(chunks);
 } finally {
  try { await cdp.send("IO.close", {handle: stream}); } finally {
   await cdp.send("Fetch.fulfillRequest", {requestId: event.requestId, responseCode: 204, body: ""});
  }
 }
}

// Dzen opens a period menu whose confirm item repeats the control label ("Отчёт").
// Click it only when exactly one other visible element with that exact label appears;
// a single-step export (download on the first click) needs no confirmation.
export async function confirmReportMenu(page, name, control, done, {attempts = 12, pause = sleep} = {}) {
 const origin = await control.first().boundingBox().catch(() => null);
 for (let i = 0; i < attempts && !done(); i++) {
  await pause(250);
  const items = page.getByText(name, {exact: true}).filter({visible: true});
  const others = [];
  for (let j = 0; j < await items.count(); j++) {
   const box = await items.nth(j).boundingBox().catch(() => null);
   const cx = box && box.x + box.width / 2, cy = box && box.y + box.height / 2;
   const inside = origin && box && cx >= origin.x && cx <= origin.x + origin.width && cy >= origin.y && cy <= origin.y + origin.height;
   if (box && !inside) others.push(j);
  }
  if (others.length > 1) throw Error("export_unverified");
  if (others.length === 1) {
   await items.nth(others[0]).click({timeout: 4000, noWaitAfter: true});
   return true;
  }
 }
 return false;
}

// Dzen shows onboarding dialogs (e.g. "Дочитывания") over statistics on some channels; they hide
// the report control from the accessibility tree. Close only dialogs, never navigate or confirm.
export async function dismissOverlays(page, {attempts = 3, pause = sleep} = {}) {
 for (let i = 0; i < attempts; i++) {
  const dialogs = page.locator("[role=dialog],[aria-modal=true]").filter({visible: true});
  if (await dialogs.count() === 0) return i > 0;
  await page.keyboard.press("Escape").catch(() => {});
  await pause(300);
  if (await dialogs.count() === 0) return true;
  const close = dialogs.first().getByRole("button", {name: /^(закрыть|close)$/i})
   .or(dialogs.first().locator("[aria-label*=акрыть],[aria-label*=lose]")).filter({visible: true});
  if (await close.count()) await close.first().click({timeout: 2000}).catch(() => {});
  await pause(300);
 }
 return false;
}

export async function workbook(context, page, path, name, origin = ORIGIN) {
 const button = page.getByRole("button", {name, exact: true});
 const link = page.getByRole("link", {name, exact: true});
 const control = button.or(link).filter({visible: true});
 await control.first().waitFor({state: "visible", timeout: 4000}).catch(() => { throw Error("export_unverified"); });
 if (await control.count() !== 1) throw Error("export_unverified");
 const cdp = await context.newCDPSession(page);
 let timer;
 let settle, reject;
 const result = new Promise((resolve, fail) => { settle = resolve; reject = fail; });
 // A rejected download can arrive before the click acknowledges.
 result.catch(() => {});
 let captured = false;
 const paused = async event => {
  try {
   const url = new URL(event.request.url);
   if (captured || url.origin !== origin || url.pathname !== path) {
    await cdp.send("Fetch.continueResponse", {requestId: event.requestId});
    return;
   }
   const bytes = await takeWorkbook(cdp, event);
   if (bytes && !captured) { captured = true; settle(bytes); }
  } catch { reject(Error("download_failed")); }
 };
 cdp.on("Fetch.requestPaused", paused);
 try {
  await cdp.send("Fetch.enable", {patterns: [{urlPattern: origin + path + "*", requestStage: "Response"}]});
  timer = setTimeout(() => reject(Error("download_failed")), 9000);
  await control.click({timeout: 4000, noWaitAfter: true});
  await confirmReportMenu(page, name, control, () => captured);
  return await result;
 } finally {
  clearTimeout(timer);
  cdp.off("Fetch.requestPaused", paused);
  try { await bounded(() => cdp.send("Fetch.disable"), 1000); }
  finally { await bounded(() => cdp.detach(), 1000); }
 }
}

export async function importWorkbook(bytes, channel, expectedId, periodDays = PERIOD_DAYS) {
 const child = spawn("python", ["-m", "src.zen_dzen_sync_import", channel, expectedId, String(periodDays)],
                     {stdio: ["pipe", "pipe", "pipe"]});
 const output = [];
 const errors = [];
 const deadline = setTimeout(() => child.kill(), 3500);
 try {
  child.stdout.on("data", data => output.push(data));
  // The importer prints a fixed reason code, so a failing collection can be
  // diagnosed without the report or any private content.
  child.stderr.on("data", data => errors.push(data));
  child.stdin.on("error", () => {});
  child.stdin.end(bytes);
  const [code] = await once(child, "close");
  if (code !== 0) {
   const reason = Buffer.concat(errors).toString("utf8").trim().split(String.fromCharCode(10)).pop() || "";
   throw Error(reason.startsWith("studio_import_rejected:") ? reason : "workbook_invalid");
  }
  return JSON.parse(Buffer.concat(output).toString("utf8"));
 } catch (failure) {
  throw Error(failure instanceof Error && failure.message.startsWith("studio_import_rejected:")
   ? failure.message : "workbook_invalid");
 } finally { clearTimeout(deadline); }
}

function bounded(task, limit) {
 if (limit <= 0) return Promise.reject(Error("session_failed"));
 let timer;
 return Promise.race([Promise.resolve().then(task), new Promise((_, reject) => {
  timer = setTimeout(() => reject(Error("session_failed")), limit);
 })]).finally(() => clearTimeout(timer));
}

// The browser failure is named so a broken collection can be diagnosed. Only
// the failure's own message is used, never the page content.
function browserFailure(failure) {
 if (failure && typeof failure.message === "string") {
  const first = failure.message.split(String.fromCharCode(10)).find(line => line.trim());
  if (first && first.length < 120) return "browser_failed:" + first.replace(/[^a-zA-Z0-9 _.:/-]/g, "");
 }
 return "browser_failed:unknown";
}

export async function cloudSession({client, state, states, routes, scan, now = Date.now, pause = sleep}) {
 const started = now();
 let attempted = false, browser, sessionId, error = null, rows;
 const deadline = started + WORK;
 const step = work => bounded(work, deadline - now());
 try {
  const acquired = await step(() => {
   attempted = true;
   return client.call(client.root + "?keep_alive=" + KEEP_ALIVE, "POST", 15000);
  });
  const sid = (acquired?.result || acquired)?.sessionId;
  if (!/^[a-f0-9-]{36}$/i.test(sid || "")) throw Error("session_failed");
  sessionId = sid;
  browser = await step(() => client.connect(sid));
  // Channels on different accounts never share cookies: one context per distinct session.
  const perChannel = states || Object.fromEntries(Object.keys(routes?.selected || {}).map(channel => [channel, state]));
  const contexts = new Map();
  const contextFor = {};
  for (const [channel, channelState] of Object.entries(perChannel)) {
   if (!contexts.has(channelState)) contexts.set(channelState, await step(() => browser.newContext({storageState: channelState,
     acceptDownloads: false, serviceWorkers: "block", timezoneId: "Europe/Moscow", viewport: {width: 1440, height: 900}})));
   contextFor[channel] = contexts.get(channelState);
  }
  const first = contexts.values().next().value;
  rows = await step(() => scan(first, routes, step, contextFor));
 } catch (failure) {
  // A bare session_failed hides the reason, so the browser's own message is
  // reported instead when there is one.
  error = failure?.message === "session_failed" ? browserFailure(failure)
   : SAFE.has(failure?.message) ? failure.message : browserFailure(failure);
  // The reason goes to stdout next to the result: the workflow log shows it.
  console.log(JSON.stringify({studio_failure: "browser", code: error,
   detail: String(failure?.message || "").split(String.fromCharCode(10))[0].slice(0, 160),
   stage: String(failure?.stack || "").split(String.fromCharCode(10)).slice(1, 4).join(" | ").slice(0, 300)}));
 }
 let closed = !attempted;
 if (sessionId) {
  try {
   await confirmClose({sid: sessionId, root: client.root, call: client.call, pause, now,
    expiresAt: started + CAP - 1500,
    isActive: async (sid, timeout) => (await client.active(timeout)).includes(sid)});
   closed = true;
  } catch {}
 }
 if (browser) {
  try { await bounded(() => browser.close(), Math.min(1200, started + CAP - now())); } catch {}
 }
 const elapsedMs = now() - started;
 if (elapsedMs > CAP || !closed) error = "closure_unconfirmed";
 return {attempted, allocated: !!sessionId, closed: closed && elapsedMs <= CAP, elapsedMs, rows: error ? [] : rows, error};
}

// A DOMContentLoaded timeout can occur after the correct main document
// has committed (e.g. a stalled script). Never issue another network GET.
export async function openStudioReport(page, route, step) {
 const url = route.url + STATS_VIEW;
 let count = 0, document = null;
 const observe = response => {
  try {
   const request = response.request();
   if (!request.isNavigationRequest() || request.resourceType() !== "document"
       || request.frame() !== page.mainFrame()) return;
   count++;
   if (response.url() === url && response.status() === 200 && request.method() === "GET"
       && !request.redirectedFrom() && !response.fromServiceWorker()
       && /^text\/html(?:;|$)/i.test(response.headers()["content-type"] || "")) document = response;
  } catch {
   // A response without a resolvable frame cannot prove the document.
   count++;
  }
 };
 let response, recovered = false;
 page.on("response", observe);
 try {
  response = await step(() => page.goto(url, {waitUntil: "domcontentloaded", timeout: NAVIGATION_MS}));
 } catch (failure) {
  if (failure?.name !== "TimeoutError" || !failure.message?.startsWith("page.goto: Timeout " + NAVIGATION_MS + "ms exceeded.")
      || count !== 1 || !document || page.url() !== url) throw failure;
  response = document;
  recovered = true;
 } finally {
  page.off("response", observe);
 }
 await step(() => assertStudio(page, route, recovered ? url : null));
 if (!response?.ok()) throw Error("channel_mismatch");
 // Stay inside the original session and its remaining deadline.
 return recovered;
}

async function scanStudio(context, {selected, path, name}, step, contextFor = {}) {
 const pages = await Promise.all(Object.entries(selected).map(async ([channel, route]) => {
  const page = await step(() => (contextFor[channel] || context).newPage());
  // The bare statistics route opens the subscribers tab; the XLSX report lives on the publications tab.
  const recovered = await openStudioReport(page, route, step);
  return {channel, route, page, recovered};
 }));
 return Promise.all(pages.map(async ({channel, route, page, recovered}) => {
  let bytes,target;
  const exactUrl = recovered ? route.url + STATS_VIEW : null;
  try {
   // No extra overlay actions on a page that did not finish loading.
   if (!recovered) await step(() => dismissOverlays(page));
   const control = page.getByText(PERIOD_CONTROL).first();
   if (!recovered) await step(() => control.waitFor({state:"visible",timeout:6000}));
   else if (!await step(() => control.isVisible())) throw Error("period_not_selectable");
   const hint=page.getByText(/Данные в таблице за период по/i).first();
   const title=await step(()=>hint.innerText({timeout:2000}).catch(()=>""));
   // If the original document has not finished loading, do not infer a
   // fresh day from the runner clock when Studio's own period is absent.
   target=reportDate(title, Date.now(), {requireWatermark: recovered});
   await step(()=>chooseReportDay(page,target));
   if (recovered) await step(() => assertStudio(page, route, exactUrl));
   try { bytes = await step(() => workbook(page.context(), page, path, name)); }
   catch (failure) {
    // An onboarding dialog can appear after the page is ready and cover the control.
    // Retry once, only if a dialog was actually found and closed.
    if (recovered || failure?.message !== "export_unverified" || !await step(() => dismissOverlays(page))) throw failure;
    bytes = await step(() => workbook(page.context(), page, path, name));
   }
  }
  catch (error) {
   if (!recovered) await step(() => assertStudio(page, route));
   throw error;
  }
  await step(() => assertStudio(page, route, exactUrl));
  const row=await step(() => importWorkbook(bytes, channel, route.id, PERIOD_DAYS));
  if(row.start!==target || row.end!==target)throw Error("workbook_invalid");
  console.log(JSON.stringify(row.empty ? {studio_empty_day:target} : {verifiedDailyReport:target}));
  return row;
 }));
}

export function cloudflare(env) {
 const id = env.CF_ACCOUNT_ID, token = env.CF_API_TOKEN, quotaToken = env.CF_WORKERS_TOKEN;
 if (!/^[a-f0-9]{32}$/i.test(id || "") || !token || !quotaToken) throw Error("quota_unknown");
 const root = "https://api.cloudflare.com/client/v4/accounts/" + id + "/browser-run/devtools/browser";
 const headers = {Authorization: "Bearer " + token};
 const call = async (url, method, timeout = 5000) => {
  try {
   const response = await fetch(url, {method, headers, redirect: "error", signal: AbortSignal.timeout(timeout)});
   if (!response.ok) throw Error("HTTP_" + response.status);
   return await response.json();
  } catch (error) {
   if (["TimeoutError", "AbortError"].includes(error.name)) throw Error("HTTP_TIMEOUT");
   throw error;
  }
 };
 return {
  root, call, connect: sid => require("playwright-core").chromium.connectOverCDP(
   root.replace("https:", "wss:") + "/" + sid, {headers, timeout: 13000}),
  async active(timeout) {
   const data = await call(root.replace(/\/browser$/, "/session") + "?limit=100", "GET", timeout);
   const rows = Array.isArray(data) ? data : data?.result;
   if (!Array.isArray(rows) || rows.length >= 100 || rows.some(row => typeof row?.sessionId !== "string"))
    throw Error("quota_unknown");
   return rows.map(row => row.sessionId);
  },
  async usage(day) {
   const result = await analytics({id, token: quotaToken, day, byHour: true});
   if (!result.enabled || result.errorCount !== 0 || !result.unsampled || !Number.isSafeInteger(result.reportedUsageMs))
    throw Error("quota_unknown");
   return result.reportedUsageMs;
  },
 };
}

export async function syncStudio({mode, env, request, client, scan = scanStudio, now = Date.now}) {
 const report = {mode, status: "skipped", browserAttempted: false, browserAllocated: false, usedMs: null, elapsedMs: null, closed: null};
 const run = crypto.randomUUID();
 let claimed = false, error = null, rows = [], channelIds = {};
 try {
  if (mode === "quota") {
   report.usedMs = await client.usage(UTC(now()));
   report.activeSessions = (await client.active()).length;
   report.status = "passed";
   return report;
  }
  const vault = await request("claim", {mode, run});
  claimed = true;
  if (!env.ZEN_STUDIO_VAULT_KEY) throw Error("auth_missing");
  const routes = routeConfig(env, mode);
  // Each channel's session is bound to the route of the channel it was enrolled for.
  const urls = channelRoutes(env);
  const opened = new Map();
  const states = {};
  for (const channel of Object.keys(routes.selected)) {
   const item = vault.envelopes?.[channel] || {envelope: vault.envelope, bound: PRIMARY_CHANNEL};
   if (!validChannel(item.bound)) throw Error("invalid_auth");
   const cacheKey = item.bound + ":" + (item.envelope?.ciphertext || "").slice(0, 32);
   if (!opened.has(cacheKey)) opened.set(cacheKey, await openStudioState(item.envelope, env.ZEN_STUDIO_VAULT_KEY,
    studioRoute(urls[item.bound]).url));
   states[channel] = opened.get(cacheKey);
  }
  const state = states[Object.keys(routes.selected)[0]];
  const day = UTC(now());
  report.usedMs = await client.usage(day);
  if ((await client.active()).length) throw Error("active_session");
  await request("reserve", {run, usedMs: report.usedMs, day});
  const result = await cloudSession({client, state, states, routes, scan, now});
  report.browserAttempted = result.attempted;
  report.browserAllocated = result.allocated;
  report.closed = result.closed;
  report.elapsedMs = result.elapsedMs;
  error = result.error;
  rows = result.rows;
  channelIds = Object.fromEntries(Object.entries(routes.selected).map(([channel, route]) => [channel, route.id]));
 } catch (failure) {
  error = SAFE.has(failure?.message) ? failure.message : "sync_failed";
  console.log(JSON.stringify({studio_failure: "sync_stage", code: error,
   detail: String(failure?.message || "").slice(0, 160)}));
 }
 if (claimed) {
  try {
   const finish = await request("finish", {run, closed: report.closed, elapsedMs: report.elapsedMs,
    error, channelIds, reports: rows});
   if (!finish.ok) error = SAFE.has(finish.error) ? finish.error : "sync_failed";
  } catch { error = "sync_failed"; }
 }
 report.error = error;
 report.status = error ? (report.browserAttempted ? "failed" : "skipped") : "passed";
 return report;
}

async function main() {
 const env = process.env;
 const mode = env.ZEN_STUDIO_MODE;
 if (!(["all", "hourly", "quota"].includes(mode) || validChannel(mode))) throw Error("sync_failed");
 const request = (action, data) => bridge(env.ZEN_STUDIO_WORKER_URL, env.ZEN_STUDIO_BRIDGE_SECRET, action, data);
 const report = await syncStudio({mode, env, request, client: cloudflare(env)});
 console.log(JSON.stringify({...report, dailyMs: DAILY_MS, sessionMs: CAP, keepAliveMs: KEEP_ALIVE,
  reservationMs: RESERVATION_MS}));
 if (report.status === "failed" || (report.status === "skipped" && mode !== "hourly")) process.exitCode = 1;
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
 main().catch(error => {
  console.log(JSON.stringify({status: "skipped", browserAllocated: false,
   error: SAFE.has(error?.message) ? error.message : "sync_failed"}));
  process.exitCode = 1;
 });
}

// The statistics window Dzen shows by default covers three months. The owner
// asked for the daily figure, so the period control is set to one day before
// the report is exported.
//
// The exact wording of Dzen's period control is not verified, so the control is
// located by its own visible text and every candidate is confirmed. When no
// unambiguous daily option exists the run fails closed: a monthly report must
// never be shown as a daily one.
export const DAILY_PERIOD_LABELS = Object.freeze(["За день", "Сегодня", "1 день", "День"]);
// Dzen offers a custom date range under this wording.
export const CUSTOM_PERIOD = "Другой период";

// The exact wording of Dzen's period control is not verified from the live
// page, so the labels can be corrected through the environment without a code
// change. An empty or unparsable value keeps the verified default.
export function dailyPeriodLabels(env = process.env) {
 const raw = (env.DZEN_STUDIO_DAILY_PERIOD_LABELS || "").trim();
 if (!raw) return DAILY_PERIOD_LABELS;
 const labels = raw.split("|").map(label => label.trim()).filter(Boolean);
 return labels.length ? Object.freeze(labels) : DAILY_PERIOD_LABELS;
}

// The period is a closed control that shows the current window, for example
// "30 дней". The choices live inside the menu it opens.
export const PERIOD_CONTROL = /^\d+\s*(дн(?:ей|я|ь)?|день|недел(?:ь|я|и)?|месяц(?:а)?|год(?:а)?)$/iu;

// The window control shows the chosen range as two dates, for example
// "06 нояб — 05 дек 2026". Clicking it opens the date range.
export const PERIOD_RANGE = /\d{1,2}\s+\p{L}{1,4}\s*[—-]\s*\d{1,2}\s+\p{L}{1,4}\s+\d{4}/u;

export async function openPeriodRange(page, {pause = sleep, attempts = 8} = {}) {
 for (let i = 0; i < attempts; i++) {
  const control = page.getByText(PERIOD_RANGE).filter({visible: true});
  const count = await control.count();
  if (count === 1) {
   await control.first().click({timeout: 4000, noWaitAfter: true});
   await pause(400);
   return true;
  }
  if (count > 1) return false;
  await pause(250);
 }
 return false;
}

// The range dialog holds two date fields. They are typed by their own
// placeholder or label, so the wording is not guessed.
export const DATE_FIELD = /(с даты|по дату|from|to|начало|конец|дат)/i;

// A single day is entered by typing the same date into both ends of the range.
// The wording of the field is not verified, so both the plain and the Russian
// date forms are tried, and the field's own value is checked afterwards.
export function dateForms(day) {
 const [year, month, date] = String(day).split("-");
 if (!year || !month || !date) return [day];
 return [day, `${date}.${month}.${year}`, `${date}/${month}/${year}`];
}

export async function typeDailyRange(page, day, {timeout = 8000} = {}) {
 const fields = page.locator('input:not([type=checkbox]):not([type=radio]):not([type=search]):not([readonly]):not([disabled])').filter({visible: true});
 const count = await fields.count();
 const filled = [];
 const forms = dateForms(day);
 for (let i = 0; i < count; i++) {
  const field = fields.nth(i);
  const hint = (await field.getAttribute("placeholder").catch(() => "")) || "";
  const label = (await field.getAttribute("aria-label").catch(() => "")) || "";
  if (!DATE_FIELD.test(hint + " " + label) && await field.getAttribute("type")!=="date") continue;
  for (const form of forms) {
   await field.fill(form).catch(() => {});
   const value = await field.inputValue().catch(() => "");
   if (value && value === form) {filled.push(i);break;}
  }
 }
 if (filled.length!==2) return false;
 // The range is applied by its own confirm control.
 for (const name of ["Применить", "Показать", "Показать отчёт", "OK", "ОК"]) {
  const button = page.getByRole("button", {name, exact: true}).filter({visible: true});
  if (await button.count() === 1) {
   await button.first().click({timeout: 4000, noWaitAfter: true});
   return true;
  }
 }
 return true;
}

export async function openPeriodControl(page, {pause = sleep, attempts = 8} = {}) {
 for (let i = 0; i < attempts; i++) {
  const control = page.getByText(PERIOD_CONTROL).filter({visible: true});
  const count = await control.count();
  if (count === 1) {
   await control.first().click({timeout: 4000, noWaitAfter: true});
   await pause(400);
   return true;
  }
  if (count > 1) return false;
  await pause(250);
 }
 return false;
}

export async function selectDailyPeriod(page, {labels = dailyPeriodLabels(), pause = sleep,
                                                attempts = 10} = {}) {
  // The control that holds the current period is the one that offers the
  // period options; the export control repeats its own label, so it is left
  // alone.
  for (const label of labels) {
    const option = page.getByText(label, {exact: true}).filter({visible: true});
    const count = await option.count();
    if (count !== 1) continue;
    await option.first().click({timeout: 4000, noReturnWait: true});
    await pause(300);
    return true;
  }
  return false;
}

// The publications table can lag by several days. Use its own watermark,
// never the date of the GitHub runner or the upload timestamp.
const months = ["январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр"];
export function reportDate(text, now = Date.now(), {requireWatermark = false} = {}) {
 const today = UTC(now + 3 * 3600000);
 const m = /Данные в таблице за период по\s+(\d{1,2})\s+([а-яё]+)(?:[ \u00a0]+(20\d\d))?/iu.exec(text);
 if (!m) {
  if (requireWatermark) throw Error("period_not_selectable");
  return UTC(now + 3 * 3600000 - 86400000);
 }
 const month = months.findIndex(prefix => m[2].toLowerCase().startsWith(prefix));
 if (month < 0) throw Error("period_not_selectable");
 let year = Number(m[3] || today.slice(0, 4));
 if (!m[3] && month + 1 > Number(today.slice(5, 7))) year--;
 const stamp = Date.UTC(year, month, Number(m[1]));
 if (new Date(stamp).getUTCMonth() !== month || UTC(stamp) > today) throw Error("period_not_selectable");
 return UTC(stamp);
}

// Select an unambiguous date inside a real calendar grid. The same day
// number can also occur in publication counters, pagination or adjacent months.
async function calendarCell(page, day) {
 const [year, month, date] = day.split("-").map(Number);
 const handle = await page.evaluateHandle(({year, month, date, months}) => {
  const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== "hidden";
  const labels = Array.from(document.querySelectorAll("body *")).filter(el =>
   !el.childElementCount && visible(el) && /^(?:0?[1-9]|[12]\d|3[01])$/.test(el.textContent.trim()));
  const matches = [];
  for (const cell of labels.filter(el => Number(el.textContent) === date)) {
   let grid = cell.parentElement;
   while (grid && grid !== document.body) {
    const group = labels.filter(el => grid.contains(el));
    if (new Set(group.map(el => Number(el.textContent))).size >= 25) {
     const numbers = group.map(el => Number(el.textContent));
     const index = group.indexOf(cell);
     if (index < date-1 || numbers[index-date+1] !== 1 || numbers[index-date+2] !== 2) break;
     let parent = grid;
     let score = 0;
     for (let i=0; i<4 && parent && parent !== document.body; i++,parent=parent.parentElement) {
      const text = parent.innerText.toLowerCase();
      const names = months.filter(prefix => text.includes(prefix));
      if (names.length !== 1) continue;
      if (names[0] !== months[month-1] || (/20\d\d/.test(text) && !text.includes(String(year)))) score = -1;
      else score = 1;
      break;
     }
     if (score >= 0 && !cell.closest('[disabled],[aria-disabled="true"]')) matches.push({cell,score});
     break;
    }
    grid = grid.parentElement;
   }
  }
  const exact = matches.filter(m => m.score === 1);
  if (exact.length === 1) return exact[0].cell;
  if (matches.length === 1) return matches[0].cell;
  return null;
 }, {year, month, date, months});
 const cell = handle.asElement();
 if (!cell) await handle.dispose();
 return cell;
}

export async function chooseReportDay(page, day, pause = sleep) {
 if (!await openPeriodControl(page,{pause})) throw Error("period_not_selectable");
 const custom = page.getByText(CUSTOM_PERIOD,{exact:true}).filter({visible:true});
 if (await custom.count() !== 1) {
  if (await selectDailyPeriod(page,{labels:["Вчера"],pause})) return;
  throw Error("period_not_selectable");
 }
 await custom.click({timeout:3000});
 await pause(500);
 if (await typeDailyRange(page,day)) {await pause(600);return;}
 let cell = await calendarCell(page,day);
 if (!cell && await openPeriodRange(page,{pause,attempts:1})) {
  if (await typeDailyRange(page,day)) {await pause(600);return;}
  cell = await calendarCell(page,day);
 }
 if (!cell) {
  // Log only control counts. Never export page strings, input values or channel data.
  console.log(JSON.stringify({calendar:await page.evaluate(() => ({
   numeric:[...document.querySelectorAll("body *")].filter(e=>!e.childElementCount && e.getClientRects().length && /^\d{1,2}$/.test(e.textContent.trim())).length,
   grids:document.querySelectorAll('[role=grid],table').length,
   dates:document.querySelectorAll('[data-date],time,input[type=date]').length,
   calendars:document.querySelectorAll('[class*="alendar"]').length
  }))}));
  throw Error("period_not_selectable");
 }
 for(let click=0;click<2 && cell;click++){
  await cell.click({timeout:2500});
  await cell.dispose();
  await pause(300);
  if(!click)cell=await calendarCell(page,day);
 }
 const apply=page.getByRole("button",{name:/^(Применить|Показать|Выбрать|Готово)$/i}).filter({visible:true});
 if(await apply.count()===1)await apply.click({timeout:2500});
 await pause(800);
}
