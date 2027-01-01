// Release only the two ES modules of the existing NH Worker. No npm dependencies.
import {buildModules} from "./deploy-modules.mjs";
import {appendFileSync} from "node:fs";
import {isDeepStrictEqual} from "node:util";
import {setTimeout as delay} from "node:timers/promises";

const worker = "andong-nh-market-sync";
const modules = buildModules().map(({name, contents}) => ({
  name, content_type: "application/javascript+module",
  content_base64: Buffer.from(contents).toString("base64")
}));
const versionPath = "/workers/" + worker + "/versions/latest";
const deployments = "/scripts/" + worker + "/deployments";
const ensure = (ok, message) => { if (!ok) throw new Error(message); };

function settings(version) {
  ensure(version.main_module === "timer.mjs" && version.modules?.length === 2 &&
    modules.every(m => version.modules.some(x => x.name === m.name && x.content_base64)),
    "Unexpected module layout. Review the live Worker before deploying.");
  const bindings = Object.fromEntries((version.bindings ?? []).map(b => [b.name, b]));
  ensure(bindings.DB?.type === "d1" && bindings.TIMER?.type === "durable_object_namespace" &&
    bindings.TIMER.class_name === "MarketTimer" &&
    ["ANDONG_DATE_INGEST_TOKEN", "ACTIONS_DISPATCH_TOKEN"].every(k => bindings[k]?.type === "secret_text"),
    "Expected DB, TIMER or Worker secrets missing. No promotion.");
  return {bindings, date: version.compatibility_date, flags: version.compatibility_flags ?? []};
}

function matches(version) {
  return modules.every(m => version.modules.some(x =>
    x.name === m.name && x.content_base64 === m.content_base64));
}

export async function release(env, request = fetch, sleep = delay) {
  const {CLOUDFLARE_API_TOKEN: token, CLOUDFLARE_ACCOUNT_ID: account, GITHUB_SHA: sha} = env;
  ensure(/^[a-f0-9]{32}$/i.test(account ?? "") && token?.trim(),
    "Set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in GitHub Actions secrets.");
  ensure(/^[0-9a-f]{40}$/.test(sha ?? "") && env.GITHUB_REF === "refs/heads/main" &&
    ["true", "false"].includes(env.CHECK_ONLY), "Expected a main branch workflow.");
  const api = async (path, method = "GET", body) => {
    const response = await request("https://api.cloudflare.com/client/v4/accounts/" + account + "/workers" + path, {
      method, redirect: "error", signal: AbortSignal.timeout(25000),
      headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
      body: JSON.stringify(body)
    });
    // Never print the API response, which can contain source or binding values.
    const data = await response.json().catch(() => null);
    const code = Number(data?.errors?.[0]?.code) || "unknown";
    ensure(response.ok && data?.success && data.result,
      "Cloudflare " + method + " " + path + " failed. HTTP " + response.status + ", code " + code);
    return data.result;
  };
  async function active() {
    const history = (await api(deployments)).deployments;
    const current = history?.sort((a,b) => Date.parse(b.created_on) - Date.parse(a.created_on))[0];
    const versions = current?.versions;
    ensure(versions?.length === 1 && versions[0].percentage === 100 && versions[0].version_id,
      "Expected a single live version at 100%. Check Cloudflare Deployments.");
    return versions[0].version_id;
  }
  const latest = () => api(versionPath + "?include=modules");
  const before = await active();
  const live = await latest();
  ensure(live.id === before, "Latest version differs from production. Review pending versions first.");
  const config = settings(live);
  const unchanged = matches(live);
  if (env.CHECK_ONLY === "true") return "Read-only checks passed. Live version " + before +
    (unchanged ? " matches GitHub." : " differs from GitHub. No deployment requested.");
  if (unchanged) return "Already live at 100%: " + before;
  console.log("Previous production version:", before);
  // JSON Merge Patch inherits bindings, secrets and runtime settings. No migrations.
  const annotations = {"workers/message": "Junhyuk/andong-nh-market-data " + sha};
  const staged = await api(versionPath + "?deploy=false", "PATCH", {modules, annotations});
  ensure(staged.id && staged.id !== before, "Cloudflare did not stage a new version.");
  const candidate = await latest();
  ensure(candidate.id === staged.id && matches(candidate) && isDeepStrictEqual(config, settings(candidate)),
    "Unexpected staged version, code or bindings. No promotion.");
  ensure(await active() === before, "Concurrent production change. No promotion.");
  await api(deployments, "POST", {
    strategy: "percentage", versions: [{version_id: staged.id, percentage: 100}], annotations
  });
  for (let attempt = 0; attempt < 5; attempt++) {
    if (attempt) await sleep(2000);
    const id = await active();
    if (id === staged.id) return "Verified live at 100%: " + id + ". Previous: " + before;
    ensure(id === before, "Production changed during verification. Inspect Deployments.");
  }
  throw new Error("Deployment submitted but unconfirmed. Check Cloudflare Deployments before retrying.");
}

if (import.meta.main) {
  try {
    const result = await release(process.env);
    console.log(result);
    if (process.env.GITHUB_STEP_SUMMARY)
      appendFileSync(process.env.GITHUB_STEP_SUMMARY, "### " + worker + "\n\n" + result + "\n");
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
