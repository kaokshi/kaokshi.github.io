import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";
import {HTML,JS,CSS} from "./ui.mjs";
import {solarJS} from "./solar.mjs";

test("the two cards have independent SVG resources and ship in the Worker",()=>{
 const ids=[...HTML.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
 assert.equal(new Set(ids).size,ids.length);
 for(const [,key] of HTML.matchAll(/url\(#([^)]+)\)/g))assert.ok(ids.includes(key));
 assert.equal(HTML.match(/class="sun-art (day|night)"/g).length,4);
 assert.ok(HTML.indexOf('id="analytics"')<HTML.indexOf("<footer>"));
 assert.match(CSS,/prefers-reduced-motion:reduce/);
 assert.match(readFileSync(new URL("./deploy.mjs",import.meta.url),"utf8"),/"solar.mjs"/);
 assert.ok(!solarJS.includes("innerHTML"));
});
test("local clock follows configured boundaries without overriding manual themes",()=>{
 for(const [hour,theme] of [[6,"dark"],[7,"light"],[18,"light"],[19,"dark"]]){
  const snippet=JS.slice(JS.indexOf("function resolveTheme("),JS.indexOf("function initTheme("));
  const resolve=runInNewContext(snippet+";resolveTheme",{Date:class{getHours(){return hour;}}});
  assert.equal(resolve("clock"),theme);
  for(const manual of ["dark","light"])assert.equal(resolve(manual),manual);
 }
});
test("toast needs a fresh, observed transition and has no delivery side effects",()=>{
 const node={textContent:""};
 const update=runInNewContext(solarJS.split("solarSettings();")[0]+";solarJobs",{
  by:()=>node,setTimeout:()=>1,clearTimeout(){}});
 const sample=(status,observedAt=Date.now())=>[{id:"fixture",executorReceipt:{observedAt,articles:[{id:"sample",stages:[{status}]}]}}];
 update(sample("passed"));assert.equal(node.textContent,"");
 update(sample("not_started"));update(sample("passed",Date.now()-400000));
 assert.equal(node.textContent,"");
 update(sample("not_started"));update(sample("passed"));
 assert.match(node.textContent,/Все этапы пройдены/);
 node.textContent="";update(sample("passed"));assert.equal(node.textContent,"");
});
