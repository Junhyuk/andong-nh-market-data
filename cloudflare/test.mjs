import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {buildModules} from "./deploy-modules.mjs";
import {Miniflare} from "miniflare";
import {createHash} from "node:crypto";
import {parseTitle, validBoard, tick as runTick} from "./worker.mjs";
import calendar from "../auction-closures.json" with {type:"json"};

// Keep historical reopening assertions independent of newly confirmed notices.
const fixtureCalendar={market:"adnacf.co.kr",notices:[{dates:["2027-01-01","2027-01-02","2027-01-03"]}]};
const compiled = input => import("data:text/javascript;base64,"+
  Buffer.from(buildModules(input)[1].contents).toString("base64"));
const {windowAt,nextCheck}=await compiled(fixtureCalendar);

const local = (day,time) => Date.parse(day + "T" + time + ":00+09:00");
test("KST window crosses UTC midnight and includes late retries", () => {
  for (const t of ["09:30","11:05","17:50","18:30","20:30"])
    assert.equal(windowAt(local("2026-12-28",t)).active,true);
  for (const t of ["08:40","09:25","09:29","17:55","20:35"])
    assert.equal(windowAt(local("2026-12-28",t)).active,false);
  assert.equal(windowAt(local("2026-12-27","11:05")).active,false);
  assert.equal(windowAt(local("2026-12-26","09:30")).day,"2026-12-26");
  assert.equal(windowAt(local("2027-01-01","09:30")).day,"2027-01-01");
});
test("closed KST days skip all slots, including stale alarms, failures and check-now",async ()=>{
  const packaged=await compiled(calendar);
  for(const d of [...calendar.notices.flatMap(n=>n.dates),"2027-01-10","2028-01-02"]){
    const start=local(d,"00:00");
    for(let slot=0;slot<288;slot++){
      const ms=start+slot*300000;
      const {active,late}=packaged.windowAt(ms);
      assert.equal(active||late,false);
      // No bindings provided. Any D1/HTTP/dispatch work would fail here.
      assert.equal(await runTick(ms,{}),"closed");
    }
    assert.equal(await runTick(start,{},true),"closed");
  }
  assert.equal(nextCheck(local("2027-01-01","09:30")),local("2027-01-04","09:30"));
  assert.equal(windowAt(local("2027-01-04","09:30")).active,true);
  assert.equal(windowAt(local("2026-12-26","20:30")).late,true);
});
test("closed alarms do not request the origin or GitHub and preserve the D1 snapshot",async t=>{
  const {mf,calls,db,state,tick}=await fixture(t);
  state.latest=true;
  await tick("11:10");
  const before=await (await mf.dispatchFetch("https://local/v1/market-index.json")).text();
  calls.length=0;
  state.denied=true;
  for(const d of ["2027-01-01","2027-01-02","2027-01-03","2027-01-10"])
    for(const tm of ["09:30","12:15","18:30","20:30"])await tick(tm,d);
  assert.deepEqual(calls,[]);
  assert.equal((await db.prepare("SELECT count(*) n FROM dispatch_slots").first()).n,0);
  assert.equal(await (await mf.dispatchFetch("https://local/v1/market-index.json")).text(),before);
  await tick("09:30","2027-01-04");
  assert.ok(calls.some(c=>c.startsWith("api.github.com")));
});
test("09:30 KST is the first slot after an old alarm, including manual probes",async t=>{
  const first=local(day,"09:30");
  assert.equal(nextCheck(local(day,"08:40")),first);
  assert.equal(nextCheck(first-1),first);
  assert.equal(nextCheck(first),first+300000);
  assert.equal(await runTick(first-1,{},true),"outside");
  const {mf,tick,calls}=await fixture(t,true,first-1);
  await tick("08:40");
  await tick("17:50","2026-12-23");
  for(const route of ["check-now","check-source","dispatch-preview","sync-market"]){
    const r=await mf.dispatchFetch("https://local/v1/"+route,
      {method:"POST",headers:{Authorization:"Bearer test-ingest"}});
    assert.deepEqual(await r.json(),{ok:true,result:"outside"});
  }
  assert.deepEqual(calls,[]);
  const open=await fixture(t,true,first);
  await open.tick("09:30");
  assert.ok(open.calls.some(c=>c.startsWith("adnacf.co.kr")));
});
test("official titles and board IDs", () => {
  assert.equal(parseTitle("2026년 12월 24일(목) 공판장 시세표"),"2026-12-24");
  assert.equal(parseTitle("2026년 02월 29일(일) 공판장 시세표"),"");
  assert.equal(validBoard("price_2027"),true);
  assert.equal(validBoard("price2025&other=1"),false);
});
const day="2026-12-24";
const row={boTable:"price2025",wrId:"628",tradeDate:day,title:"2026년 12월 24일(목) 공판장 시세표"};
async function fixture(t,dispatchEnabled=true,clock=local(day,"17:30"),calendar=fixtureCalendar){
  // Only the test runtime controls wall time. Scheduled timestamps are supplied independently.
  const modules=buildModules(calendar).map(({name,contents})=>({
    type:"ESModule", path:name, contents:name==="worker.mjs" && clock!==null
      ? "class Date extends globalThis.Date {static now(){return "+clock+";}}\n"+contents
      : contents
  }));
  const calls=[];
  const state={latest:false,denied:false,stale:false};
  const mf=new Miniflare({workers:[{name:"sync",modules,durableObjects:{TIMER:{className:"MarketTimer",useSQLite:true}},compatibilityDate:"2026-08-06",
    d1Databases:["DB"],bindings:{ANDONG_DATE_INGEST_TOKEN:"test-ingest",ACTIONS_DISPATCH_TOKEN:dispatchEnabled?"test-credential":""},
    outboundService:async request=>{
      const url=new URL(request.url); calls.push(url.hostname+url.pathname);
      if(url.hostname==="api.github.com"){
        assert.equal(request.headers.get("Authorization"),"Bearer test-credential");
        assert.deepEqual(await request.json(),{ref:"main",inputs:{probe:true,publish:!state.preview}});
        return new Response(null,{status:204});
      }
      if(url.hostname==="adnacf.co.kr"){
        if(state.denied)return new Response(null,{status:403});
        if(url.pathname==="/web/")return new Response('<a href="/web/bbs/board.php?bo_table=price2025">시세동향</a>');
        const cur=state.stale?{...row,wrId:"627",title:"2026년 12월 23일(수) 공판장 시세표"}:row;
        return new Response('<div class="board-list"><table><tbody><tr><td class="td-subject"><a href="/web/bbs/board.php?bo_table=price2025&amp;wr_id='+cur.wrId+'">'+cur.title+'</a></td></tr></tbody></table></div>');
      }
      assert.equal(url.hostname,"raw.githubusercontent.com");
      const price=state.price=JSON.stringify({schemaVersion:1,boTable:row.boTable,wrId:row.wrId,tradeDate:day,rows:[["","미안마","특2","", "20","39","225,500","131,000","218,231"]]});
      const sha256=state.sha256=createHash("sha256").update(price).digest("hex");
      if(url.pathname.endsWith("628.json")) return new Response(state.bad ? "bad" : price);
      state.index=JSON.stringify({schemaVersion:1,checkedAt:state.checkedAt||"2026-12-24T02:07:00Z",
        entries:state.latest?[{boTable:row.boTable,wrId:row.wrId,tradeDate:day,verifiedAt:"2026-12-24T02:07:00Z",sha256}]:[]});
      return new Response(state.index);
    }}]});
  t.after(()=>mf.dispose());
  const db=await mf.getD1Database("DB");
  for (const sql of readFileSync("schema.sql","utf8").split(";").filter(v=>v.trim()))await db.prepare(sql).run();
  const worker=await mf.getWorker();
  const tick=async(time,d=day)=>worker.scheduled({scheduledTime:local(d,time),cron:"*/5 * * * *"});
  return {mf,db,calls,state,tick};
}
test("official parsed dates, one dispatch per slot, verified success stops further requests",async t=>{
  const {mf,db,calls,state,tick}=await fixture(t);
  await tick("11:05");await tick("11:05");
  assert.equal(calls.filter(c=>c.startsWith("api.github")).length,1);
  const api=await mf.dispatchFetch("https://local/v1/auction-dates");
  assert.equal(api.status,200);
  assert.deepEqual((await api.json()).entries,[row]);
  state.latest=true;await tick("11:10");
  assert.equal((await db.prepare("SELECT count(*) n FROM completed").first()).n,1);
  const count=calls.length;
  await tick("11:15");await tick("18:30");
  assert.equal(calls.length,count);
  state.latest=false;await tick("11:05","2026-12-28");assert.ok(calls.length>count);
});
test("denied source still checks on runner and invalid file cannot mark complete",async t=>{
  const {db,calls,state,tick}=await fixture(t);
  state.denied=true;state.latest=true;state.bad=true;
  await tick("11:15");
  assert.ok(calls.some(c=>c.startsWith("api.github")));
  assert.equal((await db.prepare("SELECT count(*) n FROM completed").first()).n,0);
});
test("yesterday's listing alone cannot complete and does not cause a full run",async t=>{
  const {calls,state,tick}=await fixture(t);
  state.stale=true;await tick("09:30");
  assert.ok(calls.some(c=>c.startsWith("adnacf.co.kr")));
  assert.ok(!calls.some(c=>c.startsWith("api.github")));
});
test("archive intake requires authentication and validates dates atomically",async t=>{
  const {mf}=await fixture(t);
  const ingest=(entries,token)=>mf.dispatchFetch("https://local/v1/official-listings",{method:"POST",
    headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},
    body:JSON.stringify({schemaVersion:1,checkedAt:"2026-12-24T02:12:00Z",entries})});
  assert.equal((await ingest([row],"wrong")).status,403);
  assert.equal((await ingest([row,{...row,tradeDate:"2030-02-01"}],"test-ingest")).status,400);
  assert.equal((await ingest([row],"test-ingest")).status,200);
  assert.equal((await ingest([row],"test-ingest")).status,200);
  const resp=await mf.dispatchFetch("https://local/v1/auction-dates");assert.deepEqual((await resp.json()).entries,[row]);
});
test("stale HTTP 200 is independently checked at :15 and runner evidence survives stale origin",async t=>{
  const {calls,state,tick,mf,db}=await fixture(t);
  state.stale=true;
  await tick("12:15");
  assert.equal(calls.filter(c=>c.startsWith("api.github")).length,1);
  const response=await mf.dispatchFetch("https://local/v1/official-listings",{method:"POST",
    headers:{Authorization:"Bearer test-ingest","Content-Type":"application/json"},
    body:JSON.stringify({schemaVersion:1,checkedAt:"2026-12-24T03:16:00Z",entries:[row]})});
  assert.equal(response.status,200);
  state.latest=true;
  calls.length=0;
  await tick("12:20");
  assert.equal((await db.prepare("SELECT post FROM completed").first()).post,"628");
  assert.ok(calls.every(h=>h.startsWith("raw.githubusercontent.com")));
});
test("authenticated smoke requests a read-only workflow and cannot publish",async t=>{
  const {calls,mf,state}=await fixture(t);
  state.preview=true;
  const url="https://local/v1/dispatch-preview";
  assert.equal((await mf.dispatchFetch(url,{method:"POST"})).status,403);
  assert.equal((await mf.dispatchFetch(url,{method:"POST",headers:{Authorization:"Bearer test-ingest"}})).status,200);
  assert.equal(calls.filter(h=>h.startsWith("api.github.com")).length,1);
});

test("calendar remains usable before dispatch activation, without claiming a slot",async t=>{
  const {db,calls,tick,mf}=await fixture(t,false);
  await tick("11:10");
  assert.equal((await db.prepare("SELECT count(*) n FROM dispatch_slots").first()).n,0);
  assert.ok(!calls.some(h=>h.startsWith("api.github")));
  const res=await mf.dispatchFetch("https://local/v1/auction-dates");
  assert.deepEqual((await res.json()).entries,[row]);
});

test("next alarm skips entire closures and stops on a complete KST day",()=>{
  assert.equal(nextCheck(local(day,"09:29")),local(day,"09:30"));
  assert.equal(nextCheck(local(day,"11:04")),local(day,"11:05"));
  assert.equal(nextCheck(local(day,"11:05")),local(day,"11:10"));
  assert.equal(nextCheck(local(day,"17:50")),local(day,"18:30"));
  assert.equal(nextCheck(local(day,"09:05"),true),local("2026-12-25","09:30"));
  assert.equal(nextCheck(local("2026-12-26","10:25"),true),local("2026-12-28","09:30"));
  assert.equal(nextCheck(local("2026-12-27","20:30")),local("2026-12-28","09:30"));
  assert.equal(nextCheck(local("2026-12-31","20:30")),local("2027-01-04","09:30"));
});
test("dedicated timer can be armed only by an operator, and a second start cannot reset it",async t=>{
  const {mf}=await fixture(t);
  const url="https://local/v1/timer-start";
  assert.equal((await mf.dispatchFetch(url,{method:"POST"})).status,403);
  const post=async path=>(await mf.dispatchFetch(path,{method:"POST",headers:{Authorization:"Bearer test-ingest"}})).json();
  const first=await post(url);
  assert.ok(first.next>0);
  assert.equal((await post(url)).next,first.next);
  assert.equal((await post("https://local/v1/timer-status")).next,first.next);
});

const latestIndex="https://local/v1/market-index.json";
const latestPrice="https://local/v1/latest-price.json?sha256=";
test("Android reads the exact public index and hash-pinned price, without upstream calls",async t=>{
  const {calls,mf,state,tick}=await fixture(t);
  assert.equal((await mf.dispatchFetch(latestIndex)).status,503);
  state.latest=true;
  await tick("11:10");
  calls.length=0;
  assert.equal(await (await mf.dispatchFetch(latestIndex)).text(),state.index);
  assert.equal(await (await mf.dispatchFetch(latestPrice+state.sha256)).text(),state.price);
  assert.equal((await mf.dispatchFetch(latestPrice+"0".repeat(64))).status,404);
  assert.equal((await mf.dispatchFetch(latestPrice+"x")).status,400);
  assert.equal(calls.length,0);
});
test("publisher sync requires a calendar match, valid tokens and both checksums",async t=>{
  const {mf,state,tick,db,calls}=await fixture(t);
  state.latest=true;
  state.bad=true;
  await tick("11:10");
  assert.equal((await mf.dispatchFetch(latestIndex)).status,503);
  const payload={boTable:row.boTable,wrId:row.wrId,tradeDate:day,sha256:state.sha256,
    indexSha256:createHash("sha256").update(state.index).digest("hex")};
  const post=(data,token="test-ingest")=>mf.dispatchFetch("https://local/v1/sync-market",{method:"POST",
    headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(data)});
  assert.equal((await post(payload,"bad")).status,403);
  assert.equal((await post({...payload,wrId:"629"})).status,409);
  assert.equal((await post(payload)).status,409);
  state.bad=false;
  assert.equal((await post({...payload,indexSha256:"0".repeat(64)})).status,409);
  assert.equal((await post({...payload,sha256:"0".repeat(64)})).status,409);
  assert.equal((await db.prepare("SELECT count(*) n FROM completed").first()).n,0);
  assert.deepEqual(await (await post(payload)).json(),{ok:true});
  const saved=state.index;
  calls.length=0;
  await tick("12:15");
  assert.equal(calls.length,0);
  state.bad=true;
  assert.equal((await post(payload)).status,409);
  assert.equal(await (await mf.dispatchFetch(latestIndex)).text(),saved);
  assert.equal(await (await mf.dispatchFetch(latestPrice+payload.sha256)).text(),state.price);
});
test("a late older publication cannot overwrite the newer pair or its completion marker",async t=>{
  const {mf,db,state,tick}=await fixture(t);
  state.latest=true;
  await tick("11:05");
  const old=state.index;
  const post=async index=>mf.dispatchFetch("https://local/v1/sync-market",{method:"POST",
    headers:{Authorization:"Bearer test-ingest","Content-Type":"application/json"},
    body:JSON.stringify({...JSON.parse(index).entries[0],indexSha256:createHash("sha256").update(index).digest("hex")})});
  state.checkedAt="2026-12-24T02:10:00Z";
  const newer=JSON.stringify({...JSON.parse(old),checkedAt:state.checkedAt});
  assert.equal((await post(newer)).status,200);
  state.checkedAt=null;
  assert.equal((await post(old)).status,409);
  assert.equal(await (await mf.dispatchFetch(latestIndex)).text(),newer);
  assert.equal((await db.prepare("SELECT count(*) n FROM completed").first()).n,1);
});

test("all Sundays skip every slot, including KST day boundaries",async ()=>{
  let slots=0;
  for(let start=local("2027-01-03","00:00");start<local("2028-01-01","00:00");start+=7*86400000){
    for(let i=0;i<288;i++){
      assert.equal(await runTick(start+i*300000,{},true),"closed");
      slots++;
    }
  }
  assert.equal(slots,52*288);
});
test("delayed Saturday event and operator paths cannot fetch on Sunday",async t=>{
  const {calls,mf,tick}=await fixture(t,true,local("2027-01-10","00:00"));
  await tick("18:30","2026-12-26");
  for(const route of ["check-now","check-source","dispatch-preview","sync-market"]){
    const response=await mf.dispatchFetch("https://local/v1/"+route,{
      method:"POST", headers:{Authorization:"Bearer test-ingest"}
    });
    assert.deepEqual(await response.json(),{ok:true,result:"closed"});
  }
  assert.deepEqual(calls,[]);
});
test("an added or corrected notice affects the packaged Worker without runtime calendar requests", async t=>{
  const calendar={market:"adnacf.co.kr",notices:[{dates:[day],source:"https://adnacf.co.kr/web/notice.jpg"}]};
  const closed=await fixture(t,true,local(day,"11:05"),calendar);
  await closed.tick("11:05");
  assert.deepEqual(closed.calls,[]);
  calendar.notices=[];
  const open=await fixture(t,true,local(day,"11:05"),calendar);
  await open.tick("11:05");
  assert.ok(open.calls.some(c=>c.startsWith("adnacf.co.kr/")));
  assert.throws(()=>buildModules({...calendar,market:"andongff.com"}));
  assert.throws(()=>buildModules({...calendar,notices:[{dates:["2027-02-29"]}]}));
});
