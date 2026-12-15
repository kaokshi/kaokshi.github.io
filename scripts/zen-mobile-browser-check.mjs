import { chromium } from "playwright";
import assert from "node:assert/strict";
import {createHmac} from "node:crypto";
import worker from "../telegram-control/worker.mjs";
import {HTML,CSS,JS} from "../telegram-control/ui.mjs";
const browser=await chromium.launch({headless:true});
const fixtures={model:"anthropic/claude-sonnet-5.5",reasoning:"medium",perCall:5,limit:50,chargedOrReserved:0,calls:0,enabled:true,messages:[{id:"synthetic",text:"Тест истории",reply:"Тестовый ответ",status:"complete",cost:0}]};
try{
 for(const width of [320,375,430,1280]){
  const page=await browser.newPage({viewport:{width,height:800},reducedMotion:"reduce"});
  const errors=[],requests=[];let release;
  const firstHistory=new Promise(resolve=>{release=resolve;});
  let fresh=true;
  const report=(day,value)=>({start:day,end:day,days:1,observedAt:day,dzen:{opens:value,reads_and_views:10,impressions:100,watch_minutes:15},all:{subscriptions:2}});
  page.on("pageerror",e=>errors.push(e.message));
  await page.route("**/*",async route=>{
   const url=new URL(route.request().url()),p=url.pathname;
   if(url.origin==="https://telegram.org")return route.fulfill({contentType:"application/javascript",body:'window.Telegram={WebApp:{initData:"synthetic-offline",ready(){},expand(){},colorScheme:"dark"}};'});
   if(url.origin!=="https://zen-ui.test")return route.abort();
   if(p==="/")return route.fulfill({contentType:"text/html",body:HTML});
   if(p==="/app.css")return route.fulfill({contentType:"text/css",body:CSS});
   if(p==="/app.js")return route.fulfill({contentType:"application/javascript",body:JS});
   requests.push(p);
   if(p==="/api/dashboard")return route.fulfill({json:{balance:1240.5,checkedAt:Date.now(),
    review:{articles:[{channel:"science",name:"Тестовый материал",assembled:true,textQA:"passed",imageQA:"passed",images:[]}],models:[],status:"completed",checkedAt:Date.now()}}});
   if(p==="/api/core")return route.fulfill({json:{settings:{channels:["cinema","legends","science"].map(channel=>({channel,enabled:channel!=="cinema",times:channel==="cinema"?[]:["12:00","16:00"]})),paused:false,leadMinutes:60},next:[{at:Date.now(),channel:"science",type:"prepare"}],orders:[],events:[]}});
   if(p==="/api/core/budget")return route.fulfill({json:{policy:{ownerSaved:true,mainKop:15000,reserveKop:5000},totalKop:20000,production:{ledgerConnected:fresh,mainSpentKop:fresh?4800:null,reserveRemainingKop:5000},chat:{}}});
   if(p==="/api/analytics")return route.fulfill({json:{quota:{remainingMs:null},channels:[{channel:"science",latest:report("2026-01-02",21),history:[report("2026-01-01",19)]}]}});
   if(p==="/api/core/developer")return route.fulfill({json:{policy:{version:0,perTaskKop:1000,dailyKop:5000,monthlyKop:150000},tasks:[{id:"synthetic",text:"Проверить проект",reasoning:"high",limitKop:500,status:"queued_blocked",chargedRub:null}],executionEnabled:false,stopped:false}});
   if(p==="/api/core/agent"){
    await firstHistory;
    return route.fulfill({json:fixtures});
   }
   // No actual requests to the provider or production endpoints are possible.
   return route.fulfill({status:503,json:{error:"offline_fixture"}});
  });
  await page.goto("https://zen-ui.test/");
  await page.locator("#auth").filter({hasText:"Владелец"}).waitFor();
  await page.waitForFunction(()=>document.querySelector("#solar-usage")?.value===4800);
  assert.equal(await page.locator("#home .sun-art:visible").count(),1);
  assert.equal(await page.locator("#home .sun-art:visible").evaluate(el=>el.getAnimations({subtree:true}).length),0);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.locator("#themetoggle").click();
  assert.equal(await page.locator("#home .day:visible").count(),1);
  await page.locator("#themetoggle").click();
  await page.locator("#home [data-open-tab=finance]").click();
  await page.locator("#solar-budget").getByText("32%").waitFor();
  fresh=false;
  await page.locator("[data-tab=home]").click();
  await page.locator("#home [data-open-tab=finance]").click();
  await page.waitForFunction(()=>document.querySelector("#solar-budget").hidden);
  await page.locator("[data-tab=analytics]").click();
  assert.equal(await page.locator(".day-summary [data-sign=up]").textContent(),"+2");
  await page.getByLabel("Предыдущая доступная дата").click();
  assert.equal(await page.locator(".day-controls select").inputValue(),"2026-01-01");
  await page.getByLabel("Следующая доступная дата").click();
  await page.getByText("Все платформы",{exact:true}).click();
  await page.getByText(/Динамика до выбранной/).click();
  await page.locator(".solar-plot").getByText("Подписки · все источники").click();
  assert.equal(await page.locator(".solar-bars button").count(),2);
  await page.locator("[data-tab=articles]").click();
  await page.locator("#articlelist .solar-label").waitFor();
  await page.locator("[data-tab=home]").click();
  const visible=await page.locator("nav [data-tab]:visible").evaluateAll(xs=>xs.map(x=>x.dataset.tab));
  if(width<750)assert.deepEqual(visible,["home","articles","chat","analytics","more"]);
  assert.equal(requests.filter(x=>x==="/api/core/agent").length,0);

  const start=Date.now();
  await page.locator('[data-tab="chat"]').click();
  await page.locator('[data-tab="chat"]').click();
  release();
  await page.locator("#agenthistory").getByText("Тестовый ответ").waitFor();
  assert.equal(requests.filter(x=>x==="/api/core/agent").length,1);
  const elapsed=Date.now()-start;
  await page.locator("[data-quick]").first().click();
  assert.ok(await page.locator("#agenttext").inputValue());
  assert.equal(requests.filter(x=>x==="/api/core/agent/chat").length,0);
  await page.locator("#agenttext").fill("Привет");
  assert.equal(await page.locator("#agentcount").textContent(),"6 / 1200");
  page.once("dialog",d=>d.dismiss());
  await page.locator("#agenttext").press("Control+Enter");
  assert.equal(requests.filter(x=>x==="/api/core/agent/chat").length,0);
  for(const theme of ["dark","light"]){
   await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),"chat horizontal overflow at "+width+" "+theme);
  }
  if(width<750){
   await page.setViewportSize({width,height:520});
   await page.waitForFunction(()=>{const e=document.querySelector("#managerchat .conversation-composer");return e.getBoundingClientRect().bottom<=innerHeight+1});
   await page.setViewportSize({width,height:800});
  }
  await page.locator("#managerchat .chat-options summary").click();
  assert.ok(await page.locator("#managerchat .chat-settings-popover").isVisible());
  await page.locator("#managerchat .chat-options summary").click();
  assert.equal(await page.locator("#managerchat .chat-options").getAttribute("open"),null);
  assert.ok(await page.locator("#agenthistory").getByRole("button",{name:"Копировать"}).isVisible());
  await page.locator("#chatdeveloper").click();
  await page.locator("#devhistory").getByText("Проверить проект").waitFor();
  assert.equal(await page.locator("#developerchat .chat-options").getAttribute("open"),null);
  assert.equal(await page.locator("#managerchat").isVisible(),false);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),"developer overflow at "+width);
  await page.locator("#devtext").fill("Тестовый черновик");
  await page.locator("#chatmanager").click();
  assert.equal(await page.locator("#agenttext").inputValue(),"Привет");
  await page.locator("#chatdeveloper").click();
  assert.equal(await page.locator("#devtext").inputValue(),"Тестовый черновик");
  await page.locator("#chatmanager").click();
  assert.equal(requests.filter(x=>x==="/api/core/developer/action").length,0);
  if(width<750){
   await page.locator('[data-tab="more"]').click();
   for(const id of ["finance","models","core","settings"]){
    await page.locator('#more [data-open-tab="'+id+'"]').click();
    assert.equal(await page.locator("#"+id).isVisible(),true);
    if(id==="core")await page.locator(".solar-week button").first().waitFor();
    if(id==="settings"){
     await page.locator("#solar-motion").selectOption("off");
     assert.equal(await page.locator("html").getAttribute("data-motion"),"off");
    }
    assert.equal(await page.locator('[data-tab="more"]').getAttribute("aria-current"),"page");
    assert.equal(await page.evaluate(()=>document.activeElement?.tagName),"H1");
    await page.locator('[data-tab="more"]').click();
   }
  }
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({width,visible,syntheticHistoryLoadMs:elapsed,paidPosts:0,errors}));
  await page.close();
 }
 // Exercise the real shell and Worker signature checks. Only the SDK and
 // network are local fixtures; no real token, Telegram or upstream requests.
 const env={TELEGRAM_BOT_TOKEN:"synthetic-offline",TELEGRAM_OWNER_ID:"123"};
 const fields=new URLSearchParams({auth_date:String(Math.floor(Date.now()/1000)),user:JSON.stringify({id:123})});
 const key=createHmac("sha256","WebAppData").update(env.TELEGRAM_BOT_TOKEN).digest();
 const signed=[...fields].map(([k,v])=>k+"="+v).join("\n");
 fields.set("hash",createHmac("sha256",key).update(signed).digest("hex"));
 const valid=fields.toString();
 for(const mode of ["hash","late","invalid","timeout"]){
  const page=await browser.newPage({viewport:{width:375,height:800},serviceWorkers:"block"});
  const errors=[],sessions=[];
  page.on("pageerror",err=>errors.push(err.message));
  let releaseSDK,releaseReply;
  const sdk=new Promise(resolve=>{releaseSDK=resolve;});
  const reply=new Promise(resolve=>{releaseReply=resolve;});
  await page.route("**/*",async route=>{
   const req=route.request(),url=new URL(req.url());
   if(url.href==="https://telegram.org/js/telegram-web-app.js"){
    await sdk;
    return route.fulfill({contentType:"application/javascript",body:
     'window.Telegram={WebApp:{initData:'+JSON.stringify(valid)+',colorScheme:"dark",ready(){window.sdkReady=true},expand(){},requestFullscreen(){}}}'});
   }
   if(url.origin!=="https://zen-ui.test"||!["/app","/app.js","/app.css","/api/dashboard","/api/core","/api/core/budget","/api/core/ops"].includes(url.pathname)){
    errors.push(url.pathname);
    return route.abort();
   }
   if(url.pathname==="/api/dashboard"){
    sessions.push(req.postDataJSON().initData);
    if(mode==="timeout"&&sessions.length===1)await reply;
   }
   const res=await worker.fetch(new Request(url,{method:req.method(),body:req.postData()}),env);
   return route.fulfill({status:res.status,headers:Object.fromEntries(res.headers),body:await res.text()});
  });
  try{
   const raw=mode==="late"?"":mode==="invalid"?valid+"&extra=1":valid;
   await page.goto("https://zen-ui.test/app"+(raw?"#tgWebAppData="+encodeURIComponent(raw):""),{waitUntil:"domcontentloaded",timeout:6000});
   await page.locator("#home h1").first().waitFor({state:"visible",timeout:3000});
   const auth=label=>page.waitForFunction(value=>document.querySelector("#auth").textContent===value,label,{timeout:5000});
   if(mode==="timeout"){
    await page.locator("#notice").filter({hasText:"20 секунд"}).waitFor({timeout:25000});
    assert.equal(await page.locator("#refresh").isEnabled(),true);
   }
   const before=mode==="late"?"Нет входа":mode==="hash"?"Владелец":"Не подтверждён";
   await auth(before);
   assert.deepEqual(sessions,raw?[raw]:[]);
   releaseSDK();
   await page.waitForFunction(()=>window.sdkReady&&document.documentElement.dataset.theme==="dark"&&!document.querySelector("#fullscreen").hidden,null,{timeout:5000});
   await auth(mode==="late"?"Владелец":before);
   assert.deepEqual(sessions,[raw||valid],"late SDK must not replay a submitted session");
   if(mode==="timeout"){
    releaseReply();
    await page.locator("#refresh").click();
    await auth("Владелец");
    assert.deepEqual(sessions,[valid,valid],"only an explicit retry follows timeout");
   }
   assert.deepEqual(errors,[]);
   console.log(JSON.stringify({mode,dashboardChecks:sessions.length,errors}));
  }finally{
   releaseSDK();releaseReply();
   await page.close();
  }
 }
}finally{await browser.close();}
