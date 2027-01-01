import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {release} from "./deploy.mjs";

function fixture() {
  const env = {
    CLOUDFLARE_ACCOUNT_ID: "a".repeat(32), CLOUDFLARE_API_TOKEN: "fake-token",
    GITHUB_REF: "refs/heads/main", GITHUB_SHA: "b".repeat(40), CHECK_ONLY: "false"
  };
  const modules = ["timer.mjs", "worker.mjs"].map(name => ({
    name, content_type: "application/javascript+module",
    content_base64: readFileSync(new URL(name, import.meta.url)).toString("base64")
  }));
  const state = {
    live: "previous", calls: [], modules,
    latest: {
      id: "previous", main_module: "timer.mjs", compatibility_date: "2026-08-06",
      modules: modules.map(m => ({...m, content_base64: "b2xk"})),
      bindings: [
        {name: "DB", type: "d1", id: "auction"},
        {name: "TIMER", type: "durable_object_namespace", class_name: "MarketTimer"},
        {name: "ANDONG_DATE_INGEST_TOKEN", type: "secret_text"},
        {name: "ACTIONS_DISPATCH_TOKEN", type: "secret_text"}
      ]
    }
  };
  const ok = result => Response.json({success: true, result});
  const api = async (url, options) => {
    const root = "https://api.cloudflare.com/client/v4/accounts/" + env.CLOUDFLARE_ACCOUNT_ID + "/workers/";
    assert.ok(url.startsWith(root));
    assert.equal(options.headers.Authorization, "Bearer fake-token");
    assert.equal(options.redirect, "error");
    state.calls.push(options.method);
    if (state.denied) return Response.json({success:false, errors:[{code: 42, message: "fake-token"}]}, {status:403});
    const route = options.method + " " + url.slice(root.length);
    if (route === "GET workers/andong-nh-market-sync/versions/latest?include=modules") return ok(state.latest);
    if (route === "GET scripts/andong-nh-market-sync/deployments") {
      return ok({deployments:[
        {created_on:"2026-12-01T00:00:00Z", versions:[{version_id:"older",percentage:100}]},
        {created_on:"2027-01-01T00:00:00Z", versions:[{version_id:state.live, percentage:state.split ? 60 : 100}]}
      ]});
    }
    const body = JSON.parse(options.body);
    if (route === "PATCH workers/andong-nh-market-sync/versions/latest?deploy=false") {
      assert.deepEqual(Object.keys(body).sort(), ["annotations", "modules"]);
      assert.deepEqual(body.modules, modules);
      state.latest = {...state.latest, ...body, id:"next"};
      state.onStage?.(state);
      return ok({id:"next"});
    }
    assert.equal(route, "POST scripts/andong-nh-market-sync/deployments");
    assert.equal(body.strategy,"percentage");
    assert.deepEqual(body.versions, [{version_id:"next",percentage:100}]);
    if (!state.stuck) state.live = "next";
    return ok({id:"deployment"});
  };
  return Object.assign(state, {env, run: () => release(env, api, async () => {})});
}

test("stage and promote once, then verify and skip identical code", async () => {
  const f = fixture();
  assert.match(await f.run(), /Verified live/);
  assert.deepEqual(f.calls, ["GET","GET","PATCH","GET","GET","POST","GET"]);
  f.calls.length = 0;
  assert.match(await f.run(), /Already live/);
  assert.deepEqual(f.calls, ["GET","GET"]);
});
test("manual check never writes", async () => {
  const f = fixture();
  f.env.CHECK_ONLY = "true";
  assert.match(await f.run(), /Read-only/);
  assert.deepEqual(f.calls, ["GET","GET"]);
});
test("reject missing credentials, bad account and non-main ref before any requests", async () => {
  for (const key of ["CLOUDFLARE_ACCOUNT_ID","CLOUDFLARE_API_TOKEN","GITHUB_REF","CHECK_ONLY"]) {
    const f = fixture();
    f.env[key] = "";
    await assert.rejects(f.run());
    assert.equal(f.calls.length, 0);
  }
});
test("unexpected production state prevents upload", async () => {
  for (const change of [f => f.latest.bindings.pop(), f => f.split = true,
      f => f.latest.id = "draft", f => f.latest.modules.push({name:"unexpected"})]) {
    const f = fixture();
    change(f);
    await assert.rejects(f.run());
    assert.ok(f.calls.every(x => x === "GET"));
  }
});
test("changed DB, code, runtime or competing deployment prevents promotion", async () => {
  for (const change of [f => f.latest.bindings[0].id = "other", f => f.latest.modules[0].content_base64 = "eA==",
      f => f.latest.compatibility_date = "2025-01-01", f => f.live = "other"]) {
    const f = fixture();
    f.onStage = change;
    await assert.rejects(f.run(), /No promotion/);
    assert.ok(f.calls.includes("PATCH") && !f.calls.includes("POST"));
  }
});
test("suppress raw API errors", async () => {
  const f = fixture();
  f.denied = true;
  await assert.rejects(f.run(), e => e.message.includes("403") && !e.message.includes("fake-token"));
});
test("do not report success if deployment is unconfirmed", async () => {
  const f = fixture();
  f.stuck = true;
  await assert.rejects(f.run(), /unconfirmed/);
  assert.equal(f.calls.filter(x => x === "POST").length, 1);
});
