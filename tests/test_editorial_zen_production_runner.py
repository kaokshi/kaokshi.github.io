"""Offline regression tests for the fifteen-minute production cycle."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import URLError

from src.editorial_memory import digest
from src.editorial_zen_cloud import CloudCore, STATE
from src.editorial_zen_core import Core, CoreBlocked
from tests.test_editorial_zen_executor import Store

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
import production_runner as runner


class TestCycle(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.job = "agent:test"
        self.article = self.job + "/legends/1"
        self.cloud.access(lambda c: c.submit({"id": self.job, "plan": {
            "items": [{"channel": "legends", "count": 1}], "day": None,
            "instructions": "Synthetic fixture"}}), change=True)

    def test_paid_legends_plan_releases_are_atomic_and_keep_costs(self):
        from tests.test_editorial_zen_chat_resume import paid_legends_fixture, JOB
        from src.editorial_plan_contract import LEGENDS_PLAN_REASON
        ledger, artifacts = paid_legends_fixture()
        self.store = Store()
        self.store.immutable(STATE, ledger)
        for key, raw in artifacts.items():
            self.store.immutable(key, raw)
        self.cloud = CloudCore(self.store)
        scope = {JOB+"/legends/1", JOB+"/legends/2"}
        raw = ",".join("legends/"+str(i)+":plan:"+LEGENDS_PLAN_REASON for i in (1, 2))
        revision = self.store.read(STATE)[1]
        def run():
            return runner.chat_cinema_releases(self.cloud, raw, revision, JOB, "legends", scope,
                guard=lambda *_: 0, account=lambda *_: {"executionEnabled": True, "productionLanes": {}})
        self.assertEqual(len(run()), 2)
        def verify(c):
            for article in scope:
                self.assertEqual(c.article_work(article)[1], "plan")
                self.assertEqual(c.db.execute("SELECT actual FROM spend WHERE id=?", (article+"/plan",)).fetchone()[0], "1.25")
                self.assertEqual(c.check_stage(article, "plan").get("plan"), None)
        self.cloud.access(verify)
        with self.assertRaises(CoreBlocked):
            run()

    def test_paid_visual_release_preserves_previous_stages_and_costs(self):
        from tests.test_editorial_zen_chat_resume import paid_visual_fixture, JOB
        from src.editorial_plan_contract import LEGENDS_VISUAL_REASON
        ledger, artifacts = paid_visual_fixture()
        self.store = Store()
        self.store.immutable(STATE, ledger)
        for key, raw in artifacts.items():
            self.store.immutable(key, raw)
        self.cloud = CloudCore(self.store)
        scope = {JOB+"/legends/1", JOB+"/legends/2"}
        raw = ",".join("legends/"+str(i)+":visual_plan:"+LEGENDS_VISUAL_REASON for i in (1, 2))
        revision = self.store.read(STATE)[1]
        def run():
            return runner.chat_cinema_releases(self.cloud, raw, revision, JOB, "legends", scope,
                guard=lambda *_: 0, account=lambda *_: {"executionEnabled": True, "productionLanes": {}})
        self.assertEqual(len(run()), 2)
        def verify(c):
            for article in scope:
                self.assertEqual(c.article_work(article)[1], "visual_plan")
                self.assertEqual(c.db.execute("SELECT actual FROM spend WHERE id=?",
                                 (article+"/editorial_and_image_plan",)).fetchone()[0], "1.50")
                self.assertEqual(c.check_stage(article, "visual_plan").get("visual_plan"), None)
        self.cloud.access(verify)
        with self.assertRaises(CoreBlocked):
            run()

    def test_conflicting_second_receipt_does_not_clear_the_first_article_or_change_costs(self):
        from tests.test_editorial_zen_chat_resume import bound_legends_fixture, JOB
        from src.editorial_plan_contract import LEGENDS_PLAN_REASON, LEGENDS_VISUAL_REASON

        for visual, stage, reason in ((False, "plan", LEGENDS_PLAN_REASON),
                                      (True, "visual_plan", LEGENDS_VISUAL_REASON)):
            ledger, artifacts, key = bound_legends_fixture(visual)
            store = Store()
            store.immutable(STATE, ledger)
            receipt = key + ".generation.json"
            other = json.loads(artifacts[receipt])
            other["operation"] = other["operation"].replace("/legends/2/", "/legends/1/")
            artifacts[receipt] = json.dumps(other).encode()
            for name, raw in artifacts.items():
                store.immutable(name, raw)
            before = store.data.copy()
            revision = store.read(STATE)[1]
            scope = {JOB + "/legends/1", JOB + "/legends/2"}
            steps = ",".join(f"legends/{i}:{stage}:{reason}" for i in (1, 2))
            with self.subTest(stage=stage), self.assertRaisesRegex(CoreBlocked, "saved_legends_.*_not_verified"):
                runner.chat_cinema_releases(CloudCore(store), steps, revision, JOB, "legends", scope,
                    guard=lambda *_: 0, account=lambda *_: {"executionEnabled": True, "productionLanes": {}})
            self.assertEqual(store.data, before)

    def test_seedream_recovery_books_exact_charge_preserves_attempt_and_releases_stage(self):
        from tests.test_editorial_zen_chat_resume import seedream_recovery_fixture, JOB
        from src.editorial_seedream_billing import image_bound
        from decimal import Decimal
        self.assertEqual(image_bound("1.92", "fixture"), Decimal("2.880"))
        self.assertGreater(image_bound("1.92", "fixture", "0.001"), Decimal("2.88"))
        ledger, artifacts, hold = seedream_recovery_fixture()
        self.store = Store()
        self.store.immutable(STATE, ledger)
        for key, raw in artifacts.items():
            self.store.immutable(key, raw)
        self.cloud = CloudCore(self.store)
        scope = {JOB+"/legends/1", JOB+"/legends/2"}
        rev = self.store.read(STATE)[1]
        closed = []
        def account(action, *args, **kwargs):
            if action == "status":
                return {"executionEnabled": True, "productionLanes": {"legends": hold}}
            closed.append((action, args, kwargs))
        def run():
            return runner.chat_cinema_releases(self.cloud, "seedream:reconcile_saved_image", rev,
                JOB, "legends", scope, guard=lambda *_: 0, account=account)
        self.assertEqual(run()[0]["reconciledRub"], "1.9431711")
        self.assertEqual(len(closed), 1)
        def verify(c):
            self.assertFalse(c.unsettled_in("legends"))
            self.assertEqual(c.db.execute("SELECT actual FROM spend WHERE id=?",
                (hold["operation"],)).fetchone()[0], "1.9431711")
            self.assertEqual(c.article_work(JOB+"/legends/1")[1], "qa")
            self.assertEqual(c.article_work(JOB+"/legends/2")[1], "images")
            checks = json.loads(c.check_stage(JOB+"/legends/2", "images")["images"])["checks"]
            self.assertEqual(checks["slot_0"], "passed")
        self.cloud.access(verify)
        with self.assertRaises(CoreBlocked):
            run()
        self.assertEqual(len(closed), 1)

    def test_settings_only_synchronizes_without_touching_orders(self):
        env = {"ZEN_CORE_INTAKE_ENDPOINT": runner.ENDPOINT, "ZEN_CORE_INTAKE_SECRET": "a" * 64,
               "EDITORIAL_PRIVATE_TOKEN": "fixture", "ROUTERAI_API_KEY": "fixture",
               "ZEN_CORE_SETTINGS_ONLY": "true"}
        with (patch.dict(os.environ, env, clear=True),
              patch.object(runner, "GitHubStore", return_value=self.store),
              patch.object(runner, "publish_catalogue") as catalogue,
              patch.object(runner, "synchronize") as synchronize,
              patch.object(runner, "accept_cycle") as intake,
              patch.object(runner, "dispatch_cycle") as dispatch,
              patch.object(runner, "deliver_documents") as delivery):
            runner.main()
            catalogue.assert_called_once()
            synchronize.assert_called_once()
            intake.assert_not_called()
            dispatch.assert_not_called()
            delivery.assert_not_called()
            os.environ["ZEN_CORE_PILOT_JOB"] = self.job
            with self.assertRaisesRegex(CoreBlocked, "settings_only_requires_execution_disabled"):
                runner.main()
            synchronize.assert_called_once()

    def test_future_jobs_advance_cursor_without_attempt_or_receipt(self):
        jobs = [{"id": f"agent:{i:02}", "articles": [{
            "id": f"agent:{i:02}/science/1", "stages": [{"status": "not_started"}]}]}
                for i in range(19)]
        class SnapshotCore:
            store = self.store
            def access(self, fn, **kwargs):
                return fn(self)
            def snapshot(self):
                return {"jobs": jobs}
        seen = []
        def advance(_core, article, _token, **_kwargs):
            seen.append(article)
            if article != "agent:18/science/1":
                raise CoreBlocked("scheduled_job_not_due")
            return {"status": "attempt_finished"}
        with patch.object(runner, "build_receipt", return_value={}), \
                patch.object(self.store, "write", wraps=self.store.write) as writes:
            first = runner.dispatch_cycle(SnapshotCore(), "", "", "", guard=None,
                account=lambda *_: {"production": None}, advance=advance,
                deliver=lambda *_: self.fail("future jobs must not send receipts"))
            self.assertEqual(writes.call_count, 1)
            self.assertEqual(json.loads(self.store.read(runner.DISPATCH_CURSOR)[0]),
                             {"after": "agent:17/science/1"})
            second = runner.dispatch_cycle(SnapshotCore(), "", "", "", guard=None,
                account=lambda *_: {"production": None}, advance=advance, deliver=lambda *_: None,
                per_cycle=1)
        self.assertEqual(first, {"attempted": 0, "receipts": 0})
        self.assertEqual(second, {"attempted": 1, "receipts": 1})
        self.assertEqual(seen[-1], "agent:18/science/1")

    def test_damaged_dispatch_cursor_never_becomes_a_new_rotation_or_a_wrong_channel(self):
        key = "dispatch-cursor-legends.json"
        for raw in (b"", b"not-json", b"\xff", b"null", b"{}", b"[]", b'{"after":null}', b'{"after":""}',
                    b'{"after":"other/cinema/1"}', b'{"after":"other/legends/1","after":"other/legends/2"}',
                    b'{"after":"other/legends/1","unknown":true}'):
            self.store.data[key] = raw
            before = self.store.data.copy()
            with (self.subTest(raw=raw), patch.object(self.store, "write", wraps=self.store.write) as writes,
                  self.assertRaisesRegex(CoreBlocked, "dispatch_cursor_invalid")):
                runner.dispatch_cycle(self.cloud, "", "", "", guard=None, channel="legends", account=lambda *_: {},
                                      advance=lambda *a, **k: self.fail("unexpected attempt"),
                                      deliver=lambda *a: self.fail("unexpected receipt"))
            writes.assert_not_called()
            self.assertEqual(self.store.data, before)

    def test_dispatch_cursor_accepts_global_and_same_channel_positions_not_incomplete_reads(self):
        for lane in ("legends", "cinema", "science"):
            last = "agent:previous/" + lane + "/1"
            raw = json.dumps({"after": last}).encode()
            self.assertEqual(runner._dispatch_position(None, None, lane), "")
            for scope in (None, lane):
                self.assertEqual(runner._dispatch_position(raw, "revision", scope), last)
                for data, rev in ((raw, None), (None, "revision")):
                    with self.assertRaisesRegex(CoreBlocked, "dispatch_cursor_invalid"):
                        runner._dispatch_position(data, rev, scope)

    def test_cursor_conflict_does_not_adopt_the_competing_revision_or_start_another_article(self):
        from src.editorial_zen_cloud import blob_sha

        self.cloud.access(lambda c: c.submit({"id": "agent:zz", "plan": {
            "items": [{"channel": "legends", "count": 1}], "day": None, "instructions": ""}}), change=True)
        other = b'{"after": "agent:other/legends/1"}'
        key = "dispatch-cursor-legends.json"
        write = self.store.write
        started = []

        def concurrent(name, raw, previous):
            self.assertEqual(name, key)
            write(name, raw, previous)
            write(name, other, blob_sha(raw))
            return blob_sha(raw)

        def advance(core, article, token, **kwargs):
            started.append(article)
            return {"status": "attempt_finished"}

        with patch.object(self.store, "write", side_effect=concurrent), \
                patch.object(runner, "build_receipt", return_value={}), \
                self.assertRaisesRegex(CoreBlocked, "dispatch_cursor_conflict"):
            runner.dispatch_cycle(self.cloud, "", "", "", guard=None, channel="legends",
                                  account=lambda *_: {}, advance=advance, deliver=lambda *_: None)
        self.assertEqual(started, [self.article])
        self.assertEqual(self.store.read(key)[0], other)

    def test_mixed_scan_keeps_the_active_checkpoint_and_one_future_tail(self):
        self.cloud.access(lambda c: c.submit({"id": "agent:zz", "plan": {
            "items": [{"channel": "legends", "count": 3}], "day": None, "instructions": ""}}), change=True)

        def advance(core, article, token, **kwargs):
            if article != self.article:
                raise CoreBlocked("scheduled_job_not_due")
            return {"status": "attempt_finished"}

        with patch.object(self.store, "write", wraps=self.store.write) as writes, \
                patch.object(runner, "build_receipt", return_value={}):
            outcome = runner.dispatch_cycle(self.cloud, "", "", "", guard=None, account=lambda *_: {},
                                            advance=advance, deliver=lambda *_: None)
        self.assertEqual(outcome, {"attempted": 1, "receipts": 1})
        self.assertEqual([json.loads(call.args[1])["after"] for call in writes.call_args_list],
                         [self.article, "agent:zz/legends/3"])

    def test_owner_delivery_is_once_per_ready_article_per_run_not_per_pilot_pass(self):
        from contextlib import redirect_stdout
        import io
        from unittest.mock import Mock
        from zipfile import ZipFile
        from src.editorial_zen_core import STAGES

        pilot = "agent:00000000-0000-4000-8000-000000000001"
        passed = [{"id": stage, "status": "passed"} for stage in STAGES]
        articles = [{"id": pilot + f"/legends/{n}", "stages": passed} for n in range(1, 5)]
        job = {"id": pilot, "items": [{"channel": "legends", "count": 4}], "articles": articles}
        snapshot = {"jobs": [job], "executionEnabled": True, "publicationAuthorized": False, "rssEnabled": False}
        cloud = Mock(store=self.store)
        cloud.access.return_value = snapshot
        env = {"ZEN_CORE_INTAKE_ENDPOINT": runner.ENDPOINT, "ZEN_CORE_INTAKE_SECRET": "a" * 64,
               "EDITORIAL_PRIVATE_TOKEN": "fixture", "ROUTERAI_API_KEY": "fixture",
               "ZEN_CORE_PRODUCTION_ENABLED": "true", "ZEN_CORE_CHANNEL": "legends",
               "ZEN_CORE_PILOT_JOB": pilot, "ZEN_CORE_PILOT_PASSES": "auto",
               "ZEN_CORE_PILOT_ARTICLES": "legends/1,legends/2,legends/3",
               "TELEGRAM_BOT_TOKEN": "123:fixture", "TELEGRAM_OWNER_ID": "123"}

        def passes(*args, deliver, count, **kwargs):
            self.assertEqual(count, 40)
            for cycle in range(count):
                # The second article isn't ready on the first pass.
                articles[1]["stages"] = passed if cycle else passed[:-1]
                deliver(snapshot)
            return {}

        docx = io.BytesIO()
        with ZipFile(docx, "w") as archive:
            archive.writestr("word/document.xml", b"<document/>")
        word, html = docx.getvalue(), b"<!doctype html><html>fixture</html>"
        keys = ["articles/" + digest(a["id"]) + "/delivery/" for a in articles]
        for article, key in zip(articles, keys):
            self.store.immutable(key + "article.docx", word)
            self.store.immutable(key + "manifest.json", json.dumps({
                "article": article["id"], "images": 7, "sha256": digest(word),
                "publication_authorized": False}).encode())

        transport = Mock(side_effect=[11, 12, TimeoutError("synthetic transport")])
        original = runner.deliver_single_articles

        def run():
            output = io.StringIO()
            with (patch.dict(os.environ, env, clear=True), redirect_stdout(output),
                  patch.object(runner, "GitHubStore", return_value=self.store),
                  patch.object(runner, "CloudCore", return_value=cloud),
                  patch.object(runner, "pull", return_value={"fixture": True}),
                  patch.object(runner, "push_receipt"),
                  patch.object(runner, "owner_budget", return_value="125"),
                  patch.object(runner, "configured_guard"), patch.object(runner, "configured_account"),
                  patch.object(runner, "dispatch_passes", side_effect=passes),
                  patch.object(runner, "deliver_single_articles", side_effect=lambda *a: original(*a, send=transport)),
                  patch("dzen_transfer_delivery.single_article_html", return_value=html),
                  patch.object(self.store, "read", wraps=self.store.read) as reads):
                runner.main()
            paths = [call.args[0] for call in reads.call_args_list]
            self.assertFalse(any(path.startswith(keys[3]) for path in paths))
            for key in keys[:3]:
                self.assertEqual(paths.count(key + "article.docx"), 1)
            return json.loads(output.getvalue().splitlines()[-1])["telegramDocuments"]

        self.assertEqual(run(), {"sent": 2, "unconfirmed": 1})
        self.assertEqual(transport.call_count, 3)
        # A new invocation must check the actual files again, not a process-wide cache.
        self.store.data[keys[0] + "article-v4/article.html"] += b"changed"
        self.assertEqual(run(), {"sent": 0, "unconfirmed": 2})
        self.assertEqual(transport.call_count, 3)

    def test_scoped_science_imports_only_the_confirmed_pilot(self):
        pilot = "agent:00000000-0000-4000-8000-000000000001"
        job = {"id": pilot, "items": [{"channel": "science", "count": 1}],
               "articles": [{"id": pilot + "/science/1"}]}
        class FakeCore:
            store = self.store
            imported = False
            def access(self, fn, **kwargs):
                return fn(self)
            def snapshot(self):
                return {"publicationAuthorized": False, "rssEnabled": False,
                        "executionEnabled": True, "jobs": [job] if self.imported else []}
        cloud = FakeCore()
        env = {"ZEN_CORE_INTAKE_ENDPOINT": runner.ENDPOINT, "ZEN_CORE_INTAKE_SECRET": "a" * 64,
               "EDITORIAL_PRIVATE_TOKEN": "fixture", "ROUTERAI_API_KEY": "fixture",
               "ZEN_CORE_PRODUCTION_ENABLED": "true", "ZEN_CORE_CHANNEL": "science",
               "ZEN_CORE_PILOT_JOB": pilot, "ZEN_CORE_PILOT_ARTICLES": "science/1"}
        def accept(core, envelope, expected, **kwargs):
            self.assertEqual((envelope, expected), ({"fixture": True}, pilot))
            self.assertEqual(kwargs, {"production": True, "enforce_future_models": True})
            core.imported = True
        receipts = []
        with (patch.dict(os.environ, env, clear=True),
              patch.object(runner, "GitHubStore", return_value=self.store),
              patch.object(runner, "CloudCore", return_value=cloud),
              patch.object(runner, "owner_budget", return_value="300"),
              patch.object(runner, "pull", return_value={"fixture": True}) as pull,
              patch.object(runner, "accept", side_effect=accept),
              patch.object(runner, "build_receipt", return_value={"schema": "zen-core/receipt-v1"}) as receipt,
              patch.object(runner, "push_receipt", side_effect=lambda *args: receipts.append(args)) as push,
              patch.object(runner, "accept_cycle") as intake,
              patch.object(runner, "dispatch_passes", return_value={}),
              patch.object(runner, "configured_guard", return_value=None),
              patch.object(runner, "configured_account", return_value=None)):
            runner.main()
            pull.assert_called_once_with(runner.ENDPOINT, "a" * 64, pilot)
            intake.assert_not_called()
            # The Worker keeps a confirmed order queued until it sees a receipt.
            receipt.assert_called_once()
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0][2], {"schema": "zen-core/receipt-v1"})

    def test_scoped_cinema_does_not_consume_unrelated_orders_or_cursor(self):
        pilot = "agent:00000000-0000-4000-8000-000000000001"
        job = {"id": pilot, "items": [{"channel": "cinema", "count": 1}],
               "articles": [{"id": pilot + "/cinema/1"}]}
        class FakeCore:
            store = self.store
            imported = False
            def access(self, fn, **kwargs):
                return fn(self)
            def snapshot(self):
                return {"publicationAuthorized": False, "rssEnabled": False,
                        "executionEnabled": True, "jobs": [job] if self.imported else []}
        cloud = FakeCore()
        env = {"ZEN_CORE_INTAKE_ENDPOINT": runner.ENDPOINT, "ZEN_CORE_INTAKE_SECRET": "a" * 64,
               "EDITORIAL_PRIVATE_TOKEN": "fixture", "ROUTERAI_API_KEY": "fixture",
               "ZEN_CORE_PRODUCTION_ENABLED": "true", "ZEN_CORE_CHANNEL": "cinema",
               "ZEN_CORE_PILOT_JOB": pilot, "ZEN_CORE_PILOT_ARTICLES": "cinema/1"}
        def accept(core, envelope, expected, **kwargs):
            self.assertEqual((envelope, expected), ({"fixture": True}, pilot))
            self.assertEqual(kwargs, {"production": True, "enforce_future_models": True})
            core.imported = True
        receipts = []
        with (patch.dict(os.environ, env, clear=True),
              patch.object(runner, "GitHubStore", return_value=self.store),
              patch.object(runner, "CloudCore", return_value=cloud),
              patch.object(runner, "owner_budget", return_value="300"),
              patch.object(runner, "pull", return_value={"fixture": True}) as pull,
              patch.object(runner, "accept", side_effect=accept),
              patch.object(runner, "build_receipt", return_value={"schema": "zen-core/receipt-v1"}) as receipt,
              patch.object(runner, "push_receipt", side_effect=lambda *args: receipts.append(args)) as push,
              patch.object(runner, "accept_cycle") as intake,
              patch.object(runner, "dispatch_passes", return_value={}),
              patch.object(runner, "configured_guard", return_value=None),
              patch.object(runner, "configured_account", return_value=None)):
            runner.main()
            pull.assert_called_once_with(runner.ENDPOINT, "a" * 64, pilot)
            intake.assert_not_called()
            # The Worker keeps a confirmed order queued until it sees a receipt.
            receipt.assert_called_once()
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0][2], {"schema": "zen-core/receipt-v1"})

    def test_named_pilot_lost_ack_and_conflict_replays_never_duplicate_billing(self):
        # Real local intake, CAS ledger, reserve/settle, stage state and receipt.
        # Only the owner API, acknowledgement transport and provider are synthetic.
        import hashlib
        from urllib.error import HTTPError
        from src.editorial_zen_core import settings_canonical
        job = "agent:00000000-0000-4000-8000-000000000033"
        article = job + "/cinema/1"
        op = article + "/plan"
        models = self.cloud.access(lambda c: c.policy["future_order_models"])
        levels = {k: ("off" if k == "images" else "low") for k in models}
        pin = hashlib.sha256(settings_canonical(models, levels).encode()).hexdigest()
        envelope = {"schema": "zen-core/intake-v1", "mode": "intents_only",
                    "publicationAuthorized": False, "executionEnabled": False, "rssEnabled": False,
                    "editorialSettings": {"models": {"revision": 1, "value": models, "hash": pin}, "reasoning": levels},
                    "intent": {"id": job, "releaseAt": None, "mode": "autonomous",
                               "plan": {"day": None, "instructions": "synthetic",
                                        "items": [{"channel": "cinema", "count": 1}]}}}
        env = {"ZEN_CORE_INTAKE_ENDPOINT": runner.ENDPOINT, "ZEN_CORE_INTAKE_SECRET": "a" * 64,
               "EDITORIAL_PRIVATE_TOKEN": "fixture", "ROUTERAI_API_KEY": "fixture",
               "ZEN_CORE_PRODUCTION_ENABLED": "true", "ZEN_CORE_CHANNEL": "cinema",
               "ZEN_CORE_PILOT_JOB": job, "ZEN_CORE_PILOT_ARTICLES": "cinema/1"}
        paid = []
        def substitute_passes(*args, **kwargs):
            def first(c):
                if json.loads(c.check_stage(article,"plan").get("plan","{}")).get("status") == "passed":
                    return
                c.reserve_call(op,article,"plan","new_article","1")
                paid.append(op)
                c.settle(op,"0.50")
                c.stage_result(article,"plan",{"status":"passed","checks":{"fixture":"passed"}})
            self.cloud.access(first,change=True)
            return {}
        conflict = HTTPError("https://example.invalid",409,"synthetic",{},None)
        acked = []
        outcomes = iter([TimeoutError("synthetic lost ACK"),conflict,True,True])
        def send(endpoint, secret, receipt):
            acked.append(receipt["jobId"])
            result = next(outcomes)
            if result is not True:
                raise result
        with (patch.dict(os.environ,env,clear=True),
              patch.object(runner,"GitHubStore",return_value=self.store),
              patch.object(runner,"owner_budget",return_value="300"),
              patch.object(runner,"accept_cycle",side_effect=AssertionError("foreign queue scan")) as intake,
              patch.object(runner,"pull",return_value=envelope) as pull,
              patch.object(runner,"push_receipt",side_effect=send),
              patch.object(runner,"configured_guard"),patch.object(runner,"configured_account"),
              patch.object(runner,"dispatch_passes",side_effect=substitute_passes)):
            with self.assertRaises(TimeoutError): runner.main()
            self.assertEqual(paid,[])
            runner.main()
            runner.main()
            self.assertEqual(paid,[op])
            intake.assert_not_called()
            self.assertEqual(acked,[job]*4)
            self.assertEqual([x.args[2] for x in pull.call_args_list],[job]*4)
            def rows(c):
                return (c.db.execute("SELECT COUNT(*) FROM jobs WHERE id=?", (job,)).fetchone()[0],
                        c.db.execute("SELECT COUNT(*),MAX(actual) FROM spend WHERE id=?", (op,)).fetchone()[:])
            self.assertEqual(self.cloud.access(rows),(1,(1,"0.50")))
            self.assertEqual(self.store.read(runner.CHECKPOINT),(None,None))

    def test_pack_only_is_exact_scope_and_preserves_ordinary_delivery(self):
        from unittest.mock import Mock
        job = "agent:00000000-0000-4000-8000-000000000033"
        article = job + "/cinema/1"
        snap = {"publicationAuthorized":False,"rssEnabled":False,"executionEnabled":True,
                "jobs":[{"id":job,"items":[{"channel":"cinema","count":1}],"articles":[{"id":article}]}]}
        cloud=Mock(store=self.store)
        cloud.access.return_value=snap
        env={"ZEN_CORE_INTAKE_ENDPOINT":runner.ENDPOINT,"ZEN_CORE_INTAKE_SECRET":"a"*64,
             "EDITORIAL_PRIVATE_TOKEN":"fixture","ROUTERAI_API_KEY":"fixture","ZEN_CORE_PRODUCTION_ENABLED":"true",
             "ZEN_CORE_CHANNEL":"cinema","ZEN_CORE_PILOT_JOB":job,"ZEN_CORE_PILOT_ARTICLES":"cinema/1",
             "ZEN_CORE_TELEGRAM_DOCX_JOB":"different-scheduled-job"}
        def go(*args,deliver,**kwargs): deliver(snap);return {}
        with (patch.dict(os.environ,env,clear=True),
              patch.object(runner,"CloudCore",return_value=cloud),patch.object(runner,"GitHubStore",return_value=self.store),
              patch.object(runner,"owner_budget",return_value="300"),patch.object(runner,"pull",return_value={}),
              patch.object(runner,"push_receipt"),patch.object(runner,"configured_guard"),
              patch.object(runner,"configured_account"),patch.object(runner,"dispatch_passes",side_effect=go) as dispatch,
              patch.object(runner,"deliver_single_articles",return_value={"sent":1,"alreadySent":0,"unconfirmed":0}) as telegram):
            runner.main()  # Defaults keep all regular owner deliveries.
            self.assertEqual(telegram.call_count,1)
            os.environ["ZEN_CORE_PACK_ONLY"]="false"
            runner.main()
            self.assertEqual(telegram.call_count,2)
            os.environ["ZEN_CORE_PACK_ONLY"]="true"
            runner.main()
            self.assertEqual(dispatch.call_count,3)
            self.assertEqual(telegram.call_count,2)
            for k,value in (("ZEN_CORE_PILOT_ARTICLES",""), ("ZEN_CORE_PILOT_JOB",""),
                            ("ZEN_CORE_PACK_ONLY","yes")):
                with patch.dict(os.environ,{k:value}):
                    with self.assertRaisesRegex(CoreBlocked,"pack_only_requires_scoped_pilot"): runner.main()
            self.assertEqual(dispatch.call_count,3)
            self.assertEqual(telegram.call_count,2)

    def test_scoped_pilot_does_not_settle_or_close_foreign_hold(self):
        job = "agent:fixture"
        article = job + "/legends/1"
        from unittest.mock import Mock
        for other, held in (("agent:other","agent:other/legends/1/plan"),
                            (job,job+"/legends/2/plan")):
            account = Mock(return_value={"productionLanes":{"legends":{"id":other,"operation":held}}})
            with patch.object(self.store,"read",side_effect=AssertionError("foreign artifact")):
                with self.assertRaisesRegex(CoreBlocked,"account_hold_outside_pilot_scope"):
                    runner.dispatch_cycle(self.cloud,runner.ENDPOINT,"fixture","fixture",
                        guard=None,account=account,channel="legends",job_scope=job,article_scope={article})
            self.assertEqual([x.args[0] for x in account.call_args_list],["status"])

    def test_malformed_pilot_cannot_drain_global_queue(self):
        env = {"ZEN_CORE_INTAKE_ENDPOINT": runner.ENDPOINT,"ZEN_CORE_INTAKE_SECRET":"a"*64,
               "EDITORIAL_PRIVATE_TOKEN":"fixture","ROUTERAI_API_KEY":"fixture","ZEN_CORE_PRODUCTION_ENABLED":"true",
               "ZEN_CORE_CHANNEL":"cinema","ZEN_CORE_PILOT_JOB":"bad-id"}
        with (patch.dict(os.environ,env,clear=True),
              patch.object(runner,"GitHubStore",return_value=self.store),patch.object(runner,"owner_budget",return_value="300"),
              patch.object(runner,"accept_cycle") as intake,patch.object(runner,"dispatch_passes") as dispatch):
            with self.assertRaisesRegex(CoreBlocked,"invalid_production_pilot_job"): runner.main()
            intake.assert_not_called()
            dispatch.assert_not_called()

    def test_saved_response_settles_without_transport(self):
        operation = self.article + "/plan"
        self.cloud.access(lambda c: c.reserve_call(operation, self.article, "plan", "new_article", 2), change=True)
        closed = []
        def account(action, *args):
            if action == "status":
                return {"production": {"id": self.job, "operation": operation}}
            closed.append(args)
        with self.assertRaisesRegex(CoreBlocked, "financial_reconciliation_required"):
            runner.recover_recorded_response(self.cloud, account)
        self.assertEqual(closed, [])
        # Historical executors always wrote a fingerprint but could lack a header.
        legacy = b'{"fingerprint":"' + b"a" * 64 + b'","answer":{"usage":{"cost":1.00000000000000001}}}'
        self.store.immutable("articles/" + digest(self.article) + "/requests/plan.json", legacy)
        runner.recover_recorded_response(self.cloud, account)
        self.assertEqual(closed, [(self.job, operation, "settled")])
        self.assertEqual(self.cloud.access(lambda c: c.snapshot())["budget"]["meteredRub"], "1.00000000000000001")

    def test_ambiguous_amount_or_generation_id_does_not_settle_or_release_the_hold(self):
        from unittest.mock import Mock

        op = self.article + "/plan"
        self.cloud.access(lambda c: c.reserve_call(op, self.article, "plan", "new_article", 2), change=True)
        account = Mock(return_value={"production": {"id": self.job, "operation": op}})
        prefix = "articles/" + digest(self.article) + "/requests/plan"
        pin = b"a" * 64
        reply = b'{"fingerprint":"' + pin + b'","answer":{"usage":{"cost":1.25}}}'
        header = json.dumps({"schema": "zen-core/provider-generation-v1", "operation": op,
                             "model": "fixture", "fingerprint": pin.decode(), "generationId": "rai-test"}).encode()
        for raw, receipt in ((reply.replace(b'"cost":', b'"cost":1.50,"cost":'), header),
                             (reply, b'{"generationId":"rai-other",' + header[1:])):
            self.store.data[prefix + ".json"] = raw
            self.store.data[prefix + ".generation.json"] = receipt
            unchanged = self.store.data.copy()
            with self.assertRaisesRegex(CoreBlocked, "financial_reconciliation_required"):
                runner.recover_recorded_response(self.cloud, account)
            self.assertEqual(unchanged, self.store.data)
        self.assertTrue(all(call.args == ("status",) for call in account.call_args_list))

    def test_account_recovery_checks_the_same_receipt_before_settlement_or_close(self):
        from src.editorial_routerai_receipts import reply_proof

        operation = self.article + "/plan"
        self.cloud.access(lambda c: c.reserve_call(operation, self.article, "plan", "new_article", 2), change=True)
        prefix = "articles/" + digest(self.article) + "/requests/plan"
        marker = {"schema": "zen-core/provider-generation-v1", "operation": operation,
                  "model": "fixture", "fingerprint": "a" * 64, "generationId": "rai-fixture"}
        answer = {"usage": {"cost": "1.25"}}
        reply = {"fingerprint": marker["fingerprint"], "answer": answer,
                 **reply_proof(operation, marker["model"], marker["fingerprint"], answer, marker["generationId"])}
        hold = {"id": self.job, "operation": operation}
        closed = []

        def account(action, *args, **kwargs):
            if action == "status":
                return {"production": hold, "productionLanes": {"legends": hold}}
            closed.append((args, kwargs))

        original = dict(self.store.data)
        for lane in (None, "legends"):
            for record, generation in (
                ({"answer": answer}, None), (reply, None),
                (reply, {**marker, "operation": "other/legends/1/plan"}),
                (reply, {**marker, "generationId": "rai-another"}),
                ({**reply, "answer": {"usage": {"cost": "0.01"}}}, marker),
            ):
                self.store.data = {**original, prefix + ".json": json.dumps(record).encode()}
                if generation is not None:
                    self.store.data[prefix + ".generation.json"] = json.dumps(generation).encode()
                restored = dict(self.store.data)
                with self.assertRaisesRegex(CoreBlocked, "financial_reconciliation_required"):
                    runner.recover_recorded_response(self.cloud, account, lane)
                self.assertEqual(self.store.data, restored)
                self.assertEqual(closed, [])
        self.store.data[prefix + ".json"] = json.dumps(reply).encode()
        runner.recover_recorded_response(self.cloud, account, "legends")
        self.assertEqual(closed, [((self.job, operation, "settled"), {"lane": "legends"})])

    def test_saved_reply_cannot_close_a_reservation_restored_against_a_sibling(self):
        operation = self.article + "/plan"

        def seed(core):
            core.reserve_call(operation, self.article, "plan", "new_article", 2)
            with core.db:
                core.db.execute("UPDATE spend SET article=? WHERE id=?", (self.job + "/legends/2", operation))

        self.cloud.access(seed, change=True)
        prefix = "articles/" + digest(self.article) + "/requests/plan.json"
        self.store.immutable(prefix, json.dumps({"fingerprint": "a"*64, "answer": {"usage": {"cost": "1.25"}}}).encode())
        before = self.store.data.copy()

        def account(action, *args, **kwargs):
            self.assertEqual(action, "status")
            return {"production": {"id": self.job, "operation": operation}}

        with self.assertRaisesRegex(CoreBlocked, "ledger_operation_mismatch"):
            runner.recover_recorded_response(self.cloud, account)
        self.assertEqual(self.store.data, before)

    def test_pilot_scope_requires_existing_article_and_does_not_dispatch_unselected_material(self):
        other = "agent:test/legends/2"
        job = {"id": self.job, "articles": [{"id": self.article}]}
        for invalid in ("legends/2", "legends/1,legends/1", "legends/0"):
            with self.assertRaises(CoreBlocked):
                runner.pilot_scope(job, invalid)
        scope = runner.pilot_scope(job, "legends/1")
        self.assertEqual(scope, {self.article})
        result = runner.dispatch_cycle(self.cloud, "", "", "", guard=None,
                                       account=lambda *_: {"production": None}, article_scope={other},
                                       advance=lambda *_args, **_kwargs: self.fail("unselected article dispatched"))
        self.assertEqual(result, {"attempted": 0, "receipts": 0})

    def test_pilot_scope_covers_a_nine_article_order(self):
        """A confirmed order of nine articles must be dispatchable in full."""
        job_id = "agent:00000000-0000-4000-8000-000000000009"
        articles = [{"id": f"{job_id}/legends/{n}"} for n in range(1, 10)]
        job = {"id": job_id, "articles": articles}
        scope = runner.pilot_scope(job, ",".join(a["id"].split("/", 1)[1] for a in articles))
        self.assertEqual(len(scope), 9)
        # A tenth article is beyond the confirmed order ceiling.
        with self.assertRaises(CoreBlocked):
            runner.pilot_scope(job, ",".join(
                [a["id"].split("/", 1)[1] for a in articles] + ["legends/10"]))

    def test_bounded_dispatch_reports_checkpointed_progress(self):
        dispatched, receipts = [], []
        def advance(cloud, article, token, **kwargs):
            self.assertEqual(article, self.article)
            dispatched.append(article)
            cloud.access(lambda c: c.stage_result(article, "plan", {"status": "passed"}), change=True)
            return {"status": "attempt_finished"}
        from unittest.mock import patch
        from intake_client import build_receipt
        def receipt(core, job_id, *, production):
            self.assertTrue(production)
            core.policy["execution_enabled"] = True
            return build_receipt(core, job_id, production=True)
        with patch.object(runner, "build_receipt", receipt):
            result = runner.dispatch_cycle(self.cloud, "fixture", "fixture", "fixture",
                                           guard=None, account=lambda *_: {"production": None}, advance=advance,
                                           deliver=lambda _, __, payload: receipts.append(payload))
        self.assertEqual(result, {"attempted": 1, "receipts": 1})
        self.assertEqual(receipts[0]["articles"][0]["stages"][0]["status"], "passed")
        self.assertFalse(receipts[0]["publicationAuthorized"])
        self.assertFalse(receipts[0]["rssEnabled"])

    def test_receipt_network_failure_keeps_dispatching_and_reports_persisted_progress(self):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.cloud.access(lambda c: c.submit({"id": self.job, "plan": {
            "items": [{"channel": "legends", "count": 2}], "day": None,
            "instructions": "Synthetic fixture"}}), change=True)
        receipts = []

        def advance(cloud, article, token, **kwargs):
            cloud.access(lambda c: c.stage_result(article, "plan", {"status": "passed"}), change=True)
            return {"status": "attempt_finished"}

        def deliver(endpoint, secret, payload):
            receipts.append(payload)
            if len(receipts) == 1:
                raise URLError("synthetic timeout")

        with patch.object(runner, "build_receipt", side_effect=lambda c, *_args, **_kw: c.snapshot()):
            result = runner.dispatch_cycle(self.cloud, "fixture", "fixture", "fixture",
                                           guard=None, account=lambda *_: {"production": None},
                                           advance=advance, deliver=deliver)
        self.assertEqual(result, {"attempted": 2, "receipts": 1})
        self.assertEqual([a["stages"][0]["status"] for a in receipts[1]["jobs"][0]["articles"]],
                         ["passed", "passed"])

    def test_pilot_passes_stop_on_unsettled_spend_and_attempt_delivery_before_exit(self):
        from unittest.mock import Mock, patch

        self.cloud.access(lambda c: c.apply_mode(self.job, "autonomous", 1), change=True)
        seen = []
        def run(*args, **kwargs):
            self.assertEqual(kwargs["job_scope"], self.job)
            self.cloud.access(lambda c: c.reserve_call(
                self.article + "/plan", self.article, "plan", "new_article", 2), change=True)
            return {"attempted": 1, "receipts": 1}

        cycle = Mock(side_effect=run)
        with patch.object(runner, "dispatch_cycle", cycle):
            result = runner.dispatch_passes(
                self.cloud, "fixture", "fixture", "fixture", guard=None, account=None,
                job_scope=self.job, count=3, deliver=lambda snapshot: seen.append(snapshot["budget"]))
        cycle.assert_called_once()
        self.assertEqual(result, {"attempted": 1, "receipts": 1})
        self.assertTrue(seen[0]["unsettledRequest"])

    def test_scoped_chat_cinema_release_is_atomic_and_preserves_images(self):
        job = "agent:fixture-cinema"
        scope = {job + "/cinema/1", job + "/cinema/2"}
        raw = "cinema/1:images:image_semantic_review_rejected,cinema/2:images:image_semantic_review_rejected"
        def seed(core):
            core.submit({"id": job, "mode": "autonomous", "plan": {
                "items": [{"channel": "cinema", "count": 2}], "day": None, "instructions": "Synthetic fixture"}})
            for article in sorted(scope):
                for stage in ("plan", "draft", "edit", "visual_plan"):
                    core.stage_result(article, stage, {"status": "passed"})
                core.stage_result(article, "images", {"status": "blocked",
                                  "reason": "image_semantic_review_rejected", "checks": {"slot_0": "passed"}})
                with core.db:
                    core.db.execute("INSERT INTO images VALUES (?,?,?)", (article, 0, "{}"))
        self.cloud.access(seed, change=True)
        guard = lambda *_: 0
        account = lambda *_: {"executionEnabled": True, "productionLanes": {}}
        before = self.store.read(STATE)
        def run(revision, releases=raw, **options):
            return runner.chat_cinema_releases(self.cloud, releases, revision, job, "cinema", scope,
                                              guard=options.get("guard", guard),
                                              account=options.get("account", account))
        for args in (("b" * 40, raw), (before[1], raw + ",science/1:images:image_semantic_review_rejected")):
            with self.assertRaises(CoreBlocked):
                run(*args)
        with self.assertRaises(CoreBlocked):
            run(before[1], account=lambda *_: {"executionEnabled": True, "productionLanes": {"cinema": {"hold": True}}})
        with self.assertRaises(CoreBlocked):
            run(before[1], guard=lambda *_: 1)
        self.assertEqual(self.store.read(STATE), before)
        # Simulate the second article changing before a new, otherwise valid request.
        self.cloud.access(lambda c: c.stage_result(job + "/cinema/2", "images", {
            "status": "blocked", "reason": "quality_gate_incomplete", "checks": {"slot_0": "passed"}}), change=True)
        changed = self.store.read(STATE)
        with self.assertRaises(CoreBlocked):
            run(changed[1])
        self.assertEqual(self.store.read(STATE), changed)
        self.cloud.access(lambda c: c.stage_result(job + "/cinema/2", "images", {
            "status": "blocked", "reason": "image_semantic_review_rejected", "checks": {"slot_0": "passed"}}), change=True)
        self.cloud.access(lambda c: c.stage_result(job + "/cinema/2", "images", {
            "status": "blocked", "reason": "image_duplicate", "checks": {"slot_0": "passed"}}), change=True)
        self.cloud.access(lambda c: c.stage_result(job + "/cinema/1", "images", {
            "status": "blocked", "reason": "editorial_json_invalid", "checks": {"slot_0": "passed"}}), change=True)
        rev = self.store.read(STATE)[1]
        mixed = raw.replace("cinema/1:images:image_semantic_review_rejected", "cinema/1:images:editorial_json_invalid")
        mixed = mixed.replace("cinema/2:images:image_semantic_review_rejected", "cinema/2:images:image_duplicate")
        before_mixed = self.store.read(STATE)
        with self.assertRaises(CoreBlocked):
            run(rev)
        self.assertEqual(self.store.read(STATE), before_mixed)
        self.assertEqual(len(run(rev, mixed)), 2)
        def verify(core):
            for article in scope:
                self.assertEqual(core.article_work(article)[1], "images")
                self.assertEqual([r[0] for r in core.db.execute(
                    "SELECT slot FROM images WHERE article=?", (article,))], [0])
            self.assertEqual(core.budget(core.day())["meteredRub"], "0")
        self.cloud.access(verify)
        with self.assertRaises(CoreBlocked):
            run(rev)

    def test_midnight_preparation_is_only_for_scheduled_jobs(self):
        core = Core(":memory:", clock=lambda: datetime(2026, 11, 24, 20, tzinfo=timezone.utc))
        self.addCleanup(core.db.close)
        plan = {"items": [{"channel": "legends", "count": 1}], "day": "2026-11-25", "instructions": ""}
        for job in ("scheduled:legends:fixture", "agent:later"):
            core.submit({"id": job, "plan": plan, "releaseAt": "2026-11-25T08:00:00+03:00"})
        self.assertEqual(core.article_work("scheduled:legends:fixture/legends/1")[1], "plan")
        with self.assertRaisesRegex(CoreBlocked, "scheduled_job_not_due"):
            core.article_work("agent:later/legends/1")


class DocumentDeliveryTest(unittest.TestCase):
    def setUp(self):
        from src.editorial_zen_core import STAGES

        self.store = Store()
        self.job = "agent:10000000-0000-0000-0000-000000000000"
        self.article = {"id": self.job + "/cinema/1",
                        "stages": [{"id": stage, "status": "passed"} for stage in STAGES]}
        self.prefix = "articles/" + digest(self.article["id"]) + "/delivery/"
        self.token = "123:fixture"
        self.owner = "456"
        self.store.immutable(self.prefix + "article.docx", b"synthetic delivery payload")
        self.store.immutable(self.prefix + "manifest.json", json.dumps({
            "article": self.article["id"], "sha256": digest(b"synthetic delivery payload"),
            "images": 7, "publication_authorized": False}).encode())

    def test_send_is_scoped_and_already_delivered_documents_are_not_resent(self):
        calls = []
        def send(*args):
            calls.append(args)
            return 100
        blocked = {**self.article, "id": self.job + "/cinema/2", "stages": []}
        articles = [self.article, blocked, {**self.article, "id": "agent:other/cinema/1"}]
        self.assertEqual(runner.deliver_documents(self.store, articles, self.job, self.token,
                                                 self.owner, send=send), {"sent": 1, "unconfirmed": 0})
        self.assertEqual(calls, [(self.token, self.owner, "cinema-1.docx", b"synthetic delivery payload")])
        runner.deliver_documents(self.store, articles, self.job, self.token, self.owner, send=send)
        self.assertEqual(len(calls), 1)

    def test_lost_claim_response_requires_own_claim(self):
        from unittest.mock import Mock, patch
        from src.editorial_zen_cloud import StorageUnavailable
        write = self.store.write
        for own in (False, True):
            self.store.data.pop(self.prefix + "telegram.json", None)
            send = Mock(return_value=123)
            def flaky(key, raw, revision):
                if not revision:
                    other = json.dumps({**json.loads(raw), "claim_id": "other"}).encode()
                    write(key, raw if own else other, revision)
                    raise StorageUnavailable("synthetic_timeout")
                return write(key, raw, revision)
            with patch.object(self.store, "write", side_effect=flaky):
                args = (self.store, [self.article], self.job, self.token, self.owner)
                result = runner.deliver_documents(*args, send=send)
                self.assertEqual(result["sent"], int(own))
                self.assertEqual(send.call_count, int(own))

    def test_lost_receipt_write_response_never_repeats_transport(self):
        from unittest.mock import Mock, patch
        from src.editorial_zen_cloud import StorageUnavailable
        write = self.store.write
        for committed in (False, True):
            self.store.data.pop(self.prefix + "telegram.json", None)
            send = Mock(return_value=123)
            lost = []
            def flaky(key, raw, revision):
                if revision and not lost:
                    lost.append(True)
                    if committed:
                        write(key, raw, revision)
                    raise StorageUnavailable("synthetic_timeout")
                return write(key, raw, revision)
            with patch.object(self.store, "write", side_effect=flaky):
                args = (self.store, [self.article], self.job, self.token, self.owner)
                self.assertEqual(runner.deliver_documents(*args, send=send)["sent"], 1)
                self.assertEqual(runner.deliver_documents(*args, send=send)["sent"], 0)
                send.assert_called_once()

    def test_unknown_delivery_outcome_is_not_resent(self):
        from unittest.mock import Mock

        send = Mock(side_effect=TimeoutError)
        for _ in range(2):
            self.assertEqual(runner.deliver_documents(self.store, [self.article], self.job, self.token,
                                                     self.owner, send=send), {"sent": 0, "unconfirmed": 1})
        send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
