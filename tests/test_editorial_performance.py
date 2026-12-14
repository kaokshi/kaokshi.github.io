import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from contextvars import copy_context
from unittest.mock import Mock, patch

from src.editorial_performance import LocalCheckCache, measure, profile_execution, timed


class PerformanceTest(unittest.TestCase):
    def test_scoped_profile_aggregates_workers_and_does_not_log_arguments(self):
        @timed("fixture")
        def work(secret):
            return secret

        @profile_execution
        def execute(secret, *, target):
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = [pool.submit(copy_context().run, work, secret) for _ in range(7)]
                return [f.result() for f in results]

        out = io.StringIO()
        with patch.dict(os.environ, {"ZEN_CORE_PROFILE": "true"}), redirect_stdout(out):
            self.assertEqual(execute("do-not-log-this", target="images"), ["do-not-log-this"] * 7)
        self.assertNotIn("do-not-log-this", out.getvalue())
        record = json.loads(out.getvalue())
        self.assertEqual(record["stage"], "images")
        self.assertEqual(record["metrics"]["fixture"]["count"], 7)
        self.assertTrue(record["inclusiveOverlapping"])
        self.assertGreaterEqual(record["wallSeconds"], 0)

    def test_legacy_manual_counters_keep_the_old_snapshot_without_inventing_an_interval(self):
        from src.editorial_performance import Performance

        with patch("src.editorial_performance.monotonic", side_effect=(2., 3.)):
            perf = Performance()
            perf.record("github_api", 5.0)
            self.assertEqual(perf.snapshot(), {"github_api": {"count": 1, "totalSeconds": 5., "maxSeconds": 5.}})
            report = perf.summary()
            self.assertEqual(report["wallBucketsMs"]["unattributed"], 1000)
            self.assertEqual(report["wallBucketsMs"]["githubApi"], 0)

    def test_wall_buckets_do_not_sum_nested_timers_or_intersecting_workers(self):
        from threading import Event

        started, finish = Event(), Event()

        def read():
            with measure("github_api"):
                started.set()
                self.assertTrue(finish.wait(timeout=5))

        @profile_execution
        def execute(*, target):
            with ThreadPoolExecutor(max_workers=1) as pool:
                task = pool.submit(copy_context().run, read)
                self.assertTrue(started.wait(timeout=5))
                with measure("routerai_image_transport"):
                    finish.set()
                    task.result(timeout=5)
            with measure("pixel_caption"):
                with measure("pixel_model_load"):
                    pass

        out = io.StringIO()
        ticks = (0., .5, 1., 2., 3., 3.25, 3.5, 3.8, 4., 5.)
        with patch.dict(os.environ, {"ZEN_CORE_PROFILE": "true"}), redirect_stdout(out), \
                patch("src.editorial_performance.monotonic", side_effect=ticks):
            execute(target="images")
        record = json.loads(out.getvalue())
        self.assertEqual(record["wallSeconds"], 5)
        self.assertEqual(record["wallBucketsMs"], {
            "githubApi": 500, "imageTransport": 1000, "chatTransport": 0, "overlap": 1000,
            "localVision": 750, "localText": 0, "controls": 0, "unattributed": 1750})
        # Existing inclusive counters remain suitable for per-call latency.
        self.assertEqual(record["metrics"]["github_api"]["totalSeconds"], 1.5)
        self.assertEqual(record["metrics"]["routerai_image_transport"]["totalSeconds"], 2)
        self.assertEqual(record["metrics"]["pixel_caption"]["totalSeconds"], .75)
        self.assertEqual(record["metrics"]["pixel_model_load"]["totalSeconds"], .3)

    def test_submillisecond_intervals_are_partitioned_once_even_on_failure(self):
        @profile_execution
        def execute(*, target):
            with measure("routerai_request_total"):  # inclusive envelope, not transport
                for _ in range(100):
                    with measure("routerai_text_transport"):
                        pass
                    with measure("claudy_transport"):
                        pass
                with measure("local_text_grammar"), measure("emergency_control"):
                    raise RuntimeError("private diagnostic")

        out = io.StringIO()
        # Rounding individual 0.4 ms intervals would discard them entirely.
        ticks = (n * .0004 for n in range(408))
        with patch.dict(os.environ, {"ZEN_CORE_PROFILE": "true"}), redirect_stdout(out), \
                patch("src.editorial_performance.monotonic", side_effect=ticks), \
                self.assertRaisesRegex(RuntimeError, "private diagnostic"):
            execute(target="not a public label")
        record = json.loads(out.getvalue())
        self.assertNotIn("private diagnostic", out.getvalue())
        self.assertNotIn("not a public label", out.getvalue())
        self.assertGreater(record["wallBucketsMs"]["chatTransport"], 0)
        self.assertEqual(sum(record["wallBucketsMs"].values()), round(record["wallSeconds"] * 1000))
        self.assertEqual(record["metrics"]["claudy_transport"]["count"], 100)

    def test_disabled_profile_does_not_emit_and_failure_is_preserved(self):
        @profile_execution
        def execute(*, target):
            with measure("failure"):
                raise ValueError("fixture failure")

        for enabled in ("false", "true"):
            out = io.StringIO()
            with patch.dict(os.environ, {"ZEN_CORE_PROFILE": enabled}), redirect_stdout(out):
                with self.assertRaisesRegex(ValueError, "fixture failure"):
                    execute(target="qa")
            if enabled == "true":
                self.assertEqual(json.loads(out.getvalue())["metrics"]["failure"]["count"], 1)
            else:
                self.assertEqual(out.getvalue(), "")

    def test_local_checks_reuse_exact_text_only_and_copy_results(self):
        cache = LocalCheckCache(capacity=2)
        calls = []
        def check():
            calls.append(1)
            return {"status": "completed", "issues": ["fixture"]}
        valid = lambda row: row["status"] == "completed"
        first = cache.run("article-a", "grammar", "text", check, valid)
        first["issues"].append("mutation")
        self.assertEqual(cache.run("article-a", "grammar", "text", check, valid)["issues"], ["fixture"])
        self.assertEqual(len(calls), 1)
        cache.run("article-a", "grammar", "text!", check, valid)
        cache.run("article-b", "grammar", "text", check, valid)
        cache.run("article-a", "grammar", "text", check, valid)
        self.assertEqual(len(calls), 4)

    def test_incomplete_local_checks_are_never_cached(self):
        cache = LocalCheckCache()
        calls = []
        def check():
            calls.append(1)
            return {"status": "unavailable"}
        for _ in range(2):
            self.assertEqual(cache.run("a", "detectors", "text", check,
                                       lambda row: row["status"] == "completed")["status"], "unavailable")
        self.assertEqual(len(calls), 2)

    def test_scoped_media_cache_keeps_write_and_integrity_checks_live(self):
        from collections import OrderedDict
        from threading import Lock
        from types import SimpleNamespace
        from src.editorial_zen_executor import Session
        from src.editorial_zen_core import CoreBlocked

        store = Mock()
        store.read.return_value = (b"verified", "sha")
        session = Session.__new__(Session)
        session.core = SimpleNamespace(store=store)
        session.prefix = "article/"
        session._checkpoint_reads = {}
        session._reuse_local_checks = True
        session._verified_media = OrderedDict()
        session._media_bytes = 0
        session._media_lock = Lock()
        name = "legends/images/image-01.jpg"
        self.assertEqual(session.read(name), b"verified")
        self.assertEqual(session.read(name), b"verified")
        store.read.assert_called_once_with("article/" + name)

        store.immutable.side_effect = CoreBlocked("cloud_immutable_artifact_conflict")
        with self.assertRaisesRegex(CoreBlocked, "cloud_immutable_artifact_conflict"):
            session.save(name, b"changed")
        self.assertEqual(session.read(name), b"verified")
        store.immutable.assert_called_once_with("article/" + name, b"changed")

        # Request artifacts and missing media are not cached by the new path.
        for _ in range(2):
            session.read("requests/example.jpg")
        self.assertEqual(store.read.call_count, 3)
        store.read.return_value = (None, None)
        for _ in range(2):
            self.assertIsNone(session.read("legends/images/image-02.jpg"))
        self.assertEqual(store.read.call_count, 5)
        session._reuse_local_checks = False
        session.read(name)
        self.assertEqual(store.read.call_count, 6)

    def test_cached_local_diagnostics_do_not_skip_live_editorial_audit(self):
        from src import editorial_review as review

        cache = LocalCheckCache()
        local = lambda kind, text, evaluate, completed: cache.run("article-a", kind, text, evaluate, completed)
        detectors = {key: {"status": "completed", "data": {"score_percent": 20}}
                     for key in ("modernbert", "lightgbm", "transformer")}
        detectors["ai_accent_detector"] = {"status": "completed", "data": {"ai_accent_score": 0.1}}
        grammar = {"status": "completed", "issues": []}
        audit = Mock(return_value={"issues": []})
        with patch.object(review, "parse_article", return_value={}), \
             patch.object(review, "canonical", return_value="fixture text"), \
             patch.object(review, "structural_checks", side_effect=lambda *args: {"issues": []}) as structural, \
             patch.object(review, "working_heading_issues", return_value=[]), \
             patch.object(review, "measure_text", return_value=detectors) as detect, \
             patch.object(review, "grammar", return_value=grammar) as language:
            first = review.qa("fixture", "legends", [], [], audit, lambda: 3600, local_checks=local)
            second = review.qa("fixture", "legends", [], [], audit, lambda: 3600, local_checks=local)
            self.assertEqual(first, second)
            self.assertEqual(first["model_a"]["status"], "completed")
            self.assertEqual(detect.call_count, 1)
            self.assertEqual(language.call_count, 1)
            self.assertEqual(audit.call_count, 2)
            self.assertEqual(structural.call_count, 2)
            expired = review.qa("fixture", "legends", [], [], audit, lambda: 0, local_checks=local)
            self.assertEqual(expired["model_a"]["status"], "incomplete")
            self.assertEqual(expired["grammar"]["status"], "unavailable")
