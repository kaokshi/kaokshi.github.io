// Exercise the real Chromium CDP response stream and responsive ZEN CONTROL UI locally.
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {once} from "node:events";
import {createRequire} from "node:module";
import {HTML, CSS, JS} from "../telegram-control/ui.mjs";
import {chooseReportDay,workbook} from "./zen_studio_sync.mjs";
const require = createRequire(import.meta.url);
const {chromium} = require("playwright-core");
const binary = Buffer.from([80, 75, 3, 4, 0, 250, 15, 50, 141, 23]);
const fixture = {authorization: "ready", acceptedChannels: 3, busy: false, manualAvailable: true,
 lastSuccess: "2026-11-26T12:00:00Z", quota: {remainingMs: 302000, limitMs: 480000, checkedAt: null},
 channels: ["science", "legends", "cinema"].map(channel => ({channel, history: [], latest: {
  start: "2026-11-20", end: "2026-11-26",
  dzen: {impressions: 12, opens: 8, reads_and_views: 4, watch_minutes: 2}}}))};
const server = createServer((req, res) => {
 const path = new URL(req.url, "http://fixture.invalid").pathname;
 if (path === "/fixture-export") {
  res.writeHead(200, {"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
   "Content-Disposition": "attachment; filename=fixture.xlsx"});
  res.end(binary);
 } else if (path === "/fixture-workbook") {
  res.setHeader("Content-Type", "text/html; charset=utf-8");
  res.end('<a href="/fixture-export">Скачать XLSX</a>');
 } else if (path === "/") {
  res.setHeader("Content-Type", "text/html; charset=utf-8");
  res.end(HTML);
 } else if (path === "/app.css") {
  res.setHeader("Content-Type", "text/css");
  res.end(CSS);
 } else if (path === "/app.js") {
  res.setHeader("Content-Type", "text/javascript");
  res.end(JS);
 } else {
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(path === "/api/analytics" ? fixture : {balance: null}));
 }
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const origin = "http://127.0.0.1:" + server.address().port;
let browser;
try {
 browser = await chromium.launch({executablePath: process.env.ZEN_STUDIO_CHROMIUM || "/usr/bin/chromium"});
 const context = await browser.newContext({acceptDownloads: false, viewport: {width: 360, height: 800}, reducedMotion:"reduce"});
 context.setDefaultTimeout(10000);
 const page = await context.newPage();
 await page.setContent(`<button onclick="this.hidden=true;custom.hidden=false">30 дней</button>
 <button hidden id="custom" onclick="grid.hidden=false">Другой период</button>
 <span>11</span><div id="grid" hidden>Декабрь 2026
 ${Array.from({length:31},(_,i)=>'<button onclick="window.chosen=(window.chosen||[]).concat(this.textContent)">'+(i+1)+'</button>').join("")}
 </div>`);
 await chooseReportDay(page,"2026-12-11",async()=>{});
 assert.deepEqual(await page.evaluate(()=>window.chosen),["11","11"]);
 await page.goto(origin + "/fixture-workbook");
 assert.deepEqual(await workbook(context, page, "/fixture-export", "Скачать XLSX", origin), binary);
 await context.route(url => url.origin !== origin, route => route.abort());
 await page.goto(origin + "/?tgWebAppData=synthetic");
 await page.getByRole("button", {name: "Статистика", exact: true}).click();
 await page.getByRole("heading", {name: "Кадр за Кадром"}).waitFor();
 assert.equal(await page.getByRole("button", {name: "Обновить статистику"}).isEnabled(), true);
 assert.match(await page.locator("#dzen-sync-status").textContent(), /302 \/ 480 с/);
 const sample=(end,opens)=>({start:end,end,dzen:{opens},all:{opens:opens+1}});
 for(const [i,entry] of fixture.channels.entries()){
  entry.daily=[sample("2026-11-24",10)];
  if(i===2)entry.daily[0].dzen=null;
  else entry.daily.push(sample("2026-11-26",5));
 }
 await page.reload();
 await page.getByRole("button",{name:"Статистика",exact:true}).click();
 const dates=page.locator(".day-controls select");
 await dates.waitFor();
 assert.equal(await dates.inputValue(),"2026-11-24");
 const total=page.locator(".day-summary .day-grid strong").nth(1);
 assert.equal(await total.innerText(),"33");
 await page.getByText("Только Дзен",{exact:true}).click();
 assert.equal(await total.innerText(),"20");
 await page.getByLabel("Следующая доступная дата").click();
 assert.equal(await total.innerText(),"10");
 assert.equal(await page.locator(".day-grid [data-sign]").count(),0);
 assert.match(await page.locator(".day-summary").innerText(),/каналов 2 из 3/);
 const background = await page.locator("body").evaluate(el => getComputedStyle(el).backgroundColor);
 await page.locator("#themetoggle").click();
 assert.notEqual(await page.locator("body").evaluate(el => getComputedStyle(el).backgroundColor), background);
 assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
 console.log("Chromium verified binary CDP export, three-channel UI, light/dark themes and mobile layout.");
} finally {
 await browser?.close();
 server.close();
}
