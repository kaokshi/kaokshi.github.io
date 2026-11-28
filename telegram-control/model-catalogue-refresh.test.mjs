// On-demand RouterAI tariff refresh for model settings. Synthetic fixtures, no network.
import {test} from "node:test";
import assert from "node:assert/strict";
import {refreshCatalogue, verifiedCatalogue} from "./model-prices.mjs";
import {defaultCatalogue} from "./model-settings.mjs";

const ids = defaultCatalogue().map(m => m.id);
function store(initial) {
 const data = new Map(initial ? [["models:verified-catalogue", initial]] : []);
 const s = {get: async k => structuredClone(data.get(k)), transaction: async fn => fn({get: s.get, put: async (k, v) => data.set(k, structuredClone(v))}), data};
 return s;
}
const row = id => ({id, pricing: {prompt: "0.0003", completion: "0.0015"}, pricing_units: {prompt: "token", completion: "token"}});
const now = 1_800_000_000_000;

test("a stale snapshot is refreshed from RouterAI /models and makes prices verifiable", async () => {
 const s = store({source: "routerai:/models", observedAt: now - 3_600_000, data: []});
 const calls = [];
 const fetcher = async (url, init) => { calls.push({url, auth: init.headers.Authorization}); return Response.json({data: [...ids.map(row), row("unknown/model")]}); };
 assert.equal(await refreshCatalogue(s, {ROUTERAI_API_KEY: "fixture"}, ids, now, fetcher), "refreshed");
 assert.equal(calls.length, 1);
 assert.equal(calls[0].url, "https://routerai.ru/api/v1/models");
 assert.equal(calls[0].auth, "Bearer fixture");
 const snap = s.data.get("models:verified-catalogue");
 assert.equal(snap.observedAt, now);
 assert.ok(!snap.data.some(r => r.id === "unknown/model"), "only catalogue models are kept");
 const text = verifiedCatalogue(defaultCatalogue(), snap, now).filter(m => m.capability !== "image");
 assert.ok(text.length && text.every(m => m.priceVerified), "text models become selectable");
});

test("a fresh snapshot is not refetched; failures keep the old snapshot", async () => {
 const fresh = store({source: "routerai:/models", observedAt: now - 60_000, data: [row(ids[0])]});
 assert.equal(await refreshCatalogue(fresh, {ROUTERAI_API_KEY: "fixture"}, ids, now, async () => { throw Error("must not fetch"); }), "fresh");
 const old = {source: "routerai:/models", observedAt: now - 3_600_000, data: [row(ids[0])]};
 const failing = store(old);
 assert.equal(await refreshCatalogue(failing, {ROUTERAI_API_KEY: "fixture"}, ids, now, async () => new Response("no", {status: 503})), "unavailable");
 assert.deepEqual(failing.data.get("models:verified-catalogue"), old);
 assert.equal(await refreshCatalogue(store(), {}, ids, now, async () => { throw Error("no key, no call"); }), "unavailable");
});
