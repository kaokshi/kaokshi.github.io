import test from "node:test";
import assert from "node:assert/strict";
import {EventEmitter} from "node:events";
import {createRequire} from "node:module";
import {spawnSync} from "node:child_process";
import {openStudioReport,syncStudio} from "../scripts/zen_studio_sync.mjs";
import {sealStudioState} from "./studio-auth.mjs";
import {AnalyticsHandler, STUDIO_CHANNELS} from "./studio-analytics.mjs";

const as = Object.fromEntries(STUDIO_CHANNELS.map((c,i)=>[c,String(i+1).repeat(24)]));
const urls=Object.fromEntries(STUDIO_CHANNELS.map(c=>[c,"https://dzen.ru/profile/editor/id/"+as[c]+"/publications-stat"]));
const timeout = () => Object.assign(Error("page.goto: Timeout 9000ms exceeded."), {name:"TimeoutError"});
const stamp=Date.parse("2026-12-13T10:00:00Z");
const docDay="2026-12-11";
const fixtureKey="bc".repeat(32);
const playwright = process.env.ZEN_STUDIO_CHROMIUM;
const sid="37e6e807-a036-44af-9cbf-9853733819bd";
const keyEnrolled=Object.keys(urls)[0];

const fixtureCreator=`
from tests.test_zen_dzen_xlsx import fixture
import sys, io, zipfile
channel, account, date = sys.argv[1:4]
data = fixture(channel, start=date, end=date)
out = io.BytesIO()
with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(out, 'w') as new:
    for name in original.namelist():
        new.writestr(name, original.read(name).replace(b"a"*24, account.encode()) if name.startswith("xl/worksheets") else original.read(name))
sys.stdout.buffer.write(out.getvalue())
`;
const workbook = (channel, date=docDay, id=as[channel]) => {
 const result=spawnSync("python",["-B","-c",fixtureCreator,channel,id,date]);
 assert.equal(result.status,0,result.stderr?.toString());
 return result.stdout;
};

const absent = {count:async()=>0,filter(){return this},or(){return this},first(){return this}};
class Page extends EventEmitter {
 constructor(channel, mode, owner, cache) {
  super();this.channel=channel;this.mode=mode;this.owner=owner;this.current="about:blank";this.frame={};
  this.reads=0;this.opens=0;this.downloads=0;this.report=cache;this.renderable=true;
  this.audit=[];this.firstUrl=null;
 }
 url(){return this.current;}
 mainFrame(){return this.frame;}
 context(){return this.owner;}
 newResponse(code=200,{top=true, url=this.current, direct=true, html=true, navigation=true, combined=false}={}){
  const first={isNavigationRequest:()=>navigation,method:()=>combined?"POST":"GET",resourceType:()=>navigation?"document":"xhr",
   frame:()=>{if(this.mode==="frameUnavailable")throw Error("frame_unavailable");return top?this.frame:{};},redirectedFrom:()=>direct?null:{}};
  return {url:()=>url,request:()=>first,ok:()=>code>=200&&code<300,status:()=>code,fromServiceWorker:()=>this.mode==="fromServiceWorker",headers:()=>({"content-type":html?"text/html; charset=utf-8":"application/json"}),allHeaders:async()=>({"content-type":html?"text/html; charset=utf-8":"application/json"})};
 }
 async goto(url, options){
  this.opens++; assert.equal(this.opens,1,"a second GET is never safe here");assert.equal(url,urls[this.channel]+"?statType=publications");
  assert.equal(options.waitUntil,"domcontentloaded");assert.equal(options.timeout,9000);
  this.audit.push("initial-navigation");this.firstUrl=url;
  if(this.mode==="transport")throw Error("net::ERR_CONNECTION_REFUSED");
  if(this.mode==="beforeHeaders")throw timeout();
  this.current=url;
  if(this.mode==="pathMismatch")this.current=urls.science+"?statType=publications";
  if(this.mode==="wrongTab")this.current=urls[this.channel]+"?statType=subscribers";
  if(this.mode==="foreign")this.current="https://login.invalid/";
  if(this.mode==="redirect")this.current=url;
  const r=this.newResponse(this.mode==="badHeaders"?404:200,{
   top:this.mode!=="subframe",direct:this.mode!=="redirect",html:this.mode!=="nonHtml",
   navigation:this.mode!=="xhr",combined:this.mode==="nonGet",url,
  });
  this.emit("response",r);
  if(this.mode==="ambiguous"){
   const second=this.newResponse(200);
   this.emit("response",second);
  }
  if(this.mode==="neverReady")this.renderable=false;
  if(this.mode==="ok"||this.mode==="normal404")return this.mode==="normal404"?this.newResponse(404):r;
  throw timeout();
 }
 waitForLoadState(){throw Error("no second wait for DOMContentLoaded");}
 reload(){throw Error("must not reload");}
 locator(selector){
  if(selector==="body")return {innerText:async()=>{this.reads++;this.audit.push("read-body");
   if(!this.renderable)throw timeout();
   return this.mode==="challenge"?"Проверка безопасности":this.mode==="login"?"Войти в Дзен":"Публикации";
  }};
  return absent;
 }
 getByRole(role,{name}){
  if(role==="button"&&name==="Скачать XLSX")return this.exportControl();
  return absent;
 }
 getByText(value){
  if(value instanceof RegExp&&String(value).includes("Данные"))return {first(){return this},innerText:async()=> this.mode==="noWatermark"?"": "Данные в таблице за период по 11 декабря 2026"};
  if(value==="Вчера")return {count:async()=>1,filter(){return this},first(){return this},click:async()=>{this.audit.push("select-day");if(this.mode==="afterDayWrongTab")this.current=this.firstUrl.replace("publications","subscribers");if(this.mode==="afterDayChallenge")this.mode="challenge";}};
  if(value instanceof RegExp&&String(value).includes("месяц"))return {count:async()=>1,filter(){return this},first(){return this},click:async()=>this.audit.push("open-period"),waitFor:async()=>this.audit.push("period-control"),isVisible:async()=>this.mode!=="periodHidden"};
  return absent;
 }
 exportControl(){
  return {or(){return this},filter(){return this},first(){return this},count:async()=>1,waitFor:async()=>{},
   boundingBox:async()=>({x:1,y:1,width:20,height:20}),click:async()=>{
    this.downloads++;
    assert.equal(this.downloads,1);
    this.audit.push("export");
    this.cdp.emit("Fetch.requestPaused",{request:{url:"https://dzen.ru/fixture-export"},requestId:"req",
     responseStatusCode:200,responseHeaders:[{name:"content-type",value:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}]});
   }};
 }
 cdpSession(){
  const cdp=new EventEmitter();
  this.cdp=cdp;cdp.detach=async()=>{};
  cdp.send=async(method,args)=>{
   if(method==="Fetch.takeResponseBodyAsStream")return {stream:"stream"};
   if(method==="IO.read"){this.audit.push("read-xlsx");return {data:this.report.toString("base64"),base64Encoded:true,eof:true};}
   return {};
  };
  return cdp;
 }
}

async function setup({mode="recover", wrongPeriod=false, wrongChannel=false, replay=false}={}){
 let clock=replay ? stamp-3600000 : stamp;
 const xlsx=Object.fromEntries(STUDIO_CHANNELS.map(c=>[c,workbook(c,
  wrongPeriod && c==="legends"?"2026-12-10":docDay,wrongChannel&&c==="legends"?as.science:as[c])]));
 const contexts=[],pages=[];
 const fn=async (address,http)=>{
  if(http==="POST")return {sessionId:sid};
  if(http==="DELETE")return {status:"closed"};
  if(http==="GET")return {sessionId:sid,startTime:clock,endTime:clock+1000,closeReason:1};
  throw Error("non_fixture_cloud_call");
 };
 const initial = {cookies:[{domain:".dzen.ru",name:"dzen",value:"synthetic",httpOnly:true,secure:true,expires:-1}],origins:[]};
 const encrypted = Object.fromEntries(await Promise.all(STUDIO_CHANNELS.map(async c=>[c,
  {envelope:await sealStudioState(initial,fixtureKey,urls[c]),bound:c}])));
 const client={root:"https://browser.invalid/browser",call:fn,active:async()=>[],usage:async()=>0,
  connect:async()=>({close:async()=>{},newContext:async()=>{
   const channel=STUDIO_CHANNELS[contexts.length];
   const context={newPage:async()=>{const page=new Page(channel,channel==="legends"?mode:"ok",context,xlsx[channel]);pages.push(page);return page;},
    newCDPSession:async page=>page.cdpSession()};
   contexts.push(context);return context;
  }})};
 const original = {auth:"ready", acceptance:STUDIO_CHANNELS.length, accepted:[...STUDIO_CHANNELS],
  latest:Object.fromEntries(STUDIO_CHANNELS.map(c=>[c,{channelId:as[c],channel:c,digest:"f".repeat(64),start:"2026-12-10",end:"2026-12-10",
   observedAt:new Date(stamp-3600000).toISOString(),all:{impressions:4},dzen:{impressions:4}}])),
  lastSuccess:new Date(stamp-3600000).toISOString(),lastCollection:new Date(stamp-3600000).toISOString()};
 const data=new Map([["status",structuredClone(original)],["vault",{generation:crypto.randomUUID(),envelope:encrypted[keyEnrolled].envelope}]]);
 const storage={get:async k=>structuredClone(data.get(k)),transaction:async f=>f({
  get:async k=>structuredClone(data.get(k)),put:async(k,v)=>data.set(k,structuredClone(v)),
  delete:async k=>data.delete(k),
 })};
 const handler=new AnalyticsHandler({storage},{ZEN_STUDIO_SYNC_ENABLED:"true"},()=>{throw Error("unexpected outgoing");},()=>clock);
 const finishes=[];
 const ask=async(action,input)=>{
  if(action==="finish")finishes.push(structuredClone(input));
  const result=await handler.fetch(new Request("https://studio-fixture.invalid/analytics/"+action,{method:"POST",body:JSON.stringify(input)}));
  const json=await result.json();
  if(!result.ok)throw Error(json.error);
  return action==="claim"?{...json,envelopes:encrypted}:json;
 };
 const env={ZEN_STUDIO_VAULT_KEY:fixtureKey,DZEN_STUDIO_EXPORT_PATH:"/fixture-export",DZEN_STUDIO_EXPORT_LABEL:"Скачать XLSX"};
 for(const c of STUDIO_CHANNELS)env["DZEN_"+c.toUpperCase()+"_STATS_URL"]=urls[c];
 const scan=()=>syncStudio({mode:"hourly",env,request:ask,client,now:()=>clock});
 let first;
 if(replay){
  assert.equal((await scan()).status,"passed");
  first=structuredClone(data.get("status"));
  clock=stamp;
  contexts.length=pages.length=finishes.length=0;
 }
 const result=await scan();
 assert.equal(finishes.length,1);
 assert.equal(pages.length,STUDIO_CHANNELS.length);
 assert.ok(result.closed);
 for(const p of pages){assert.equal(p.opens,1);assert.equal(p.listenerCount("response"),0);}
 return {result,finish:finishes[0],pages,saved:data.get("status"),original,first,
  keys:[...data.keys()].filter(k=>k.startsWith("history:"))};
}

test("a received exact document survives one DOMContentLoaded timeout without a second navigation", async()=>{
 const x=await setup();
 assert.equal(x.result.status,"passed");
 assert.equal(x.finish.reports.length,STUDIO_CHANNELS.length);
 assert.deepEqual(x.finish.reports.map(r=>[r.channel,r.start,r.end]),STUDIO_CHANNELS.map(c=>[c,docDay,docDay]));
 assert.equal(x.keys.length,STUDIO_CHANNELS.length);
 for(const p of x.pages){assert.equal(p.downloads,1);assert.equal(p.audit.filter(x=>x==="read-xlsx").length,1);}
 assert.equal(x.saved.lastCollection,new Date(stamp).toISOString());
});

test("a recovered replay cannot turn the same workbook into fresh daily data", async()=>{
 const x=await setup({replay:true});
 assert.equal(x.result.status,"passed");
 assert.equal(x.keys.length,STUDIO_CHANNELS.length);
 assert.deepEqual(x.saved.latest,x.first.latest);
 assert.deepEqual(x.saved.daily,x.first.daily);
 assert.ok(Object.values(x.saved.latest).every(r=>r.end===docDay && r.observedAt===new Date(stamp-3600000).toISOString()));
 assert.ok(x.pages.every(p=>p.downloads===1));
 assert.equal(x.saved.lastCollection,new Date(stamp).toISOString());
});

test("normal navigation still imports all three isolated channels once", async()=>{
 const x=await setup({mode:"ok"});
 assert.equal(x.result.status,"passed");
 assert.deepEqual(x.finish.reports.map(r=>r.channel),STUDIO_CHANNELS);
 assert.equal(x.keys.length,STUDIO_CHANNELS.length);
 assert.equal(x.pages.filter(p=>p.downloads===1).length,STUDIO_CHANNELS.length);
});

test("failed navigation never starts any export or promotes the previously saved period", async (t)=>{
 for(const mode of ["beforeHeaders","transport","pathMismatch","wrongTab","foreign","redirect","badHeaders","normal404","subframe","ambiguous","nonHtml","xhr","nonGet","fromServiceWorker","frameUnavailable","neverReady","login","challenge","periodHidden","noWatermark"]){
  await t.test(mode,async()=>{
   const x=await setup({mode});
   assert.equal(x.result.status,"failed",mode);
   assert.equal(x.pages.reduce((sum,p)=>sum+p.downloads,0),0,mode);
   assert.deepEqual(x.finish.reports,[]);
   assert.deepEqual(x.saved.latest,x.original.latest);
   assert.equal(x.saved.lastSuccess,x.original.lastSuccess);
   assert.equal(x.saved.lastCollection,x.original.lastCollection);
   assert.deepEqual(x.keys,[]);
  });
 }
});

test("recovery still refuses a different channel id or stale workbook and never retries a download/import",async(t)=>{
 for(const reason of ["wrongPeriod","wrongChannel"])await t.test(reason,async()=>{
  const x=await setup({[reason]:true});
  assert.equal(x.result.status,"failed");
  assert.deepEqual(x.finish.reports,[]);
  assert.deepEqual(x.saved.latest,x.original.latest);
  assert.equal(x.saved.lastCollection,x.original.lastCollection);
  assert.deepEqual(x.keys,[]);
  assert.equal(x.pages.filter(p=>p.channel==="legends")[0].downloads,1);
  assert.ok(x.pages.every(p=>p.downloads<=1));
 });
});

test("recovered flow checks the same visible channel before export and does not retry if it changes",async(t)=>{
 for(const mode of ["afterDayWrongTab","afterDayChallenge"])await t.test(mode,async()=>{
  const x=await setup({mode});
  assert.equal(x.result.status,"failed");
  assert.deepEqual(x.finish.reports,[]);
  assert.deepEqual(x.saved.latest,x.original.latest);
  assert.equal(x.saved.lastCollection,x.original.lastCollection);
  assert.equal(x.pages.find(p=>p.channel==="legends").downloads,0);
  assert.ok(x.pages.every(p=>p.downloads<=1));
 });
});

test("real Chromium opens one synthetic request, recovers only the committed report and rejects ambiguous pages",
 {skip: !playwright && "set ZEN_STUDIO_CHROMIUM for the isolated browser check", timeout: 100000}, async (t)=>{
 const {chromium} = createRequire(import.meta.url)("playwright-core");
 const browser=await chromium.launch({executablePath:playwright,headless:true,args:[
  "--disable-background-networking","--disable-sync","--disable-component-update",
  "--no-pings","--disable-extensions","--no-proxy-server",
  "--host-resolver-rules=MAP * ~NOTFOUND","--disable-default-apps","--disable-gpu",
 ]});
 let alias=0;
 try {
  for(const mode of ["baseline","recover","normal","no-document","challenge","login","wrong-tab","redirect","bad-status"]){
   // Reserved .invalid origin: even a route escape cannot contact an external service.
   const origin="https://studio-fixture.invalid",path="/profile/editor/id/"+String(++alias).padStart(24,"6")+"/publications-stat";
   const route={url:origin+path};
   const url=route.url+"?statType=publications";
   const context=await browser.newContext({serviceWorkers:"block",acceptDownloads:false});
   const page=await context.newPage();
   let requests=[], held=0, scriptStarted=0;
   await context.route("**/*",async (r)=>{
    const req=r.request(),u=req.url();
    assert.equal(req.method(),"GET");
    if(u===url){
     requests.push("document");
     if(mode==="no-document"){held++;return;}
     if(mode==="redirect")return r.fulfill({status:302,headers:{location:origin+"/synthetic-login"}});
     const code=mode==="bad-status"?404:200;
     let body='<p>Данные в таблице за период по 11 декабря 2026</p>';
     if(mode==="challenge")body="Проверка безопасности";
     if(mode==="login")body="Войти в Дзен";
     if(mode==="wrong-tab")body+='<script>history.replaceState(null,"","?statType=subscribers")</script>';
     const hang=mode!=="normal";
     body+=hang?'<script defer src="/synthetic-hang.js"></script>':"";
     return r.fulfill({status:code,contentType:"text/html; charset=utf-8",body});
    }
    if(u===origin+"/synthetic-hang.js"){scriptStarted++;return;}
    if(u===origin+"/synthetic-login")return r.fulfill({status:200,contentType:"text/html",body:"Войти в Дзен"});
    return r.abort();
   });
   const start=performance.now();let response;
   if(mode==="baseline"){
    await assert.rejects(page.goto(url,{waitUntil:"domcontentloaded",timeout:9000}),e=>e.name==="TimeoutError" && e.message.startsWith("page.goto: Timeout 9000ms exceeded."));
    assert.equal(scriptStarted,1);
    assert.equal(page.url(),url);
   }else if(mode==="recover"||mode==="normal"){
    response=await openStudioReport(page, route, f=>f());
    assert.equal(response,mode==="recover");
    assert.match(await page.locator("body").innerText(),/11 декабря/);
    assert.equal(scriptStarted,mode==="recover"?1:0);
   }else {
    await assert.rejects(openStudioReport(page,route,f=>f()),e=>e.name==="TimeoutError"||["auth_expired","challenge"].includes(e.message)||mode==="redirect"&&(/net::ERR_/.test(e.message)||e.message==="channel_mismatch")||mode==="bad-status"&&e.message==="channel_mismatch",mode);
   }
   assert.deepEqual(requests,["document"]);
   assert.equal(page.listenerCount("response"),0);
   const elapsed=Math.round(performance.now()-start);
   t.diagnostic(JSON.stringify({mode,recovered:response??false,requests:requests.length,scriptStarted,held,elapsed}));
   await context.close();
  }
 } finally {await browser.close();}
});
