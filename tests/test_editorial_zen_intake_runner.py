import importlib.util
from pathlib import Path
import sys
import unittest

from src.editorial_zen_cloud import CloudCore, STATE
from src.editorial_zen_core import CoreBlocked
from tests.test_editorial_zen_executor import Store

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "telegram-control"))
import intake_runner as runner
from intake_client import build_receipt, accept
from src.editorial_zen_core import settings_canonical
import hashlib


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        CloudCore(self.store).access(lambda c: c.snapshot(), change=True)

    def test_cursor_persists_across_short_lived_processes_and_wraps(self):
        key = "production:index:000000000000001:job:1"
        def first(core, endpoint, secret, *, max_pages, cursor):
            self.assertIsNone(cursor)
            return {"delivered": 0, "skipped": 0, "nextCursor": key}
        self.assertTrue(runner.cycle(self.store, "fixture", "fixture", consume=first)["morePages"])
        self.assertEqual(runner.validate_checkpoint(self.store.read(runner.CHECKPOINT)[0]), key)
        def next_cycle(core, endpoint, secret, *, max_pages, cursor):
            self.assertEqual(cursor, key)
            return {"delivered": 0, "skipped": 0, "nextCursor": None}
        self.assertFalse(runner.cycle(self.store, "fixture", "fixture", consume=next_cycle)["morePages"])
        self.assertIsNone(runner.validate_checkpoint(self.store.read(runner.CHECKPOINT)[0]))

    def test_released_stage_is_pending_in_telegram_receipt(self):
        def exercise(core):
            core.submit({"id": "fixture", "plan": {
                "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": ""}})
            article = "fixture/cinema/1"
            for stage in ("plan", "draft", "edit", "visual_plan"):
                core.stage_result(article, stage, {"status": "passed"})
            core.stage_result(article, "images", {
                "status": "blocked", "reason": "daily_budget_exhausted",
                "checks": {"slot_0": "passed"}})
            core.clear_blocked_stage(article, "images", "daily_budget_exhausted")
            receipt = build_receipt(core, "fixture")
            stage = next(row for row in receipt["articles"][0]["stages"] if row["id"] == "images")
            self.assertEqual(stage, {"id": "images", "status": "not_started"})

        CloudCore(self.store).access(exercise)

    def test_future_models_guard_leaves_existing_order_immutable(self):
        cloud = CloudCore(self.store)
        def envelope(job, settings=None):
            data = {"schema": "zen-core/intake-v1", "mode": "intents_only",
                    "executionEnabled": False, "publicationAuthorized": False, "rssEnabled": False,
                    "intent": {"id": job, "mode": "autonomous", "releaseAt": None, "plan": {
                        "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": "Synthetic fixture"}}}
            if settings is not None:
                data["editorialSettings"] = settings
            return data
        def settings(models, revision):
            reasoning = {r: "off" for r in models}
            return {"models": {"revision": revision, "value": models,
                               "hash": hashlib.sha256(settings_canonical(models, reasoning).encode()).hexdigest()},
                    "reasoning": reasoning}
        target = cloud.access(lambda c: c.policy["future_order_models"])
        legacy = {**target, "plan": "qwen/qwen3.6-plus", "draft": "anthropic/claude-sonnet-5.5",
                  "edit": "deepseek/deepseek-v4-pro-0813",
                  "visual_plan": "qwen/qwen3.6-plus"}
        old = envelope("fixture-old", settings(legacy, 0))
        cloud.access(lambda c: accept(c, old, "fixture-old"), change=True)
        before = self.store.read(STATE)
        cloud.access(lambda c: accept(c, old, "fixture-old", enforce_future_models=True), change=True)
        self.assertEqual(self.store.read(STATE), before)
        for pin in (None, settings(legacy, 1), settings(target, 0)):
            with self.assertRaisesRegex(CoreBlocked, "new_order_model_policy_pending"):
                cloud.access(lambda c: accept(c, envelope("fixture-new", pin), "fixture-new",
                                              enforce_future_models=True), change=True)
            self.assertEqual(self.store.read(STATE), before)
        fresh = envelope("fixture-new", settings(target, 1))
        cloud.access(lambda c: accept(c, fresh, "fixture-new", enforce_future_models=True), change=True)
        self.assertEqual(len(cloud.access(lambda c: c.snapshot())["jobs"]), 2)

    def test_no_checkpoint_write_on_empty_queue(self):
        raw = self.store.read(STATE)
        runner.cycle(self.store, "fixture", "fixture", consume=lambda *a, **k: {"delivered": 0, "skipped": 0, "nextCursor": None})
        self.assertEqual(self.store.read(STATE), raw)
        self.assertIsNone(self.store.read(runner.CHECKPOINT)[0])

    def test_missing_ledger_and_invalid_cursor_fail_closed(self):
        def unexpected(*a, **k):
            self.fail("queue queried before validation")
        with self.assertRaisesRegex(CoreBlocked, "existing_cloud_ledger_required"):
            runner.cycle(Store(), "fixture", "fixture", consume=unexpected)
        self.store.data[runner.CHECKPOINT] = b'{"schema":"bad","cursor":null}'
        with self.assertRaisesRegex(CoreBlocked, "checkpoint_invalid"):
            runner.cycle(self.store, "fixture", "fixture", consume=unexpected)

    def test_transport_failure_does_not_advance_cursor(self):
        key = "production:index:000000000000001:job:1"
        runner.cycle(self.store, "fixture", "fixture", consume=lambda *a, **k: {"delivered": 0, "skipped": 0, "nextCursor": key})
        before = self.store.read(runner.CHECKPOINT)
        def unavailable(*a, **k):
            raise OSError("synthetic outage")
        with self.assertRaises(OSError):
            runner.cycle(self.store, "fixture", "fixture", consume=unavailable)
        self.assertEqual(self.store.read(runner.CHECKPOINT), before)
