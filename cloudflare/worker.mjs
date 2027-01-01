import calendar from "../auction-closures.json" with {type:"json"};
// The date archive accepts official listing metadata only. Public price JSON is
// verified separately. Never populate the official calendar from a price index.
const SITE = "https://adnacf.co.kr";
const REPO = "Junhyuk/andong-nh-market-data";
const RAW = "https://raw.githubusercontent.com/" + REPO + "/main/";
const DISPATCH = "https://api.github.com/repos/" + REPO + "/actions/workflows/market-board.yml/dispatches";
const header = {"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"};
const reply = (data,status=200) => Response.json(data,{status,headers:header});
const iso = ms => new Date(ms).toISOString().replace(/[.]\d+Z$/,"Z");
const dayAt = ms => new Date(ms+9*3600_000).toISOString().slice(0,10);
export const validBoard = s => typeof s==="string" && /^price_?\d{4}$/.test(s);
const validId = s => typeof s==="string" && /^[1-9]\d{0,17}$/.test(s);
const closedDays=new Set(calendar.notices.flatMap(item=>item.dates));
export function windowAt(ms) {
  const date=new Date(ms+9*3600_000);
  const day=dayAt(ms);
  const closed=date.getUTCDay()===0 || closedDays.has(day);
  const m=date.getUTCHours()*60+date.getUTCMinutes();
  const beforeStart=m<9*60+30;
  const late=!closed && (m===1110 || m===1230);
  return {day,closed,beforeStart,late,active:!closed && !beforeStart && (late || (m<=1070 && m%5===0))};
}
export function nextCheck(ms,completed=false) {
  let next=(Math.floor(ms/300000)+1)*300000;
  const today=dayAt(ms);
  for(;;next+=300000){
    const {day,active,late}=windowAt(next);
    if((active||late) && (!completed||day!==today))return next;
  }
}
export function parseTitle(title) {
  const m=/(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*(?:일|(?=\())/.exec(title);
  if(!m)return "";
  const date=m[1]+"-"+m[2].padStart(2,"0")+"-"+m[3].padStart(2,"0");
  return Number.isFinite(Date.parse(date)) && iso(Date.parse(date)).startsWith(date)?date:"";
}
function validEntry(e,today) {
  if(!e || !validBoard(e.boTable) || !validId(e.wrId) || typeof e.title!=="string"
      || e.title.length>300 || !/^\d{4}-\d\d-\d\d$/.test(e.tradeDate)
      || new Date(e.tradeDate).getUTCDay()===0 || e.tradeDate<"2025-01-01" || e.tradeDate>today)return false;
  const day=parseTitle(e.title);
  return day===e.tradeDate || (e.boTable==="price2025" && e.wrId==="321"
    && day==="2025-12-25" && e.tradeDate==="2025-12-26");
}
async function upsert(db,entries,checkedAt) {
  if(!entries.length)return;
  const insert=db.prepare(`INSERT INTO auction_dates(board,post,trade_date,title,checked_at)
      VALUES(?,?,?,?,?) ON CONFLICT(board,post) DO UPDATE SET trade_date=excluded.trade_date,
      title=excluded.title,checked_at=excluded.checked_at WHERE excluded.checked_at>=auction_dates.checked_at
      AND (auction_dates.trade_date<>excluded.trade_date OR auction_dates.title<>excluded.title)`);
  await db.batch(entries.map(e=>insert.bind(e.boTable,e.wrId,e.tradeDate,e.title,checkedAt)));
}
async function limited(res,limit){
  if(!res.body || Number(res.headers.get("Content-Length"))>limit)throw Error("body limit");
  const reader=res.body.getReader(),parts=[];
  let n=0;
  for(;;){
    const {done,value}=await reader.read();
    if(done)break;
    n+=value.length;
    if(n>limit){await reader.cancel();throw Error("body limit");}
    parts.push(value);
  }
  const bytes=new Uint8Array(n);let offset=0;
  for(const part of parts){bytes.set(part,offset);offset+=part.length;}
  return bytes;
}
const decode=bytes=>new TextDecoder("utf-8",{fatal:true}).decode(bytes);
async function get(url){
  const r=await fetch(url,{redirect:"manual",signal:AbortSignal.timeout(9000),
    headers:{"Cache-Control":"no-cache","User-Agent":"AndongMarketSync/1.0 (public market calendar)"}});
  if(!r.ok)throw Error("http "+r.status);
  return r;
}
function boardFrom(href){
  try{
    const u=new URL(href,SITE+"/web/");
    if(u.origin!==SITE || u.username || u.password || u.pathname!=="/web/bbs/board.php")return null;
    const table=u.searchParams.get("bo_table");
    if(!validBoard(table)||u.searchParams.getAll("bo_table").length!==1)return null;
    return {table,id:u.searchParams.get("wr_id")};
  }catch{return null;}
}
async function scan(url,selector){
  const links=[];
  let active=null;
  const parser=new HTMLRewriter().on(selector,{element(el){
    active=null;
    const link=boardFrom((el.getAttribute("href")||"").replaceAll("&amp;","&"));
    if(!link || links.length>256)return;
    const item={...link,title:""};links.push(item);active=item;
    el.onEndTag(()=>{item.title=item.title.replace(/\s+/g," ").trim();active=null;});
  },text(t){
    const item=active;
    if(item && item.title.length<300)item.title+=t.text;
  }});
  const source=await get(url);
  await limited(parser.transform(source),2*1024*1024);
  return links;
}
async function official(db,ms) {
  const day=dayAt(ms);
  let board=await db.prepare("SELECT value FROM settings WHERE name=?").bind("board:"+day).first("value");
  if(!validBoard(board)){
    const menu=await scan(SITE+"/web/","a[href]");
    const names=new Set(menu.filter(l=>!l.id && l.title.trim()==="시세동향").map(l=>l.table));
    if(names.size!==1)throw Error("menu unavailable");
    board=Array.from(names)[0];
    await db.prepare("INSERT OR REPLACE INTO settings(name,value) VALUES(?,?)").bind("board:"+day,board).run();
  }
  const links=await scan(SITE+"/web/bbs/board.php?bo_table="+board,".board-list td.td-subject a[href]");
  const posts=[];
  for(const {table,id,title} of links){
    const entry={boTable:table,wrId:id,title,tradeDate:parseTitle(title)};
    if(table===board && validEntry(entry,day))posts.push(entry);
  }
  if(!posts.length)throw Error("listing empty or changed");
  await upsert(db,posts,iso(ms));
  return posts;
}
const validHash=value=>typeof value==="string" && /^[0-9a-f]{64}$/.test(value);
const sha256=async bytes=>{
  const digest=new Uint8Array(await crypto.subtle.digest("SHA-256",bytes));
  return Array.from(digest,b=>b.toString(16).padStart(2,"0")).join("");
};
async function verifiedPrice(day,slot,expected) {
  const revision=expected?.indexSha256;
  const raw=await limited(await get(RAW+"market-index.json?slot="+(revision||slot)),65536);
  if(revision && await sha256(raw)!==revision)return null;
  const index=JSON.parse(decode(raw));
  const item=index.entries?.[0];
  if(index.schemaVersion!==1 || !Array.isArray(index.entries) || index.entries.length>100 ||
      item?.tradeDate!==day || !validBoard(item.boTable) || !validId(item.wrId) ||
      !validHash(item.sha256) || !Number.isFinite(Date.parse(index.checkedAt)) ||
      Date.parse(index.checkedAt)>Date.now()+120000 ||
      (revision?dayAt(Date.parse(index.checkedAt))<day:dayAt(Date.parse(index.checkedAt))!==day) ||
      (expected && (expected.boTable!==item.boTable || expected.wrId!==item.wrId)) ||
      (revision && expected.sha256!==item.sha256))return null;
  const path="prices/"+item.boTable+"/"+item.wrId+".json?sha256="+item.sha256;
  const bytes=await limited(await get(RAW+path),2097152);
  if(await sha256(bytes)!==item.sha256)return null;
  const data=JSON.parse(decode(bytes));
  if(data.schemaVersion!==1 || data.tradeDate!==day || data.wrId!==item.wrId
    || data.boTable!==item.boTable || !Array.isArray(data.rows) || !data.rows.length || data.rows.length>5000)return null;
  for(const row of data.rows){
    if(!Array.isArray(row)||row.length!==9||!row.every(v=>typeof v==="string"))return null;
    const [hi,lo,avg]=row.slice(6).map(p=>Number(p.replaceAll(",","")));
    if(!(avg>0 && hi>=avg) || (lo>0 && avg<lo))return null;
  }
  return {item,checkedAt:index.checkedAt,raw,bytes};
}

// An index is visible to the app only together with its exact detail. A delayed
// response from a previous day or revision cannot overwrite a newer snapshot.
async function saveMarket(db,day,slot,expected,ms){
  const snapshot=await verifiedPrice(day,slot,expected);
  if(!snapshot)return false;
  const {item,checkedAt,raw,bytes}=snapshot;
  if(!await db.prepare("SELECT post FROM auction_dates WHERE board=? AND post=? AND trade_date=?")
      .bind(item.boTable,item.wrId,day).first())return false;
  // Leave room for metadata below D1's 2 MB row limit. Never truncate JSON.
  if(raw.length+bytes.length>1999000)throw Error("price snapshot too large");
  const [,marked]=await db.batch([
    db.prepare(`INSERT INTO market_snapshot(id,trade_date,checked_at,digest,market_index,price)
       VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET trade_date=excluded.trade_date,
       checked_at=excluded.checked_at,digest=excluded.digest,market_index=excluded.market_index,
       price=excluded.price WHERE excluded.trade_date>=market_snapshot.trade_date
       AND excluded.checked_at>market_snapshot.checked_at`)
       .bind(day,checkedAt,item.sha256,decode(raw),decode(bytes)),
    db.prepare(`INSERT OR REPLACE INTO completed(day,board,post,digest,checked_at)
       SELECT trade_date,?,?,digest,? FROM market_snapshot
       WHERE id=1 AND trade_date=? AND digest=? AND checked_at=?`)
       .bind(item.boTable,item.wrId,iso(ms),day,item.sha256,checkedAt)
  ]);
  return marked.meta.changes===1;
}

async function syncMarket(request,db){
  let e;
  try{e=JSON.parse(decode(await limited(request,1024)));}catch{return reply({ok:false},400);}
  if(!e || !validBoard(e.boTable) || !validId(e.wrId) || !validHash(e.sha256) ||
     !validHash(e.indexSha256) || !/^\d{4}-\d\d-\d\d$/.test(e.tradeDate) ||
     e.tradeDate>dayAt(Date.now()))return reply({ok:false},400);
  try{
    const ok=await saveMarket(db,e.tradeDate,null,e,Date.now());
    return reply({ok},ok?200:409);
  }catch(error){
    console.warn("Snapshot unavailable",error.message);
    return reply({ok:false},503);
  }
}

async function getMarket(url,db){
  const index=url.pathname==="/v1/market-index.json";
  const hashes=url.searchParams.getAll("sha256");
  if(!index && (hashes.length!==1 || !validHash(hashes[0])))return reply({error:"invalid hash"},400);
  const value=index
    ? await db.prepare("SELECT market_index FROM market_snapshot WHERE id=1").first("market_index")
    : await db.prepare("SELECT price FROM market_snapshot WHERE id=1 AND digest=?").bind(hashes[0]).first("price");
  if(!value)return reply({error:"not available"},index?503:404);
  return new Response(value,{headers:{"Content-Type":"application/json; charset=utf-8",
    "X-Content-Type-Options":"nosniff","Cache-Control":index?"no-store":"public, max-age=86400, immutable"}});
}
async function dispatch(env,publish=true) {
  if(!env.ACTIONS_DISPATCH_TOKEN)throw Error("missing dispatch binding");
  const resp=await fetch(DISPATCH,{method:"POST",redirect:"manual",signal:AbortSignal.timeout(10000),
    headers:{Authorization:"Bearer "+env.ACTIONS_DISPATCH_TOKEN,"User-Agent":"AndongMarketSync/1.0",
      Accept:"application/vnd.github+json","Content-Type":"application/json"},
    body:JSON.stringify({ref:"main",inputs:{publish,probe:true}})});
  if(!resp.ok)throw Error("dispatch failed "+resp.status);
  await resp.body?.cancel();
}
export async function tick(ms,env,manual=false) {
  const {day,active,late,closed,beforeStart}=windowAt(ms);
  // An alarm may already have been armed before the closure was announced.
  if(closed)return "closed";
  if(beforeStart||(!active&&!late&&!manual))return "outside";
  const db=env.DB, slot=String(Math.floor(ms/300000));
  if(await db.prepare("SELECT day FROM completed WHERE day=?").bind(day).first())return "done";
  if(await db.prepare("SELECT slot FROM dispatch_slots WHERE slot=?").bind(slot).first())return "duplicate";
  let expected=await db.prepare("SELECT board AS boTable,post AS wrId FROM auction_dates WHERE trade_date=? ORDER BY checked_at DESC LIMIT 1").bind(day).first();
  let posts=[], unavailable=false;
  if(!expected){
    try{ posts=await official(db,ms); }
    catch(err){unavailable=true;console.warn("Official calendar",err.message);}
    expected=posts.find(e=>e.tradeDate===day);
  }
  // An HTTP 200 can also be a stale page. Cross-check from the runner at :15.
  const crossCheck=active && new Date(ms).getUTCMinutes()===15;
  if(!expected && !unavailable && !late && !crossCheck && !manual)return "waiting";
  try{if(await saveMarket(db,day,slot,expected,ms))return "verified";}
  catch(err){console.warn("Public verification",err.message);}
  if(!env.ACTIONS_DISPATCH_TOKEN){
    console.warn("Dispatch credential not configured. Official calendar only.");
    return "calendar-only";
  }
  const claim=await db.prepare("INSERT OR IGNORE INTO dispatch_slots(slot,status,updated_at) VALUES(?,'pending',?)")
    .bind(slot,iso(ms)).run();
  if(!claim.meta.changes)return "duplicate";
  try{
    await dispatch(env);
    await db.prepare("UPDATE dispatch_slots SET status='sent' WHERE slot=?").bind(slot).run();
    return "sent";
  }catch(e){
    await db.prepare("UPDATE dispatch_slots SET status='failed' WHERE slot=?").bind(slot).run();
    throw e;
  }
}
async function authorized(request,env){
  const expected=env.ANDONG_DATE_INGEST_TOKEN;
  if(!expected)return false;
  const a=new TextEncoder().encode("Bearer "+expected);
  const b=new TextEncoder().encode(request.headers.get("Authorization")||"");
  return a.length===b.length && crypto.subtle.timingSafeEqual(a,b);
}
export default {
  async scheduled(controller,env){
    // A delayed scheduler event must also respect the actual Korean day.
    const now=windowAt(Date.now());
    if(now.closed||now.beforeStart)return;
    const result=await tick(controller.scheduledTime,env);
    console.log("market sync",result);
  },
  async fetch(request,env) {
    const url=new URL(request.url);
    const path=url.pathname;
    if(request.method==="GET" && (path==="/v1/market-index.json" || path==="/v1/latest-price.json"))
      return getMarket(url,env.DB);
    if(path==="/v1/auction-dates" && request.method==="GET"){
      const {results}=await env.DB.prepare(`SELECT board AS boTable,post AS wrId,trade_date AS tradeDate,
        title,checked_at FROM auction_dates ORDER BY trade_date DESC,board DESC,CAST(post AS INTEGER) DESC LIMIT 10000`).all();
      if(!results.length)return reply({error:"not ready"},503);
      const checkedAt=results.reduce((at,e)=>at>e.checked_at?at:e.checked_at,"");
      const entries=results.map(({checked_at,...e})=>e);
      return Response.json({schemaVersion:1,checkedAt,entries},{headers:{"Cache-Control":"public, max-age=60","X-Content-Type-Options":"nosniff"}});
    }
    if(request.method!=="POST" || !await authorized(request,env))return reply({ok:false},403);
    if(["/v1/check-source","/v1/check-now","/v1/dispatch-preview","/v1/sync-market"].includes(path)){
      const now=windowAt(Date.now());
      if(now.closed||now.beforeStart)return reply({ok:true,result:now.closed?"closed":"outside"});
    }
    if(path==="/v1/sync-market")return syncMarket(request,env.DB);
    if(path==="/v1/timer-start" || path==="/v1/timer-status"){
      const timer=env.TIMER.getByName("andong-auction-calendar");
      return reply(path.endsWith("-start")?await timer.start():await timer.status());
    }
    if(path==="/v1/dispatch-preview"){
      try{await dispatch(env,false);return reply({ok:true});}
      catch(e){return reply({ok:false,error:e.message},502);}
    }
    if(path==="/v1/check-now"){
      try{return reply({ok:true,result:await tick(Date.now(),env,true)});}
      catch(e){return reply({ok:false,error:e.message},502);}
    }
    if(path==="/v1/check-source"){
      try{const rows=await official(env.DB,Date.now());return reply({ok:true,count:rows.length,latest:rows[0]});}
      catch(e){return reply({ok:false,error:e.message},502);}
    }
    if(path!=="/v1/official-listings")return reply({ok:false},404);
    let data;
    try{data=JSON.parse(decode(await limited(request,256*1024)));}catch{return reply({ok:false},400);}
    const {entries,checkedAt,schemaVersion}=data||{};
    const at=Date.parse(checkedAt);
    if(schemaVersion!==1 || !Number.isFinite(at) || at>Date.now()+120000 || iso(at)!==checkedAt ||
        !Array.isArray(entries)||!entries.length||entries.length>100 ||
        !entries.every(e=>validEntry(e,dayAt(at))))return reply({ok:false},400);
    await upsert(env.DB,entries,checkedAt);
    return reply({ok:true,accepted:entries.length});
  }
};
