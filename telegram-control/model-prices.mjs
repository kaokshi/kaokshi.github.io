// Normalize a trusted RouterAI /models response. Never infer prices or capabilities.
// A catalogue snapshot is valid only for the specified observation window.
const MAX_AGE_MS=300000;
const decimal=v=>{
 if(typeof v!=="string"&&typeof v!=="number")return null;
 if(typeof v==="number"&&(!Number.isFinite(v)||v<0))return null;
 const s=String(v);
 return /^(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(s)&&Number.isFinite(Number(s))&&Number(s)>=0?s:null;
};
export function verifiedCatalogue(defaults,snapshot,now=Date.now()){
 const rows=snapshot?.data;
 const at=snapshot?.observedAt;
 const fresh=snapshot?.source==="routerai:/models"&&Number.isSafeInteger(at)&&Number.isSafeInteger(now)&&now>=at&&now-at<=MAX_AGE_MS&&Array.isArray(rows);
 const counts=new Map();
 if(fresh)for(const row of rows)if(typeof row?.id==="string")counts.set(row.id,(counts.get(row.id)||0)+1);
 return defaults.map(base=>{
  const unverified={...base,priceVerified:false,priceSource:null,pricing:null,observedAt:null};
  if(!fresh)return unverified;
  if(counts.get(base.id)!==1)return {...unverified,available:false};
  const row=rows.find(x=>x?.id===base.id);
  const fields=base.id==="openai/gpt-image-2.5-sunburst"?{image_output:"token",prompt:"token"}
   :base.capability==="image"?{image_output:"image"}:base.capability==="text"?{prompt:"token",completion:"token"}:null;
  if(!fields)return {...unverified,available:false};
  const pricing={};
  for(const [key,unit] of Object.entries(fields)){
   const value=decimal(row?.pricing?.[key]);
   if(value===null||row?.pricing_units?.[key]!==unit)return unverified;
   if(base.capability==="image"&&Number(value)<=0)return unverified;
   pricing[key]={value,unit};
  }
  if(base.capability==="text")for(const key of ["input_cache_write","input_cache_write_1h"]){
   if(!Object.hasOwn(row.pricing,key))continue;
   const value=decimal(row.pricing[key]);
   if(value===null||row?.pricing_units?.[key]!=="token")return unverified;
   pricing[key]={value,unit:"token"};
  }
  return {...base,priceVerified:true,priceSource:"routerai:/models",pricing,observedAt:at};
 });
}

// The owner opens model settings long after any scheduled sync, so a 5-minute snapshot is
// almost always stale and every model shows "price not verified". Refresh it on demand from
// RouterAI's read-only /models (no inference, no charge). Failures leave the old snapshot,
// so the UI keeps reporting unverified prices honestly instead of guessing.
const PRICE_FIELDS=["prompt","completion","image_output","input_cache_write","input_cache_write_1h"];
const REFRESH_AFTER_MS=240000;
export async function refreshCatalogue(storage,env,allowedIds,now=Date.now(),fetcher=fetch){
 const old=await storage.get("models:verified-catalogue");
 if(old?.source==="routerai:/models"&&Number.isSafeInteger(old.observedAt)&&now>=old.observedAt&&now-old.observedAt<REFRESH_AFTER_MS)return "fresh";
 if(!env?.ROUTERAI_API_KEY)return "unavailable";
 try{
  const r=await fetcher("https://routerai.ru/api/v1/models",{headers:{Authorization:"Bearer "+env.ROUTERAI_API_KEY,Accept:"application/json"},redirect:"manual",signal:AbortSignal.timeout(8000)});
  if(!r.ok)return "unavailable";
  const rows=(await r.json())?.data;
  if(!Array.isArray(rows))return "unavailable";
  const allowed=new Set(allowedIds),seen=new Set(),data=[];
  for(const row of rows){
   if(!row||!allowed.has(row.id)||seen.has(row.id)||typeof row.pricing!=="object"||typeof row.pricing_units!=="object")continue;
   seen.add(row.id);
   const pricing={},units={};
   for(const k of PRICE_FIELDS){
    const v=row.pricing?.[k];
    if((typeof v==="string"||typeof v==="number")&&decimal(v)!==null)pricing[k]=String(v);
    if(["token","image"].includes(row.pricing_units?.[k]))units[k]=row.pricing_units[k];
   }
   data.push({id:row.id,pricing,pricing_units:units});
  }
  if(!data.length||data.length>16)return "unavailable";
  await storage.transaction(async tx=>{
   const current=await tx.get("models:verified-catalogue");
   if(current?.observedAt>now)return;
   await tx.put("models:verified-catalogue",{source:"routerai:/models",observedAt:now,data});
  });
  return "refreshed";
 }catch{return "unavailable";}
}
