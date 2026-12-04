import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from contextvars import copy_context
from unittest.mock import patch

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
