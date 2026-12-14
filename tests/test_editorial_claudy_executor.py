"""Offline tests for the Claudy executor route. Synthetic fixtures only: no network,
no credentials, no paid requests and no article content."""
import base64
import hashlib
import json
import unittest
from datetime import datetime, timezone

from src.editorial_claudy import (CLAUDY_PATH, ClaudyClient, ClaudyUnconfirmed, configured_claudy, counter_from_me,
                                  counter_settlement, editorial_request)
from src.editorial_memory import digest
from src.editorial_routerai_two_articles import json_bytes, money
from src.editorial_zen_cloud import CloudCore
from src.editorial_zen_core import MODEL_ROLES, CoreBlocked, settings_canonical, validate_editorial_settings
from src.editorial_zen_executor import MODELS, MeteredRouter, Session
from tests.test_editorial_zen_executor import Store

SONNET = "anthropic/claude-sonnet-5.5"
MODELS_PINNED = {"plan": SONNET, "draft": SONNET, "edit": "deepseek/deepseek-v4-pro-0813",
                 "visual_plan": SONNET, "images": "bytedance-seed/seedream-5-0-flash"}
REASONING = {"plan": "off", "draft": "low", "edit": "low", "visual_plan": "low", "images": "off"}
ROUTES = {"plan": "claudy", "draft": "claudy", "edit": "routerai", "visual_plan": "claudy", "images": "routerai"}
# Shared with telegram-control/model-settings.test.mjs (hash parity between JS and Python).
PROVIDER_HASH = "ca5d5f358e7bae2ef9b08375149936b404159999f38cb9fe9a512567ed106511"
# Fingerprint of a legacy RouterAI checkpoint, computed with the formula every paid
# checkpoint has used since the start: digest(json_bytes({"path": path, "body": body})).
LEGACY_BODY = {"model": "qwen/qwen3.6-plus", "prompt": "fixture"}
LEGACY_FINGERPRINT = "439d51b9b8cddd02b6f61ccb3d121ef306b83188a65d1caf1802a59b20da397b"
T0 = int(datetime(2026, 11, 29, 12, tzinfo=timezone.utc).timestamp() * 1000)


def settings(providers=ROUTES, models=MODELS_PINNED, reasoning=REASONING, revision=3):
    sha = hashlib.sha256(settings_canonical(models, reasoning, providers).encode()).hexdigest()
    envelope = {"models": {"revision": revision, "hash": sha, "value": dict(models)}, "reasoning": dict(reasoning)}
    if providers is not None:
        envelope["providers"] = dict(providers)
    return envelope


def counter(spent, at, *, limit="4500", left=None, balance="900"):
    left = str(max(0, float(limit) - float(spent))) if left is None else left
    return counter_from_me({"key": {"monthly_limit": limit, "spent_this_month": spent, "left": left},
                            "balance_rub": balance}, at)


class FakeClaudy:
    """Synthetic Claudy: scripted counter reads and replies; counts every send."""
    def __init__(self, counters, reply=None, status=200, unconfirmed=False):
        self.counters, self.sends, self.bodies = list(counters), 0, []
        self.reply = reply if reply is not None else {
            "id": "msg_fixture", "model": "claude-sonnet-5-5", "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "synthetic"}], "usage": {"input_tokens": 50, "output_tokens": 20}}
        self.status, self.unconfirmed = status, unconfirmed

    def counter(self):
        if not self.counters:
            raise AssertionError("unexpected counter read")
        return self.counters.pop(0)

    def send(self, body):
        self.sends += 1
        self.bodies.append(body)
        if self.unconfirmed:
            raise ClaudyUnconfirmed("synthetic_timeout")
        return self.status, self.reply, "req-fixture"


class ClaudyRouteTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.article = "fixture/legends/1"
        self.cloud.access(lambda c: c.submit({"id": "fixture", "mode": "autonomous", "editorialSettings": settings(),
                                              "plan": {"items": [{"channel": "legends", "count": 1}], "day": None,
                                                       "instructions": ""}}), change=True)
        self.events, self.router_calls = [], []

    def account(self, action, job_id, operation, outcome=None, lane=None):
        self.events.append((action, operation, outcome, lane))

    def transport(self, path, _, payload=None, **kwargs):
        if path == "/models":
            return {"data": [{"id": model, "pricing_units": {"image_output": "image", "prompt": "token",
                                                             "completion": "token"},
                              "pricing": {"image_output": "1.92", "prompt": "0.000001", "completion": "0.000002"}}
                             for model in set(MODELS.values()) | {MODELS_PINNED["edit"]}]}
        self.router_calls.append((path, payload))
        return {"usage": {"cost": "0.0001"}, "choices": [{"message": {"content": "synthetic"}, "finish_reason": "stop"}]}

    def router(self, claudy, account=True):
        session = Session(CloudCore(self.store), self.article, account=self.account if account else None)
        return MeteredRouter(session, "fixture", transport=self.transport, balance=lambda _: 100, claudy=claudy)

    def budget(self):
        return self.cloud.access(lambda c: c.snapshot())["budget"]

    def draft(self, claudy, **kwargs):
        return self.router(claudy, **kwargs).chat("legends", "plan", "brain", "synthetic prompt", 1000)

    def test_settled_from_counter_delta_with_its_own_lane(self):
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100.05", T0 + 9000)])
        self.assertEqual(self.draft(claudy), "synthetic")
        self.assertEqual(claudy.sends, 1)
        self.assertEqual(claudy.bodies[0]["model"], "claude-sonnet-5-5")
        self.assertEqual(claudy.bodies[0]["max_tokens"], 1000)
        self.assertEqual(self.budget()["meteredRub"], "0.05")
        self.assertFalse(self.budget()["unsettledRequest"])
        self.assertEqual(self.events, [("claim", self.article + "/plan", None, "claudy_editorial"),
                                       ("close", self.article + "/plan", "settled", "claudy_editorial")])
        self.assertEqual(self.router_calls, [])
        session = Session(self.cloud, self.article)
        before = json.loads(session.read("requests/plan.claudy-before.json"))
        self.assertEqual(before["fingerprint"], digest(json_bytes({"path": CLAUDY_PATH, "body": claudy.bodies[0]})))
        settled = json.loads(session.read("requests/plan.claudy-settlement.json"))
        self.assertEqual((settled["costRub"], settled["source"]), ("0.05", "claudy_monthly_counter_delta"))

    def test_replay_never_resends_or_charges_twice(self):
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100.05", T0 + 9000)])
        first = self.draft(claudy)
        again = FakeClaudy([])
        self.assertEqual(self.draft(again), first)
        self.assertEqual((claudy.sends, again.sends), (1, 0))
        self.assertEqual(self.budget()["meteredRub"], "0.05")
        self.assertEqual([e[0] for e in self.events], ["claim", "close", "close"])
        with self.assertRaisesRegex(CoreBlocked, "request_already_seen"):
            self.cloud.access(lambda c: c.reserve_call(self.article + "/plan", self.article, "plan",
                                                       "new_article", 1), change=True)

    def interrupt_before_ledger_settlement(self):
        from unittest.mock import patch
        from src.editorial_zen_core import Core

        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100.05", T0 + 9000)])
        with patch.object(Core, "settle", side_effect=RuntimeError("synthetic crash")), \
                self.assertRaisesRegex(RuntimeError, "synthetic crash"):
            self.draft(claudy)
        self.assertEqual(claudy.sends, 1)
        self.assertTrue(self.budget()["unsettledRequest"])
        prefix = Session(CloudCore(self.store), self.article).prefix + "requests/plan"
        return dict(self.store.data), prefix

    def test_retry_recomputes_receipt_before_recording_a_charge_or_closing_a_claim(self):
        saved, prefix = self.interrupt_before_ledger_settlement()
        receipt = prefix + ".claudy-settlement.json"
        answer = prefix + ".json"
        before = prefix + ".claudy-before.json"
        after = prefix + ".claudy-after.json"
        changes = {
            receipt: {"operation": "other/legends/1/plan", "requestId": "other", "costRub": "0.01",
                      "boundRub": "99", "source": "estimate", "schema": "unknown"},
            answer: {"requestId": "another-reply", "httpStatus": True},
            before: {"operation": "other/legends/1/plan", "model": "other", "fingerprint": "0" * 64,
                     "boundRub": "99", "schema": "unknown"},
            after: {"operation": "other/legends/1/plan", "schema": "unknown",
                    "counter": counter("100.04", T0 + 9000)},
        }
        for path, fields in changes.items():
            for field, value in fields.items():
                with self.subTest(path=path[len(prefix):], field=field):
                    self.store.data = {**saved, path: json_bytes({**json.loads(saved[path]), field: value})}
                    restored = dict(self.store.data)
                    again = FakeClaudy([])
                    with self.assertRaisesRegex(CoreBlocked, "claudy_settlement_|paid_checkpoint_input_changed"):
                        self.draft(again)
                    self.assertEqual(again.sends, 0)
                    self.assertEqual(self.store.data, restored)
                    self.assertEqual([event[0] for event in self.events], ["claim"])

    def test_duplicate_fields_do_not_justify_settling_or_closing_a_claudy_claim(self):
        saved, prefix = self.interrupt_before_ledger_settlement()
        for suffix, key in ((".json", b"requestId"), (".json", b"output_tokens"),
                            (".claudy-before.json", b"operation"), (".claudy-after.json", b"spentRub"),
                            (".claudy-settlement.json", b"costRub")):
            with self.subTest(suffix=suffix, field=key):
                name = prefix + suffix
                token = b'"' + key + b'":'
                raw = saved[name].replace(token, token + b'"conflict",' + token, 1)
                self.assertNotEqual(raw, saved[name])
                self.store.data = {**saved, name: raw}
                unchanged = dict(self.store.data)
                again = FakeClaudy([])
                with self.assertRaisesRegex(CoreBlocked, "claudy_settlement_evidence_invalid"):
                    self.draft(again)
                self.assertEqual(again.sends, 0)
                self.assertTrue(self.budget()["unsettledRequest"])
                self.assertEqual(self.store.data, unchanged)
                self.assertEqual([event[0] for event in self.events], ["claim"])

    def test_missing_or_damaged_counter_cannot_be_bypassed_by_a_receipt(self):
        saved, prefix = self.interrupt_before_ledger_settlement()
        for suffix in (".claudy-before.json", ".claudy-after.json"):
            for raw in (None, b"", b"[]", b"{}"):
                with self.subTest(suffix=suffix, data=raw):
                    self.store.data = dict(saved)
                    if raw is None:
                        del self.store.data[prefix + suffix]
                    else:
                        self.store.data[prefix + suffix] = raw
                    restored = dict(self.store.data)
                    with self.assertRaisesRegex(CoreBlocked, "claudy_settlement_"):
                        self.draft(FakeClaudy([]))
                    self.assertEqual(self.store.data, restored)
                    self.assertEqual([event[0] for event in self.events], ["claim"])

    def test_valid_crash_replay_keeps_optional_request_id_and_exact_charge(self):
        saved, prefix = self.interrupt_before_ledger_settlement()
        for seen in (False, True):
            for identifier in (None, "req-fixture"):
                with self.subTest(receipt=seen, request_id=identifier):
                    self.store.data = dict(saved)
                    receipt = prefix + ".claudy-settlement.json"
                    for path in (prefix + ".json", receipt):
                        self.store.data[path] = json_bytes({**json.loads(saved[path]), "requestId": identifier})
                    original = json.loads(self.store.data[receipt])
                    if not seen:
                        del self.store.data[receipt]
                    again = FakeClaudy([])
                    self.assertEqual(self.draft(again), "synthetic")
                    self.assertEqual(again.sends, 0)
                    self.assertEqual(self.budget()["meteredRub"], "0.05")
                    self.assertFalse(self.budget()["unsettledRequest"])
                    self.assertEqual(json.loads(self.store.data[receipt]), original)

    def test_changed_input_cannot_reuse_the_checkpoint(self):
        self.draft(FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100.05", T0 + 9000)]))
        router = self.router(FakeClaudy([]))
        with self.assertRaisesRegex(CoreBlocked, "paid_checkpoint_input_changed"):
            router.chat("legends", "plan", "brain", "different synthetic prompt", 1000)

    def test_overrun_stays_unsettled_and_holds_the_lane(self):
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("105", T0 + 9000)])
        with self.assertRaisesRegex(CoreBlocked, "claudy_counter_overrun"):
            self.draft(claudy)
        self.assertTrue(self.budget()["unsettledRequest"])
        self.assertEqual([e[0] for e in self.events], ["claim"])
        again = FakeClaudy([])
        with self.assertRaisesRegex(CoreBlocked, "claudy_counter_overrun"):
            self.draft(again)
        self.assertEqual((claudy.sends, again.sends), (1, 0))

    def test_concurrent_spend_on_the_key_is_never_attributed_silently(self):
        # Another 2 RUB on the same key between the reads exceeds the bound: overrun.
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("102.05", T0 + 9000)])
        with self.assertRaisesRegex(CoreBlocked, "claudy_counter_overrun"):
            self.draft(claudy)
        # The counter rule also rejects a delta from overlapping operations outright.
        self.assertEqual(counter_settlement(counter("1", T0), counter("1.01", T0 + 5), "1", responded=True,
                                            overlap=True)["reason"], "overlapping_operation")

    def test_lane_held_by_another_operation_sends_nothing(self):
        def busy(action, job_id, operation, outcome=None, lane=None):
            self.events.append((action, operation, outcome, lane))
            if action == "claim":
                raise CoreBlocked("account_claim_rejected")
        self.account = busy
        claudy = FakeClaudy([counter("100", T0)])
        with self.assertRaisesRegex(CoreBlocked, "account_claim_rejected"):
            self.draft(claudy)
        self.assertEqual(claudy.sends, 0)
        self.assertFalse(self.budget()["unsettledRequest"])
        self.assertEqual(self.budget()["meteredRub"], "0")

    def test_failed_counter_read_before_dispatch_releases_at_zero(self):
        claudy = FakeClaudy([counter("100", T0), {"status": "unavailable", "observedAt": T0 + 1000}])
        with self.assertRaisesRegex(CoreBlocked, "claudy_balance_or_counter_unverified"):
            self.draft(claudy)
        self.assertEqual(claudy.sends, 0)
        self.assertFalse(self.budget()["unsettledRequest"])
        self.assertEqual(self.events[-1], ("close", self.article + "/plan", "not_sent", "claudy_editorial"))

    def test_failed_counter_read_after_reply_stays_unsettled(self):
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000),
                             {"status": "unavailable", "observedAt": T0 + 9000}])
        with self.assertRaisesRegex(CoreBlocked, "claudy_settlement_counter_read_failed"):
            self.draft(claudy)
        self.assertTrue(self.budget()["unsettledRequest"])
        again = FakeClaudy([])
        with self.assertRaisesRegex(CoreBlocked, "claudy_settlement_counter_read_failed"):
            self.draft(again)
        self.assertEqual((claudy.sends, again.sends), (1, 0))

    def test_orphan_receipts_stop_before_counter_claim_or_dispatch(self):
        saved = dict(self.store.data)
        for suffix in (".claudy-before.json", ".claudy-after.json", ".claudy-settlement.json",
                       ".generation.json", "-length-retry.generation.json"):
            with self.subTest(suffix=suffix):
                self.store.data = dict(saved)
                session = Session(CloudCore(self.store), self.article)
                session.save("requests/plan" + suffix, b"")
                before = dict(self.store.data)
                claudy = FakeClaudy([])
                with self.assertRaisesRegex(CoreBlocked, "claudy_reply_missing_after_dispatch"):
                    self.draft(claudy)
                self.assertEqual((self.events, self.router_calls, claudy.sends), ([], [], 0))
                self.assertEqual(self.store.data, before)

    def test_unconfirmed_transport_is_never_resent(self):
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000)], unconfirmed=True)
        with self.assertRaisesRegex(CoreBlocked, "claudy_transport_unconfirmed"):
            self.draft(claudy)
        self.assertTrue(self.budget()["unsettledRequest"])
        again = FakeClaudy([])
        with self.assertRaisesRegex(CoreBlocked, "claudy_reply_missing_after_dispatch"):
            self.draft(again)
        self.assertEqual(again.sends, 0)

    def test_http_failure_is_settled_from_the_counter_and_not_retried(self):
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100", T0 + 3000)],
                            reply={"type": "error"}, status=529)
        with self.assertRaisesRegex(CoreBlocked, "claudy_http_529"):
            self.draft(claudy)
        self.assertFalse(self.budget()["unsettledRequest"])
        again = FakeClaudy([])
        with self.assertRaisesRegex(CoreBlocked, "claudy_http_529"):
            self.draft(again)
        self.assertEqual((claudy.sends, again.sends), (1, 0))

    def test_lagging_counter_with_output_stays_unknown(self):
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100", T0 + 2000)])
        with self.assertRaisesRegex(CoreBlocked, "claudy_settlement_counter_not_updated"):
            self.draft(claudy)
        self.assertTrue(self.budget()["unsettledRequest"])

    def test_single_flight_gate_is_required(self):
        claudy = FakeClaudy([counter("100", T0)])
        with self.assertRaisesRegex(CoreBlocked, "claudy_single_flight_unavailable"):
            self.draft(claudy, account=False)
        self.assertEqual(claudy.sends, 0)

    def test_image_check_sends_native_image_blocks_through_the_visual_role(self):
        picture = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8synthetic").decode()
        claudy = FakeClaudy([counter("100", T0), counter("100", T0 + 1000), counter("100.20", T0 + 9000)])
        router = self.router(claudy)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            router.session.pass_stage(stage)
        self.assertEqual(router.chat("legends", "image-00-attempt-1-qas", "brain", "synthetic check", 700,
                                     pictures=(picture,)), "synthetic")
        content = claudy.bodies[0]["messages"][0]["content"]
        self.assertEqual(content[1], {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                                  "data": picture.split(",", 1)[1]}})
        self.assertEqual(self.events[0][1], self.article + "/image-00-attempt-1-qas")

    def test_routerai_roles_of_a_mixed_order_stay_on_routerai(self):
        router = self.router(FakeClaudy([]))
        for stage in ("plan", "draft"):
            router.session.pass_stage(stage)
        self.assertEqual(router.chat("legends", "edit", "edit", "synthetic", 100), "synthetic")
        self.assertEqual(self.router_calls[0][1]["model"], MODELS_PINNED["edit"])
        self.assertEqual(list(self.router_calls[0][1])[0], "model")

    def test_disabled_route_fails_closed(self):
        with self.assertRaisesRegex(CoreBlocked, "claudy_execution_disabled"):
            self.router(None)
        self.assertIsNone(configured_claudy({}))
        self.assertIsNone(configured_claudy({"ZEN_CLAUDY_EDITORIAL_ENABLED": "true"}))
        self.assertIsNone(configured_claudy({"CLAUDY_EDITORIAL_API_KEY": "synthetic"}))
        self.assertIsInstance(configured_claudy({"ZEN_CLAUDY_EDITORIAL_ENABLED": "true",
                                                 "CLAUDY_EDITORIAL_API_KEY": "synthetic"}), ClaudyClient)


class LegacyCompatibilityTest(unittest.TestCase):
    """Offline replay safety: existing orders keep their exact bodies and fingerprints."""
    def test_legacy_fingerprint_formula_is_unchanged(self):
        self.assertEqual(digest(json_bytes({"path": "/chat/completions", "body": LEGACY_BODY})), LEGACY_FINGERPRINT)

    def test_saved_legacy_checkpoint_replays_without_a_call(self):
        for pinned in (None, settings(providers=None, models={**MODELS_PINNED, "plan": "qwen/qwen3.6-plus",
                                                               "draft": SONNET, "visual_plan": "qwen/qwen3.6-plus"})):
            store = Store()
            cloud = CloudCore(store)
            job = {"id": "legacy", "mode": "autonomous",
                   "plan": {"items": [{"channel": "legends", "count": 1}], "day": None, "instructions": ""}}
            if pinned is not None:
                job["editorialSettings"] = pinned
            cloud.access(lambda c: c.submit(job), change=True)
            article = "legacy/legends/1"
            session = Session(cloud, article)
            session.save("requests/plan.json", json.dumps(
                {"fingerprint": LEGACY_FINGERPRINT, "answer": {"usage": {"cost": "0.5"}}}).encode())
            cloud.access(lambda c: c.reserve_call(article + "/plan", article, "plan", "new_article", 2), change=True)
            calls = []

            def transport(path, _, payload=None, **kwargs):
                if path == "/models":
                    return {"data": [{"id": m, "pricing_units": {"image_output": "image"},
                                      "pricing": {"image_output": "1.92"}} for m in set(MODELS.values())]}
                calls.append(path)
                raise AssertionError("legacy replay must not call the provider")

            router = MeteredRouter(Session(cloud, article), "fixture", transport=transport, balance=lambda _: 100,
                                   claudy=None)
            self.assertEqual(router.providers, {})
            router.request("legends", "plan", "brain", "/chat/completions", {"prompt": "fixture"}, 2)
            self.assertEqual(calls, [])
            self.assertEqual(cloud.access(lambda c: c.snapshot())["budget"]["meteredRub"], "0.5")

    def test_routerai_body_is_byte_identical(self):
        store = Store()
        cloud = CloudCore(store)
        cloud.access(lambda c: c.submit({"id": "legacy", "mode": "autonomous", "plan": {
            "items": [{"channel": "legends", "count": 1}], "day": None, "instructions": ""}}), change=True)
        sent = []

        def transport(path, _, payload=None, **kwargs):
            if path == "/models":
                return {"data": [{"id": m, "pricing_units": {"image_output": "image"},
                                  "pricing": {"image_output": "1.92"}} for m in set(MODELS.values())]}
            sent.append(json.dumps(payload, ensure_ascii=False))
            return {"usage": {"cost": "0.5"}}

        router = MeteredRouter(Session(cloud, "legacy/legends/1"), "fixture", transport=transport,
                               balance=lambda _: 100)
        router.request("legends", "plan", "brain", "/chat/completions", {"prompt": "fixture"}, 2)
        self.assertEqual(sent, [json.dumps(LEGACY_BODY, ensure_ascii=False)])
        saved = json.loads(Session(cloud, "legacy/legends/1").read("requests/plan.json"))
        self.assertEqual(saved["fingerprint"], LEGACY_FINGERPRINT)
        self.assertNotIn("provider", saved)


class SettingsTest(unittest.TestCase):
    def test_legacy_envelope_is_returned_unchanged(self):
        legacy = settings(providers=None)
        checked = validate_editorial_settings(legacy)
        self.assertEqual(checked, legacy)
        self.assertNotIn("providers", checked)
        canonical = json.dumps([[r, MODELS_PINNED[r], REASONING[r]] for r in MODEL_ROLES], separators=(",", ":"))
        self.assertEqual(legacy["models"]["hash"], hashlib.sha256(canonical.encode()).hexdigest())

    def test_provider_hash_matches_the_worker(self):
        envelope = settings()
        self.assertEqual(envelope["models"]["hash"], PROVIDER_HASH)
        self.assertEqual(validate_editorial_settings(envelope)["providers"], ROUTES)

    def test_invalid_provider_maps_are_rejected(self):
        bad = [{**ROUTES, "images": "claudy"}, {r: "routerai" for r in MODEL_ROLES}, {**ROUTES, "edit": "claudy"},
               {**ROUTES, "plan": "openai"}]
        for providers in bad:
            with self.subTest(providers=providers), self.assertRaises(CoreBlocked):
                validate_editorial_settings(settings(providers=providers))
        envelope = settings()
        envelope["providers"] = {k: v for k, v in ROUTES.items() if k != "plan"}
        with self.assertRaisesRegex(CoreBlocked, "invalid_editorial_settings"):
            validate_editorial_settings(envelope)
        envelope["providers"] = {**ROUTES, "plan": "routerai"}
        with self.assertRaisesRegex(CoreBlocked, "hash_mismatch"):
            validate_editorial_settings(envelope)


class CounterRuleTest(unittest.TestCase):
    def test_counter_rule_matches_the_owner_chat(self):
        b = counter("10", T0)
        self.assertEqual(counter_settlement(b, counter("10.4", T0 + 5000), "0.5", responded=True,
                                            output_tokens=3)["cost_rub"], "0.4")
        self.assertEqual(counter_settlement(b, counter("10", T0 + 5000), "0.5", responded=True)["cost_rub"], "0")
        cases = {
            "transport_unconfirmed": (counter("10.1", T0 + 1), {"responded": False}),
            "counter_read_failed": ({"status": "unavailable", "observedAt": T0 + 1}, {}),
            "counter_reset_or_adjustment": (counter("2", T0 + 1), {}),
            "counter_reads_stale": (counter("10.1", T0 + 100001), {}),
            "counter_not_updated": (counter("10", T0 + 1), {"output_tokens": 5}),
        }
        for reason, (after, extra) in cases.items():
            with self.subTest(reason=reason):
                kwargs = {"responded": True, **extra}
                self.assertEqual(counter_settlement(b, after, "0.5", **kwargs)["reason"], reason)
        self.assertEqual(counter_settlement(b, counter("10.1", T0 + 1, limit="5000"), "0.5",
                                            responded=True)["reason"], "counter_reset_or_adjustment")
        december = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(counter_settlement(counter("10", december - 1000), counter("10.1", december + 1000), "0.5",
                                            responded=True)["reason"], "counter_reset_or_adjustment")
        self.assertEqual(counter_settlement(b, counter("11", T0 + 1), "0.5", responded=True)["outcome"], "overrun")
        self.assertEqual(counter_settlement(b, counter("10.1", T0 + 1), "0", responded=True)["reason"],
                         "bound_invalid")
        inconsistent = counter("10.1", T0 + 1, left="1")
        self.assertEqual(counter_settlement(b, inconsistent, "0.5", responded=True)["reason"], "counter_read_failed")

    def test_editorial_request_reserves_thinking_room_and_validates_images(self):
        body = editorial_request(SONNET, "rules", "task", (), "high", 1000)
        self.assertEqual((body["max_tokens"], body["thinking"], body["output_config"]),
                         (9000, {"type": "adaptive"}, {"effort": "high"}))
        with self.assertRaises(ValueError):
            editorial_request(SONNET, "rules", "task", ("https://example.org/a.jpg",), "low", 100)
        with self.assertRaises(ValueError):
            editorial_request("anthropic/claude-haiku-5.5", "rules", "task", (), "low", 100)


if __name__ == "__main__":
    unittest.main()


class OwnerBudgetTest(unittest.TestCase):
    """Owner decision 2026-11-29: the daily budget comes from ZEN CONTROL, 30 days cap at 30x."""
    def test_core_uses_the_owner_daily_budget(self):
        import os
        from unittest.mock import patch
        from src.editorial_zen_core import Core
        with patch.dict(os.environ, {"ZEN_CORE_OWNER_MAIN_DAILY_RUB": "1500"}):
            core = Core(":memory:")
            budget = core.budget(core.day())
            self.assertEqual((budget["mainDailyRub"], budget["reserveDailyRub"]), ("1500", "50"))
            self.assertEqual(core.rolling_cap, 45000)
        for bad in ("0.5", "20000", "abc"):
            with self.subTest(bad=bad), patch.dict(os.environ, {"ZEN_CORE_OWNER_MAIN_DAILY_RUB": bad}), \
                    self.assertRaises(CoreBlocked):
                Core(":memory:")
        self.assertEqual(Core(":memory:").budget(Core(":memory:").day())["mainDailyRub"], "300")

    def test_runner_reads_the_owner_budget_fail_closed(self):
        import sys
        sys.path.insert(0, "telegram-control")
        from settings_client import owner_budget
        ok = {"schema": "zen-core/budget-policy-v1", "mainKop": 150000, "reserveKop": 5000}
        self.assertEqual(owner_budget("e", "s", transport=lambda *_: ok), "1500")
        for bad in ({**ok, "mainKop": 50}, {**ok, "reserveKop": 0}, {**ok, "schema": "x"}, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(CoreBlocked, "owner_budget_unavailable"):
                owner_budget("e", "s", transport=lambda *_: bad)


class LegendsSeedreamTest(unittest.TestCase):
    """Legends use Seedream. Paid photo-plan inputs keep their historical format."""
    def run_order(self, channel, legacy=False, paid_plan=False):
        from unittest.mock import patch
        from src.editorial_zen_executor import execute
        from src.editorial_zen_core import CoreBlocked as Blocked
        store = Store()
        cloud = CloudCore(store)
        cloud.access(lambda c: c.submit({"id": "seed", "mode": "autonomous", "plan": {
            "items": [{"channel": channel, "count": 1}], "day": None, "instructions": ""}}), change=True)
        if legacy:
            def downgrade(c):
                row = c.db.execute("SELECT intent FROM jobs WHERE id='seed'").fetchone()
                intent = json.loads(row[0])
                intent.pop("lengthPolicy", None)
                with c.db:
                    c.db.execute("UPDATE jobs SET intent=? WHERE id='seed'", (json.dumps(intent),))
            cloud.access(downgrade, change=True)
        if paid_plan:
            from src.editorial_zen_executor import Session
            # Even the original executor froze the history before dispatch.
            session = Session(cloud, f"seed/{channel}/1")
            session.save("inputs/history.json", b'{"titles": [], "prose": []}')
            session.save("requests/plan.json", b"fixture")
        seen = {}

        def transport(path, _, payload=None, **kwargs):
            return {"data": [{"id": m, "pricing_units": {"image_output": "image"},
                              "pricing": {"image_output": "1.92"}} for m in set(MODELS.values())]}

        def pipeline(channel, router, *args, **kwargs):
            session = kwargs["checkpoints"]
            seen.update(price=router.image_price, private=session.seedream_private,
                        only=session.seedream_only, archived=session.legacy_seedream_recovery)
            raise Blocked("synthetic_stop")

        with patch("src.editorial_archive.archive", return_value=({"legends": [], "science": [], "cinema": []}, [], [])):
            with self.assertRaises(Blocked):
                execute(cloud, f"seed/{channel}/1", "fixture", transport=transport, balance=lambda _: 100,
                        pipeline=pipeline, guard=lambda *_: 0, account=lambda *a, **k: None)
        return seen

    def test_legends_require_seedream_with_a_separate_route_for_paid_photo_plans(self):
        seed = {"price": money("2.88"), "private": True, "only": True, "archived": False}
        self.assertEqual(self.run_order("legends"), seed)
        self.assertEqual(self.run_order("science"),
                         {"price": 0, "private": False, "only": False, "archived": False})
        self.assertEqual(self.run_order("legends", legacy=True), seed)
        self.assertEqual(self.run_order("legends", legacy=True, paid_plan=True), {**seed, "archived": True})
