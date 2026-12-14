import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from src.editorial_zen_cloud import CloudCore, STATE
from src.editorial_zen_core import CoreBlocked
from tests.test_editorial_zen_executor import Store

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "telegram-control"))
import intake_runner as runner
from intake_client import build_receipt, accept, discover, drain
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

    def test_stale_page_stops_before_intent_receipt_or_checkpoint(self):
        cursor = "production:index:000000000000002:fixture"
        self.store.data[runner.CHECKPOINT] = json.dumps({
            "schema": "zen-core/intake-runner-v1", "cursor": cursor}).encode()
        before = self.store.data.copy()
        for nxt in (cursor, cursor.replace("2:", "1:"), cursor.replace("0", "０"), True, "invalid"):
            fetch, submit = Mock(), Mock()

            def consume(*args, **kwargs):
                return drain(*args, **kwargs, fetch_page=lambda *_: (["fixture"], nxt),
                             fetch_intent=fetch, send_receipt=submit)

            with self.subTest(nxt=nxt), self.assertRaisesRegex(ValueError, "queue_cursor_not_advancing|invalid_queue_response"):
                runner.cycle(self.store, "fixture", "fixture", consume=consume)
            fetch.assert_not_called()
            submit.assert_not_called()
            self.assertEqual(self.store.data, before)

    def test_bad_second_page_keeps_verified_prefix_without_accepting_its_order(self):
        cursor = "production:index:000000000000002:fixture"
        pages = Mock(side_effect=[(["first"], cursor), (["second"], cursor)])
        envelope = {"schema": "zen-core/intake-v1", "mode": "intents_only",
                    "executionEnabled": False, "publicationAuthorized": False, "rssEnabled": False,
                    "intent": {"id": "first", "mode": "manual", "releaseAt": None, "plan": {
                        "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": "Fixture"}}}
        fetch = Mock(return_value=envelope)
        send = Mock()
        cloud = CloudCore(self.store)
        with self.assertRaisesRegex(ValueError, "queue_cursor_not_advancing"):
            drain(cloud, "fixture", "", fetch_page=pages, fetch_intent=fetch, send_receipt=send)
        fetch.assert_called_once_with("fixture", "", "first")
        send.assert_called_once()
        self.assertEqual([job["id"] for job in cloud.access(lambda c: c.snapshot())["jobs"]], ["first"])

    def test_queue_requires_explicit_end_and_worker_compatible_cursor(self):
        cursor = "production:index:000000000000002:fixture"
        body = {"schema": "zen-core/queue-v1", "mode": "intents_only", "executionEnabled": False,
                "publicationAuthorized": False, "rssEnabled": False, "stopped": False, "ids": ["fixture"]}
        with patch("intake_client.bridge_opener") as opener:
            read = opener.return_value.open.return_value.__enter__.return_value.read
            url = "https://example.invalid/internal/zen-core/intake"
            for extra in ({}, {"nextCursor": cursor}, {"nextCursor": cursor.replace("0", "０")}):
                read.return_value = json.dumps({**body, **extra}).encode()
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    discover(url, "a"*64, cursor)
            read.return_value = json.dumps({**body, "nextCursor": None}).encode()
            self.assertEqual(discover(url, "a"*64, cursor), (["fixture"], None))

    def test_ambiguous_input_never_advances_cursor_and_receipt_replay_is_idempotent(self):
        here = "production:index:000000000000001:fixture"
        next_page = "production:index:000000000000002:fixture"
        url = "https://example.invalid/internal/zen-core/intake"
        checkpoint = json.dumps({"schema": "zen-core/intake-runner-v1", "cursor": here}).encode()
        flags = {"mode": "intents_only", "executionEnabled": False, "publicationAuthorized": False,
                 "rssEnabled": False}
        page = json.dumps({**flags, "schema": "zen-core/queue-v1", "stopped": False,
                           "ids": ["fixture"], "nextCursor": next_page}).encode()
        job = {"id": "fixture", "mode": "manual", "releaseAt": None,
               "plan": {"items": [{"channel": "science", "count": 1}], "day": None, "instructions": ""}}
        command = {"id": "stage:0:fixture/science/1:plan", "article": "fixture/science/1", "stage": "plan",
                   "mode": "manual", "modeRevision": 0, "createdAt": 42}
        intent = json.dumps({**flags, "schema": "zen-core/intake-v1", "intent": job, "stageIntent": command}).encode()
        confirmed = b'{"accepted":true}'
        with patch("intake_client.bridge_opener") as opener:
            transport = opener.return_value.open
            read = transport.return_value.__enter__.return_value.read
            paths = ["/internal/zen-core/" + step for step in ("queue", "intake", "receipt")]
            for index, field in enumerate((b'"cursor":', b'"nextCursor":', b'"stage":', b'"accepted":')):
                rows = [checkpoint, page, intent, confirmed]
                rows[index] = rows[index].replace(field, field + b'null,' + field, 1)
                self.store.data[runner.CHECKPOINT] = rows[0]
                before = dict(self.store.data)
                transport.reset_mock()
                read.side_effect = rows[1:]
                with self.subTest(index=index), self.assertRaises(ValueError):
                    runner.cycle(self.store, url, "a" * 64, max_pages=1, consume=drain)
                self.assertEqual([call.args[0].selector for call in transport.call_args_list], paths[:index])
                self.assertEqual(self.store.data[runner.CHECKPOINT], rows[0])
                if index < 3:
                    self.assertEqual(self.store.data, before)

            # A rejected receipt is downstream of durable acceptance. Keep that
            # exact command and retry its acknowledgement, not a second command.
            ledger = self.store.data[STATE]
            read.side_effect = (page, intent, confirmed)
            result = runner.cycle(self.store, url, "a" * 64, max_pages=1, consume=drain)
            self.assertEqual(result["delivered"], 1)
            self.assertEqual(runner.validate_checkpoint(self.store.data[runner.CHECKPOINT]), next_page)
            self.assertEqual(self.store.data[STATE], ledger)

    def test_incomplete_or_impossible_cycle_summary_never_writes_a_checkpoint(self):
        cursor = "production:index:000000000000001:fixture"
        self.store.data[runner.CHECKPOINT] = json.dumps({"schema": "zen-core/intake-runner-v1", "cursor": cursor}).encode()
        before = dict(self.store.data)
        for result in (None, {}, {"nextCursor": None, "skipped": 0},
                       {"nextCursor": None, "skipped": 0, "delivered": True},
                       {"nextCursor": None, "skipped": -1, "delivered": 0},
                       {"nextCursor": None, "skipped": 1, "delivered": 20}):
            with self.subTest(result=result), self.assertRaisesRegex(CoreBlocked, "intake_result_invalid"):
                runner.cycle(self.store, "", "", consume=Mock(return_value=result), max_pages=1)
            self.assertEqual(self.store.data, before)

    def test_invalid_page_count_or_cursor_never_reaches_queue(self):
        page = Mock()
        for n in (False, True, 0, -1, 11, 1.5):
            with self.subTest(count=n), self.assertRaisesRegex(ValueError, "invalid_intake_page_limit"):
                drain(CloudCore(self.store), "", "", max_pages=n, fetch_page=page)
            with self.assertRaisesRegex(CoreBlocked, "invalid_intake_page_limit"):
                runner.cycle(self.store, "", "", max_pages=n, consume=page)
        cursor = "production:index:00000000000000２:fixture"
        with self.assertRaisesRegex(ValueError, "invalid_queue_response"):
            drain(CloudCore(self.store), "", "", cursor=cursor, fetch_page=page)
        with self.assertRaisesRegex(CoreBlocked, "intake_checkpoint_invalid"):
            runner.validate_checkpoint(json.dumps({"schema": "zen-core/intake-runner-v1", "cursor": cursor}).encode())
        page.assert_not_called()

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
