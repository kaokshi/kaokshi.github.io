"""Synthetic current/previous provider pins. No external API or credentials."""
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from src.editorial_memory import digest
from src.editorial_routerai import UnsafeToTest
from src.editorial_zen_core import CoreBlocked, MODEL_ROLES, settings_canonical
from src.editorial_zen_cloud import CloudCore
from src.editorial_zen_executor import MeteredRouter, Session
from tests.test_editorial_zen_executor import Store

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
import routerai_primary as primary
from intake_client import accept

NOW = 1_800_000_000_000
SNAPSHOT = "editorial-model-settings.json"
FLAGS = {"executionEnabled": False, "publicationAuthorized": False, "rssEnabled": False}


def settings(revision, *, mixed=True, models=None):
    target = models or primary.pinned_target()
    reasoning = {"plan": "off", "draft": "low", "edit": "medium", "visual_plan": "low", "images": "off"}
    providers = {k: "claudy" if k in {"plan", "edit", "visual_plan"} else "routerai"
                 for k in MODEL_ROLES} if mixed else None
    sha = digest(settings_canonical(target, reasoning, providers))
    return {"models": {"revision": revision, "value": target, "hash": sha}, "reasoning": reasoning,
            **({"providers": providers} if mixed else {})}


def owner_entry(wire):
    return {"revision": wire["models"]["revision"], "hash": wire["models"]["hash"],
            "models": wire["models"]["value"], "reasoning": wire["reasoning"],
            **({"providers": wire["providers"]} if "providers" in wire else {})}


class RouterAIPrimaryTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.current = self.effective = settings(7)
        self.store.data[SNAPSHOT] = json.dumps(self.current).encode()
        self.request = {"schema": "zen-core/routerai-primary-v1", "confirm": True,
                        "issuedAt": NOW, "expiresAt": NOW + 60000,
                        "expectedRevision": 7, "expectedHash": self.current["models"]["hash"]}
        self.store.data[primary.REQUEST] = json.dumps(self.request).encode()
        self.store.data["unchanged-order"] = b"synthetic immutable evidence"
        self.catalogue = [{"id": name, "available": True, "priceVerified": True, "priceSource": "routerai:/models"}
                          for name in set(primary.pinned_target().values())]
        self.account = {"privateExecutionConfigured": True, "stopped": False, "productionHold": False,
                        "claudyHold": False, "chatHold": False,
                        "laneHolds": {"science": False, "cinema": False, "legends": False}}
        self.budget = {"unsettledRequest": False, "overrun": False, "rollingOverrun": False}
        self.writes = []
        self.failure = None
        self.catalogue_verified = True
        self.owner = Mock(side_effect=self.control)
        self.balance = self.enterContext(patch.object(primary, "credits", return_value=Decimal(100)))
        self.enterContext(patch.object(primary, "model_readiness", side_effect=self.readiness))
        self.enterContext(patch.object(primary, "exchange", side_effect=self.bridge))
        self.enterContext(patch.object(primary, "read_data", side_effect=lambda _, command, __: {
            "get_status": self.account, "get_budget": {"budget": self.budget}}[command]))

    def readiness(self, store, secret, target):
        return {"requested": self.current, "executorSnapshot": json.loads(store.read(SNAPSHOT)[0]),
                "catalogueVerified": self.catalogue_verified}

    def control(self, path, body):
        if path == primary.MODELS + "/settings":
            self.assertEqual(body, {"action": "set", "confirm": True, "revision": 7,
                                    "models": self.current["models"]["value"], "reasoning": self.current["reasoning"],
                                    "providers": dict.fromkeys(MODEL_ROLES, "routerai")})
            self.writes.append(body)
            self.current = settings(8, mixed=False)
            if self.failure == "timeout":
                raise TimeoutError("ambiguous response")
        else:
            self.assertEqual((path, body), (primary.MODELS, {}))
        return {**FLAGS, "executorSync": "acknowledged", "pendingSync": self.current != self.effective,
                "catalogue": self.catalogue, "requested": owner_entry(self.current),
                "effective": owner_entry(self.effective)}

    def bridge(self, endpoint, secret, payload):
        if payload["action"] == "read":
            wire = self.current if self.failure != "race" else settings(9, mixed=False)
            return {**FLAGS, "schema": "zen-core/settings-v1", "settings": wire}
        self.assertEqual(payload["action"], "ack")
        self.assertEqual(json.loads(self.store.read(SNAPSHOT)[0]), self.current)
        if self.failure == "ack":
            return {"ok": False}
        self.effective = self.current
        return {"ok": True, "acks": payload["report"]}

    def switch(self):
        return primary.apply(self.store, "fixture", "fixture", self.owner, clock=lambda: NOW)

    def test_inspection_is_read_only_even_when_the_balance_cannot_be_confirmed(self):
        before = dict(self.store.data)
        self.balance.side_effect = UnsafeToTest("routerai_http_402")
        view = primary.inspect(self.store, "fixture", "fixture")
        self.assertEqual(view["balanceStatus"], "unknown")
        self.assertEqual(view["providers"]["plan"], "claudy")
        self.owner.assert_not_called()
        self.assertEqual(self.store.data, before)
        with self.assertRaisesRegex(CoreBlocked, "provider_unverified"):
            self.switch()
        self.owner.assert_not_called()

    def test_policy_only_needs_one_binding_and_never_opens_owner_store_or_provider(self):
        for mixed, saved in ((True, True), (False, False), (False, None)):
            policy = settings(7, mixed=mixed)
            config = {"schema": "zen-core/settings-v1", **FLAGS, "settings": policy, "notice": "PRIVATE_NOTE"}
            budget = {"schema": "zen-core/budget-policy-v1", "mainKop": 12345, "reserveKop": 5000,
                      "private": "PRIVATE_NOTE", **({"ownerSaved": saved} if saved is not None else {})}
            with self.subTest(mixed=mixed, saved=saved), patch.dict(
                    os.environ, {"ZEN_CORE_INTAKE_SECRET": "BRIDGE_FIXTURE"}, clear=True), \
                    patch.object(sys, "argv", ["routerai_primary.py", "--policy-only"]), \
                    patch.object(primary, "GitHubStore") as store, patch.object(primary, "owner_request") as owner, \
                    patch.object(primary, "exchange", side_effect=[config, budget]) as read:
                result = primary.main()
                self.assertEqual([call.args for call in read.call_args_list], [
                    (primary.ENDPOINT, "BRIDGE_FIXTURE", {"action": "read"}),
                    (primary.ENDPOINT, "BRIDGE_FIXTURE", {"action": "budget"})])
                self.assertEqual(result["scope"], "requested_policy_only")
                self.assertEqual(result["requestedProviders"], policy.get("providers", dict.fromkeys(MODEL_ROLES, "routerai")))
                self.assertEqual(result["dailyPolicy"], {"mainDailyRub": "123.45", "reserveDailyRub": "50",
                                                        "ownerSaved": saved})
                self.assertEqual(result["balanceStatus"], "not_checked")
                self.assertFalse(any(result[k] for k in ("executorChecked", "catalogueChecked", "chatChecked")))
                for private in ("BRIDGE_FIXTURE", "PRIVATE_NOTE", policy["models"]["hash"]):
                    self.assertNotIn(private, json.dumps(result))
                store.assert_not_called()
                owner.assert_not_called()
                self.balance.assert_not_called()
                primary.model_readiness.assert_not_called()
                primary.read_data.assert_not_called()

    def test_policy_only_rejects_bad_envelopes_limits_and_accidental_writes(self):
        wire = {"schema": "zen-core/settings-v1", **FLAGS, "settings": self.current}
        budget = {"schema": "zen-core/budget-policy-v1", "mainKop": 12345, "reserveKop": 5000}
        for envelope, limit in (({**wire, "rssEnabled": True}, budget), ({**wire, "settings": {}}, budget),
                                (wire, {**budget, "mainKop": True}), (wire, {**budget, "reserveKop": 0})):
            with patch.object(primary, "exchange", side_effect=[envelope, limit]) as read:
                with self.assertRaises(CoreBlocked):
                    primary.inspect_requested("fixture")
                self.assertTrue(all(call.args[-1]["action"] in ("read", "budget") for call in read.call_args_list))
        for args in (["--policy-only", "--apply"], ["--a"], ["--policy"]):
            with patch.object(sys, "argv", ["routerai_primary.py", *args]), patch("sys.stderr"), \
                    patch.object(primary, "GitHubStore") as store, patch.object(primary, "exchange") as read:
                with self.assertRaises(SystemExit) as exc:
                    primary.main()
                self.assertEqual(exc.exception.code, 2)
                store.assert_not_called()
                read.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node.js is optional locally")
    def test_bridge_only_projection_matches_worker_defaults_and_saved_policy_without_writes(self):
        script = """
        import {readFileSync} from "node:fs";
        import {CoreHandler} from "./telegram-control/core.mjs";
        import {initialBudget} from "./telegram-control/budget.mjs";
        import {POLICY_KEY,HISTORY_PREFIX} from "./telegram-control/model-settings.mjs";
        const {policy,saved}=JSON.parse(readFileSync(0,"utf8"));
        globalThis.fetch=async()=>{throw Error("network prohibited")};
        const data=new Map();
        if(policy){
            data.set(POLICY_KEY,policy);
            data.set(HISTORY_PREFIX+String(policy.revision).padStart(12,"0"),policy);
        }
        if(saved)data.set("budget:policy",{...initialBudget(),mainKop:12345,ownerSaved:true,version:3});
        const deny=()=>{throw Error("write prohibited")};
        const storage={get:async k=>data.get(k),put:deny,delete:deny,setAlarm:deny,transaction:async f=>f(storage)};
        const core=new CoreHandler({storage});
        const out=[];
        for(const action of ["read","budget"]){
            const req=new Request("https://core.invalid/core/executor-settings",{method:"POST",body:JSON.stringify({action})});
            const result=await core.fetch(req);
            if(!result.ok)throw Error("read rejected");
            out.push(await result.json());
        }
        console.log(JSON.stringify(out));
        """
        for policy, saved in ((None, False), (owner_entry(self.current), True)):
            run = subprocess.run(["node", "--input-type=module", "-e", script],
                                 input=json.dumps({"policy": policy, "saved": saved}),
                                 text=True, capture_output=True, check=True, timeout=15, cwd=Path(__file__).resolve().parents[1])
            with patch.object(primary, "exchange", side_effect=json.loads(run.stdout)):
                view = primary.inspect_requested("fixture")
            self.assertEqual(view["requestedRevision"], 7 if saved else 0)
            self.assertIs(view["dailyPolicy"]["ownerSaved"], saved)
            self.assertEqual(view["dailyPolicy"]["mainDailyRub"], "123.45" if saved else "300")
            self.assertEqual(view["requestedProviders"]["edit"], "claudy" if saved else "routerai")

    def test_only_the_providers_change_and_an_already_synced_policy_is_not_written(self):
        result = self.switch()
        self.assertEqual(result, {"status": "routerai_confirmed", "revision": 8})
        self.assertEqual(self.effective, settings(8, mixed=False))
        self.assertEqual(self.store.data["unchanged-order"], b"synthetic immutable evidence")
        with self.assertRaisesRegex(CoreBlocked, "policy_changed"):
            self.switch()
        self.request.update(expectedRevision=8, expectedHash=self.effective["models"]["hash"])
        self.store.data[primary.REQUEST] = json.dumps(self.request).encode()
        self.assertEqual(self.switch(), {"status": "already_routerai", "revision": 8})
        self.assertEqual(len(self.writes), 1)

    def test_no_write_on_expiry_stale_revision_or_incompatible_model(self):
        for mutation in ({"expiresAt": NOW}, {"issuedAt": NOW + 1}, {"expiresAt": NOW + 900_001},
                         {"confirm": False}, {"expectedRevision": True}, {"expectedHash": "0" * 64},
                         {"chat": "change"}):
            self.store.data[primary.REQUEST] = json.dumps({**self.request, **mutation}).encode()
            with self.subTest(mutation=mutation), self.assertRaises(CoreBlocked):
                self.switch()
        other = {**primary.pinned_target(), "draft": "qwen/qwen3.6-plus"}
        self.current = self.effective = settings(7, models=other)
        self.store.data[SNAPSHOT] = json.dumps(self.current).encode()
        self.store.data[primary.REQUEST] = json.dumps({**self.request,
                                                      "expectedHash": self.current["models"]["hash"]}).encode()
        with self.assertRaisesRegex(CoreBlocked, "policy_changed"):
            self.switch()
        self.owner.assert_not_called()

    def test_no_write_without_prices_balance_idle_lanes_and_synchronized_snapshots(self):
        for obj, key, value in ((self.account, "claudyHold", True), (self.account, "chatHold", True),
                                (self.account["laneHolds"], "cinema", True), (self.account, "stopped", True),
                                (self.budget, "unsettledRequest", True), (self.budget, "rollingOverrun", True),
                                (self.catalogue[0], "priceVerified", False), (self.catalogue[0], "available", False),
                                (self.store.data, SNAPSHOT, json.dumps(settings(6)).encode())):
            with self.subTest(key=key), patch.dict(obj, {key: value}), self.assertRaises(CoreBlocked):
                self.switch()
        self.catalogue_verified = False
        with self.assertRaisesRegex(CoreBlocked, "provider_unverified"):
            self.switch()
        self.catalogue_verified = True
        self.balance.return_value = Decimal(0)
        with self.assertRaisesRegex(CoreBlocked, "provider_unverified"):
            self.switch()
        self.assertEqual(self.writes, [])

    def test_uncertain_reply_concurrent_owner_change_or_failed_ack_never_reissues_set(self):
        for failure in ("timeout", "race", "ack"):
            with self.subTest(failure=failure):
                self.current = self.effective = settings(7)
                self.store.data[SNAPSHOT] = json.dumps(self.current).encode()
                self.failure = failure
                self.writes.clear()
                with self.assertRaisesRegex(CoreBlocked, "reconciliation_required"):
                    self.switch()
                with self.assertRaisesRegex(CoreBlocked, "policy_changed"):
                    self.switch()
                self.assertEqual(len(self.writes), 1)
                self.assertEqual(json.loads(self.store.read(SNAPSHOT)[0])["models"]["revision"],
                                 8 if failure == "ack" else 7)

    @unittest.skipUnless(shutil.which("node"), "Node required for the Worker contract")
    def test_real_worker_accepts_the_exact_payload_and_resolves_both_order_revisions(self):
        old = self.current
        self.switch()
        script = """
        import {readFileSync} from "node:fs";
        import {readModels, writeModels, POLICY_KEY, HISTORY_PREFIX, acknowledgeExecutor,
                defaultCatalogue} from "./telegram-control/model-settings.mjs";
        import {saveJob} from "./telegram-control/production.mjs";
        import {settingsForPinIn} from "./telegram-control/settings-sync.mjs";
        const {old,payload}=JSON.parse(readFileSync(0,"utf8"));
        const data = new Map([[POLICY_KEY,old],[HISTORY_PREFIX+String(old.revision).padStart(12,"0"),old]]);
        const store={get:async k=>data.get(k),put:async(k,v)=>data.set(k,v),transaction:async f=>f(store)};
        const catalogue=defaultCatalogue().map(m=>({...m,available:true,priceVerified:true,
                                                    priceSource:"routerai:/models"}));
        const first=await acknowledgeExecutor(store,{revision:old.revision,hash:old.hash});
        if(!first.ok)throw Error("initial ack failed");
        const plan={items:[{channel:"cinema",count:1}],day:null,instructions:""};
        await saveJob(store,"old",plan,1);
        const result=await writeModels(store,payload,2,catalogue);
        if(result.status!==200||!result.body.pendingSync)throw Error("request rejected");
        const {revision,hash}=result.body.requested;
        if(!(await acknowledgeExecutor(store,{revision,hash})).ok)throw Error("new ack failed");
        const after=await readModels(store,catalogue);
        const previous=await saveJob(store,"old",plan,3),fresh=await saveJob(store,"new",plan,4);
        console.log(JSON.stringify({after,previous:await settingsForPinIn(store,previous.settingsPin),
                                   fresh:await settingsForPinIn(store,fresh.settingsPin)}));
        """
        run = subprocess.run(["node", "--input-type=module", "-e", script],
                             input=json.dumps({"old": owner_entry(old), "payload": self.writes[0]}),
                             text=True, capture_output=True, check=True, timeout=15, cwd=Path(__file__).resolve().parents[1])
        result = json.loads(run.stdout)
        self.assertEqual(result["previous"], old)
        self.assertEqual(result["fresh"], self.effective)
        self.assertTrue(primary.owner_matches(result["after"], primary.inspect(self.store, "fixture", "fixture"),
                                              confirmed=True))
        self.assertEqual(result["after"]["effectiveTransport"], "routerai")

    def test_new_order_uses_routerai_old_one_keeps_claudy_and_refusal_never_falls_back(self):
        from tests.test_editorial_claudy_executor import FakeClaudy, T0, counter

        cloud = CloudCore(self.store)

        def intake(name, wire, enforce=True):
            envelope = {**FLAGS, "schema": "zen-core/intake-v1", "mode": "intents_only",
                        "intent": {"id": name, "mode": "autonomous", "releaseAt": None, "plan": {
                            "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": ""}},
                        "editorialSettings": wire}
            cloud.access(lambda c: accept(c, envelope, name, enforce_future_models=enforce), change=True)

        old = self.current
        intake("old", old, enforce=False)
        self.switch()
        intake("old", old)
        with self.assertRaisesRegex(CoreBlocked, "new_order_model_policy_pending"):
            intake("new", old)
        intake("new", self.effective)
        requests = []

        def transport(path, token, *args, **kwargs):
            if path == "/models":
                return {"data": [{"id": model, "pricing_units": {"prompt": "token", "completion": "token"},
                                  "pricing": {"prompt": "0.001", "completion": "0.001"}}
                                 for model in set(primary.pinned_target().values())]}
            requests.append(path)
            raise UnsafeToTest("routerai_http_402")

        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100.05", T0 + 9000)])

        def router(name):
            session = Session(cloud, name + "/cinema/1", account=lambda *args, **kwargs: None)
            return MeteredRouter(session, "fixture", transport=transport, balance=lambda _: 100,
                                 use_seedream=False, claudy=claudy)

        self.assertEqual(router("old").chat("cinema", "plan", "brain", "fixture", 1000), "synthetic")
        self.assertEqual(router("old").chat("cinema", "plan", "brain", "fixture", 1000), "synthetic")
        fresh = router("new")
        self.assertEqual(fresh.providers, {})
        with self.assertRaisesRegex(UnsafeToTest, "routerai_http_402"):
            fresh.chat("cinema", "plan", "brain", "fixture", 1000)
        self.assertEqual(requests, ["/chat/completions"])
        self.assertEqual(claudy.sends, 1)
        self.assertTrue(cloud.access(lambda c: c.snapshot())["budget"]["unsettledRequest"])
