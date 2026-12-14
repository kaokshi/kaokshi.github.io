"""Offline drills across actual accounting, storage, conversion and delivery adapters."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Lock
import unittest
from unittest.mock import Mock, patch

from src.editorial_ledger_audit import compare, verified_backup
from src.editorial_memory import digest
from src.editorial_zen_cloud import CloudCore, Conflict, STATE, StorageUnavailable
from src.editorial_zen_core import Core, CoreBlocked, STAGES
from src.editorial_zen_executor import MeteredRouter, Session, MODELS
from tests.test_editorial_zen_executor import Store
from tests.test_editorial_dzen_transfer import fixture, deliver_single_articles
from intake_client import build_receipt
import production_runner

JOB = "agent:00000000-0000-4000-8000-000000000091"
A = JOB + "/legends/1"


def with_catalog(transport):
    def call(path, *args, **kwargs):
        if path == "/models":
            return {"data": [{"id": name} for name in set(MODELS.values())]}
        return transport(path, *args, **kwargs)
    return call


class Drills(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.cloud.access(lambda c: c.submit({"id": JOB, "mode": "autonomous", "plan": {
            "items": [{"channel": k, "count": 3} for k in ("legends", "science", "cinema")],
            "day": None, "instructions": ""}}), change=True)

    def test_nine_articles_restart_and_concurrent_delivery(self):
        word = fixture()
        ledger = self.cloud
        def stages(core):
            for a in core.snapshot()["jobs"][0]["articles"]:
                for s in STAGES:
                    core.stage_result(a["id"], s, {"status": "passed"})
        ledger.access(stages, change=True)
        receipt = CloudCore(self.store).access(lambda c: build_receipt(c, JOB))
        self.assertFalse(receipt["publicationAuthorized"])
        for article in receipt["articles"]:
            key = "articles/" + digest(article["id"]) + "/delivery/"
            self.store.immutable(key+"article.docx", word)
            self.store.immutable(key+"manifest.json", json.dumps({"article": article["id"],
                "sha256": digest(word), "publication_authorized": False, "images": 7}).encode())
        lock = Lock()
        write = self.store.write
        def atomic(*args):
            with lock:
                write(*args)
        self.store.write = atomic
        calls = []
        def send(token, owner, name, data):
            self.assertIn(b'<main id="article">', data)
            calls.append(name)
            if name.startswith("science-2"):
                raise TimeoutError
            return 101
        def deliver(a):
            return deliver_single_articles(self.store, [a], JOB, "123:fixture", "123", send=send)
        with ThreadPoolExecutor(max_workers=9) as pool:
            list(pool.map(deliver, receipt["articles"] * 2))
        replay = [deliver(a) for a in receipt["articles"]]
        self.assertEqual(len(calls), 9)
        self.assertEqual(len(set(calls)), 9)
        self.assertEqual(sum(r["alreadySent"] for r in replay), 8)
        self.assertEqual(sum(r["unconfirmed"] for r in replay), 1)

    def test_timeout_and_twenty_restarts_do_not_resend(self):
        transport = Mock(side_effect=TimeoutError)
        for _ in range(21):
            router = MeteredRouter(Session(CloudCore(self.store), A), "fixture",
                                   transport=with_catalog(transport), use_seedream=False, balance=lambda _: 100)
            with self.assertRaises((TimeoutError, CoreBlocked)):
                router.request("legends", "plan", "brain", "/chat/completions", {"prompt":"fixture"}, 2)
        transport.assert_called_once()
        self.assertTrue(self.cloud.access(lambda c: c.budget(c.day()))["unsettledRequest"])

    def test_exhausted_budget_stops_transport(self):
        def spend(c):
            c.reserve_call("prior", A, "plan", "new_article", c.main)
            c.settle("prior", c.main)
        self.cloud.access(spend, change=True)
        transport = Mock()
        router = MeteredRouter(Session(self.cloud, A), "fixture", transport=with_catalog(transport), use_seedream=False, balance=lambda _: 500)
        with self.assertRaises(CoreBlocked):
            router.request("legends", "plan", "brain", "/chat/completions", {"prompt":"fixture"}, 2)
        transport.assert_not_called()

    def test_storage_conflicts_and_disconnect_before_commit(self):
        before = self.store.data[STATE]
        for failure, attempts in ((Conflict("busy"), 5), (StorageUnavailable("offline"), 1)):
            with patch.object(self.store, "write", side_effect=failure) as write:
                with self.assertRaises(CoreBlocked):
                    self.cloud.access(lambda c: c.reserve_call(A+"/plan", A, "plan", "new_article", 2), change=True)
                self.assertEqual(write.call_count, attempts)
                self.assertEqual(before, self.store.data[STATE])

    def test_corrupt_provider_checkpoint_never_closes_hold(self):
        op = A+"/plan"
        self.cloud.access(lambda c: c.reserve_call(op, A, "plan", "new_article", 2), change=True)
        account = Mock(return_value={"production": {"id": JOB, "operation": op}})
        for raw in (b"{", b'{"answer":null}', b'{"answer":{"usage":{"cost":-1}}}'):
            self.store.data["articles/"+digest(A)+"/requests/plan.json"] = raw
            with self.assertRaisesRegex(CoreBlocked, "financial_reconciliation_required"):
                production_runner.recover_recorded_response(self.cloud, account)
        self.assertTrue(all(call.args == ("status",) for call in account.call_args_list))

    def test_verified_backups_detect_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            folder, source = Path(d)/"backups", Path(d)/STATE
            source.write_bytes(self.store.data[STATE])
            sha = verified_backup(source, folder)
            self.assertEqual(verified_backup(source, folder), sha)
            self.assertEqual(len(list(folder.iterdir())), 1)
            (folder/(sha+".sqlite")).write_bytes(b"corrupt")
            with self.assertRaises((CoreBlocked, sqlite3.DatabaseError)):
                verified_backup(source, folder)
            self.assertEqual(source.read_bytes(), self.store.data[STATE])

    def test_provider_match_is_read_only(self):
        self.cloud.access(lambda c: c.reserve_call(A+"/plan", A, "plan", "new_article", 2), change=True)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"articles"/digest(A)/"requests"
            path.mkdir(parents=True)
            rec = {"schema":"zen-core/provider-generation-v1","operation":A+"/plan",
                   "generationId":"rai-test","model":"fixture"}
            (path/"plan.generation.json").write_text(json.dumps(rec))
            lookup = Mock(return_value={**rec,"provider":"RouterAI","actualRub":"1.0",
                                        "billingFinal":True,"currency":"RUB"})
            report = self.cloud.access(lambda c: compare(c, Path(d), [], lookup=lookup))
            lookup.assert_called_once_with(rec)
            self.assertEqual(report["pending"][0]["match"], "matched_for_review")
            self.assertTrue(report["budget"]["unsettledRequest"])

    def test_forecast_matches_pinned_cost_profiles_and_excludes_manual_waits_from_eta(self):
        from datetime import datetime, timedelta, timezone
        from tests.test_editorial_routerai_primary import settings

        def seed(c):
            start = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)

            def add(key, revision, price, *, mixed=False, mode="autonomous", policy="v3", minutes=1):
                order = {"id": key, "mode": mode, "editorialSettings": settings(revision, mixed=mixed),
                         "plan": {"day": None, "items": [{"channel": "legends", "count": 1}], "instructions": ""}}
                article = key + "/legends/1"
                with patch("src.editorial_zen_core.CURRENT_POLICY", policy):
                    c.submit(order)
                c.reserve_call(article + "/plan", article, "plan", "new_article", price)
                c.settle(article + "/plan", price)
                for i, stage in enumerate(STAGES[:1] if key == "current" else STAGES):
                    with patch.object(c, "clock", return_value=start + timedelta(minutes=i * minutes)):
                        c.stage_result(article, stage, {"status": "passed"})

            def forecast():
                item = build_receipt(c, "current")["articles"][0]
                self.assertEqual(item["meteredRub"], "9")
                return item["forecast"]

            for i in range(3):
                add(f"other-route{i}", i, 1, mixed=True, minutes=9)
                add(f"other-length{i}", i, 1, policy="v1", minutes=9)
            add("current", 20, 9)
            unrelated = forecast()
            self.assertEqual(unrelated["sampleSize"], 0)
            self.assertNotIn("highCost", unrelated)
            for i, mode in enumerate(("manual", "semi_autonomous", "manual")):
                add(f"manual{i}", 4 + i, 7, mode=mode, minutes=12)
            paused = forecast()
            self.assertEqual(paused["sampleSize"], 3)
            self.assertEqual(paused["typicalRub"], "7")
            self.assertNotIn("typicalMinutesLeft", paused)
            for i in range(3):
                add(f"auto{i}", 7 + i, 7)
            matched = forecast()
            self.assertEqual(matched["sampleSize"], 6)
            self.assertFalse(matched["highCost"])
            self.assertEqual(matched["typicalMinutesLeft"], len(STAGES) - 1)
            without_eta = {k: v for k, v in matched.items() if k != "typicalMinutesLeft"}
            for revision, mode in enumerate(("manual", "autonomous", "semi_autonomous", "autonomous"), 1):
                c.apply_mode("current", mode, revision)
                before = c.db.total_changes
                self.assertEqual(forecast(), without_eta)
                self.assertEqual(c.db.total_changes, before)

        self.cloud.access(seed)

    def test_forecast_does_not_count_uncertain_charges_as_actual(self):
        def seed(c):
            for i in range(3):
                job = "past" + str(i)
                article = job+"/legends/1"
                c.submit({"id": job, "plan": {"day":None, "items":[{"channel":"legends","count":1}],
                                              "instructions":""}})
                c.reserve_call(job, article, "plan", "new_article", 3)
                c.settle(job, i+1)
                for stage in STAGES:
                    c.stage_result(article, stage, {"status":"passed"})
            c.reserve_call("pending", A, "plan", "new_article", 7)
            c.stage_result(A,"plan",{"status":"blocked","reason":"unsettled_request"})
            return build_receipt(c, JOB)
        report = self.cloud.access(seed)
        item = report["articles"][0]
        self.assertEqual(item["meteredRub"],"0")
        self.assertEqual(item["forecast"]["pendingRub"],"7")
        self.assertEqual(item["forecast"]["typicalRub"],"2")
        self.assertNotIn("typicalMinutesLeft",item["forecast"])

    def test_stale_source_checkpoint_is_not_reused(self):
        session = Session(self.cloud, A)
        session.save("inputs/sources.json", b'[{"url":"https://example.org/a"}]')
        with self.assertRaisesRegex(CoreBlocked, "source_checkpoint_input_changed"):
            session.source_records(["https://example.org/b"],["example.org"])

    def test_quality_visible_without_automatic_release(self):
        from src.editorial_routerai_two_articles import visual_passes
        from src.editorial_images import duplicate_reason
        from src.editorial_length import length_policy
        with length_policy("v3"):
            self.assertFalse(visual_passes({"passed":True,"issues":[None],"evidence":"fixture"},[],has_pixels=True))
        self.assertEqual(duplicate_reason("a","b","ff",[1.0],[],[[1.0,0.0]]),"image_embedding_incompatible")
        def seed(c):
            for stage in STAGES:
                c.stage_result(A,stage,{"status":"passed","checks":{"contact_sheet_advisory":"pending"}
                                        if stage == "qa" else {}})
            return build_receipt(c, JOB)
        receipt = self.cloud.access(seed)
        self.assertTrue(receipt["articles"][0]["forecast"]["contactSheetReview"])
        self.assertFalse(receipt["publicationAuthorized"])

    def test_review_summary_excludes_holdout_and_duplicate_rejections(self):
        from src.editorial_learning import evaluate_cases
        row = {"issue":"missing_cta","channel":"science","article_id":"fixture","partition":"development",
               "provenance":"synthetic","owner_verified":True,"owner_decision":"rejected","model":"fixture",
               **{k:digest(k) for k in ("source_sha256","text_sha256","candidate_sha256","baseline_sha256")}}
        summary = evaluate_cases([row,row,dict(row,partition="holdout",owner_decision="accepted")],20)
        self.assertEqual(summary["modelDecisions"],[{"channel":"science","model":"fixture","rejected":1}])
        self.assertEqual(summary["rejectionReasons"][0]["count"],1)

    def test_studio_requires_exact_binding_and_separate_click_data(self):
        from src.zen_editorial_outcomes import analyze
        from src.zen_dzen_xlsx import import_report
        from tests.test_zen_dzen_xlsx import fixture as workbook
        report = import_report(workbook(),"science","a"*24)
        row = {"topic":"synthetic","confirmedRub":"1.75"}
        meta = {"verified":True,"channel":"science","snapshot_id":report["snapshot_id"],
                "publications":{"b"*24:row}}
        groups = analyze(report,meta)["groups"]
        self.assertTrue(groups)
        self.assertIsNone(groups[0]["ctr"])
        self.assertIsNone(groups[0]["completionRate"])
        row.update(clicks=2,eligibleImpressions=10,completions=1,starts=2)
        stats = analyze(report,meta)["groups"][0]
        self.assertEqual(stats["ctr"],.2)
        self.assertEqual(stats["completionRate"],.5)
        self.assertEqual(stats["rubPerReadOrView"],1.75)
        with self.assertRaises(ValueError):
            analyze(report,dict(meta,snapshot_id="stale"))

    def test_executor_checks_exact_image_order_and_keeps_visual_notes(self):
        rows = [{"sha256":digest(str(i)), "rights_status":"original_programmatic_graphic"} for i in range(7)]
        def prepare(c):
            for stage in STAGES[:5]:
                c.stage_result(A,stage,{"status":"passed"})
        self.cloud.access(prepare,change=True)
        session = Session(self.cloud,A)
        def review(items):
            session.evidence("legends/image-qa.json",json.dumps({
                "status":"passed","accepted_images":items,
                "qwen":{"passed":False,"issues":["fixture"],"best_cover_slot":2}}).encode())
            result = {"article":{"intro":[],"sections":[]}, "issues":[],
                      **{k:{"status":"completed"} for k in ("grammar","facts","model_a","editorial")}}
            with patch("src.editorial_zen_executor.qa",return_value=result):
                session.quality("fixture",{},[],[],rows)
        with self.assertRaisesRegex(CoreBlocked,"quality_gate_incomplete"):
            review(rows[::-1])
        review(rows)
        state = self.cloud.access(lambda c:c.snapshot())["jobs"][0]["articles"][0]
        self.assertEqual(state["stages"][5]["checks"]["contact_sheet_advisory"],"pending")
        self.assertEqual(state["stages"][5]["checks"]["alternative_cover_2"],"pending")
        self.assertEqual(state["stages"][6]["status"],"not_started")

    def test_expensive_request_uses_previous_comparable_calls(self):
        def seed(c):
            for i in range(5):
                job = "baseline"+str(i)
                article = job+"/legends/1"
                c.submit({"id":job,"plan":{"day":None,"items":[{"channel":"legends","count":1}],
                                          "instructions":""}})
                c.reserve_call(article+"/plan",article,"plan","new_article",1)
                c.settle(article+"/plan","1")
            c.reserve_call(A+"/plan",A,"plan","new_article",3)
            c.settle(A+"/plan","2.01")
            return build_receipt(c,JOB)
        forecast = self.cloud.access(seed)["articles"][0]["forecast"]
        self.assertEqual(forecast["unusualRequests"],1)
        self.assertEqual(forecast["largestUnusualRub"],"2.01")
