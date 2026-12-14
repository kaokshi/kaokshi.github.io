"""Synthetic, in-memory receipts through the production request/replay path."""
from decimal import Decimal
import json
import unittest

from src.editorial_memory import digest
from src.editorial_review import source_context
from src.editorial_routerai_two_articles import chat_payload, json_bytes
from src.editorial_zen_cloud import CloudCore
from src.editorial_zen_core import CONFIG, CoreBlocked, settings_canonical
from src.editorial_zen_executor import MeteredRouter, Session
from src.editorial_zen_pair_draft_preflight import review_draft
from src.editorial_zen_pair_guard import CHANNELS, STEPS
from src.editorial_zen_parallel import plan_hash
from tests.test_editorial_zen_executor import Store


class DraftPreflightTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.job = "agent:aaaaa001-0000-4000-8000-000000000003"
        self.article = self.job + "/science/1"
        self.models = json.loads(CONFIG.read_bytes())["future_order_models"]
        reasoning = {**dict.fromkeys(self.models, "off"), "draft": "low"}
        settings = {"models": {"revision": 7, "value": self.models,
                               "hash": digest(settings_canonical(self.models, reasoning))},
                    "reasoning": reasoning}
        def seed(c):
            c.submit({"id": self.job, "mode": "autonomous", "editorialSettings": settings,
                      "plan": {"day": None, "instructions": "synthetic",
                               "items": [{"channel": ch, "count": 1} for ch in CHANNELS]}})
            c.apply_mode(self.job, "autonomous", 1)
            return c.day(), plan_hash(c.article_work(self.article)[0])
        day, pin = self.cloud.access(seed, change=True)
        scope = [(self.job + "/" + ch + "/1", pin, sorted(STEPS)) for ch in CHANNELS]
        approval = plan_hash(["private-batch-v1", day, "24", scope]).encode()
        sources = [{"status": "accessible", "url": "https://example.invalid/" + word,
                    "text": word, "body_sha256": digest(word)} for word in ("first", "second")]
        output = '{"title":"Synthetic science","assignment":"Example"}'
        self.prompt = "Fixture\n" + source_context(sources)
        self.calls = []
        def transport(path, key, payload=None, **opts):
            prices = dict.fromkeys(("prompt", "completion"), "0.00001")
            if path == "/models":
                return {"data": [{"id": name, "pricing": prices, "pricing_units": dict.fromkeys(prices, "token")}
                                 for name in set(self.models.values())]}
            self.assertEqual(path, "/chat/completions")
            config = [("plan", "stop", output), ("draft", "length", "Partial...")]
            stage, finish, body = config[len(self.calls)]
            self.calls.append(stage)
            opts["on_generation_id"]("rai-mock-" + stage)
            return {"usage": {"cost": "0.001"}, "choices": [{"finish_reason": finish,
                                                             "message": {"content": body}}]}
        self.transport = transport
        session = Session(self.cloud, self.article, target="draft")
        spend = MeteredRouter(session, "offline", transport=transport, balance=lambda _: 25, use_seedream=False)
        self.assertEqual(spend.chat("science", "plan", "brain", "plan", 1200), output)
        session.pass_stage("plan")
        spend.request("science", "draft", "draft", "/chat/completions", chat_payload(self.prompt, 3600, "low"),
                      Decimal("0.11"))
        self.cloud.access(lambda c: c.stage_result(self.article, "draft", {
            "status": "blocked", "reason": "batch_step_not_approved"}), change=True)
        requests = {k.rsplit("/", 1)[1]: raw for k, raw in self.store.data.items() if "/requests/" in k}
        self.args = dict(cap_kop=2400, approval=approval, requests=requests, prompt=self.prompt,
                         saved_plan=json_bytes({"output": output, "sha256": digest(output)}),
                         sources=json_bytes(sources), report=json_bytes(sources))

    def review(self, **params):
        return self.cloud.access(lambda c: review_draft(c, self.job, **{**self.args, **params}))

    def test_existing_receipts_replay_once_but_do_not_authorize_a_new_charge(self):
        snapshot = self.store.data.copy()
        result = self.review()
        self.assertFalse(result.executable)
        self.assertEqual(result.reason, "batch_draft_retry_authorization_required")
        self.assertNotIn(result.operation, STEPS)
        payload = {"model": self.models["draft"], **chat_payload(self.prompt, 7200, "low")}
        self.assertEqual(result.request_sha256, digest(json_bytes({"path": "/chat/completions", "body": payload})))
        def deny(_):
            raise CoreBlocked(result.reason)
        session = Session(self.cloud, self.article, target="draft")
        spend = MeteredRouter(session, "offline", transport=self.transport, balance=deny, use_seedream=False)
        with self.assertRaisesRegex(CoreBlocked, "batch_draft_retry_authorization_required"):
            spend.chat("science", "draft", "draft", self.prompt, 3600)
        self.assertEqual([r["replayed"] for r in spend.report["calls"]], [True])
        self.assertEqual(self.calls, ["plan", "draft"])
        self.assertEqual(self.store.data, snapshot)

    def test_any_modified_evidence_or_preexisting_retry_fails_closed(self):
        snapshot = self.store.data.copy()
        records = self.args["requests"]
        for key in (*records, "draft-length-retry.json", "draft-length-retry.generation.json"):
            with self.subTest(key=key), self.assertRaises(CoreBlocked):
                self.review(requests={**records, key: b"{}"})
        for patch in (dict(approval=b"changed"), dict(cap_kop=2401), dict(prompt=self.prompt + "!"),
                      dict(saved_plan=b"{}"), dict(sources=b"[]"), dict(report=b"[]")):
            with self.assertRaises(CoreBlocked):
                self.review(**patch)
        self.assertEqual(self.store.data, snapshot)
        self.assertEqual(self.calls, ["plan", "draft"])

    def test_a_valid_completed_reply_is_not_a_length_retry(self):
        from src.editorial_routerai_receipts import reply_proof
        requests = self.args["requests"]
        record = json.loads(requests["draft.json"])
        generation = json.loads(requests["draft.generation.json"])
        record["answer"]["choices"][0]["finish_reason"] = "stop"
        record.update(reply_proof(generation["operation"], generation["model"], generation["fingerprint"],
                                  record["answer"], generation["generationId"]))
        with self.assertRaises(CoreBlocked):
            self.review(requests={**requests, "draft.json": json_bytes(record)})
        self.assertEqual(self.calls, ["plan", "draft"])

    def test_missing_or_unresolved_payment_nothing_is_released(self):
        for sql in ("UPDATE spend SET actual=NULL WHERE stage='draft'",
                    "UPDATE spend SET actual='0.002', main='0.002' WHERE stage='draft'",
                    "DELETE FROM spend WHERE stage='plan'", "DELETE FROM stages WHERE stage='draft'"):
            with self.subTest(sql=sql):
                original = self.store.data.copy()
                def change(c):
                    with c.db:
                        c.db.execute(sql)
                self.cloud.access(change, change=True)
                before = self.store.data.copy()
                with self.assertRaises(CoreBlocked):
                    self.review()
                self.assertEqual(self.store.data, before)
                self.store.data = original
